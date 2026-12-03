"""Wikipedia: the critical text every medium shares.

Finds the work's English article (not its adaptation, author, sequel or namesake) and
keeps the sections where people wrote about how it lands: themes, style, reception,
legacy. Plot, production, sales and awards are dropped.
"""

import re
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from app.services.sources._common import (
    USER_AGENT, WIKIPEDIA_CHARS, MIN_TEXT_CHARS, HumanText, Throttle, Work, get_json,
    normalize_title,
)

API = "https://en.wikipedia.org/w/api.php"
_THROTTLE = Throttle(1.0)

# Kept sections in the order they fill WIKIPEDIA_CHARS.
_PRIORITY = (
    re.compile(r"theme|style|analys|interpret|tone|symbol|motif|writing|genre", re.I),
    re.compile(r"recep|critic|review|response|reaction", re.I),
    re.compile(r"legacy|influence|impact|cultural|retrospect", re.I),
)
_DROP = re.compile(
    r"accolade|award|nominat|box office|sales|commercial|release|home media|merchandis|"
    r"soundtrack|music|cast|production|development|plot|synopsis|summary|character|"
    r"adaptation|sequel|rating|viewership|episode|broadcast|publication|see also|"
    r"references|notes|external links|further reading|bibliography|sources|gameplay",
    re.I,
)
_HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1\s*$", re.M)
_PAREN = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")
_SUBTITLE = re.compile(r"\s*(?::|\s-\s|\s–\s)\s*")


@dataclass(frozen=True)
class Candidate:
    title: str
    description: str
    url: str


async def fetch(work: Work, noun: str, wiki_words: tuple[str, ...],
                titles: tuple[str, ...]) -> tuple[str | None, tuple[HumanText, ...]]:
    """The chosen article's title and its reception, themes and style sections, within
    WIKIPEDIA_CHARS. (None, ()) when no article matches. Raises SourceUnavailable."""
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
        found = await _query(client, {
            "generator": "search", "gsrsearch": f"{work.title} {noun}", "gsrlimit": 8,
            "prop": "description|info", "inprop": "url",
        })
        pages = sorted(found.get("pages", []), key=lambda p: p.get("index", 0))
        cands = [Candidate(p["title"], p.get("description", ""), p.get("fullurl", ""))
                 for p in pages if "missing" not in p]
        page = _pick_article(cands, titles, work, wiki_words)
        if page is None:
            return None, ()
        found = await _query(client, {
            "prop": "extracts", "explaintext": 1, "exsectionformat": "wiki",
            "titles": page.title, "redirects": 1,
        })
    extract = next(iter(found.get("pages", [])), {}).get("extract") or ""
    if not page.description and not _lead_names(extract, work, wiki_words):
        return None, ()
    return page.title, _keep_sections(extract, page.url)


async def _query(client: httpx.AsyncClient, params: dict) -> dict:
    data = await get_json(client, "GET", API, provider="wikipedia", throttle=_THROTTLE,
                          params={"action": "query", "format": "json", "formatversion": 2, **params})
    return data.get("query", {})


def _variants(title: str) -> set[str]:
    """A title and, when it has a subtitle, its main title: 'Clannad: After Story' gives
    'clannad after story' and 'clannad'."""
    out = {normalize_title(title)}
    main = _SUBTITLE.split(title, maxsplit=1)[0]
    if main != title:
        out.add(normalize_title(main))
    return out - {""}


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words)


def _surname(creator: str) -> str:
    words = normalize_title(creator).split()
    return words[-1] if words else ""


def _pick_article(cands: list[Candidate], titles: tuple[str, ...], work: Work,
                  wiki_words: tuple[str, ...]) -> Candidate | None:
    """The candidate about this work. A page qualifies when its title is the work's
    title (or one is the other's main title before a subtitle) and its short
    description or title parenthetical names this medium. A page with no short
    description qualifies only on an exact title; fetch then checks its lead."""
    wanted = {normalize_title(t) for t in titles if t} - {""}
    wanted_main = set().union(*(_variants(t) for t in titles if t)) - wanted
    surname = _surname(work.creator)
    best, best_score = None, 0.0
    for rank, c in enumerate(cands):
        m = _PAREN.match(c.title)
        base, paren = (m.group(1), m.group(2)) if m else (c.title, "")
        base_variants = _variants(base)
        if normalize_title(base) in wanted:
            title_score = 3
        elif base_variants & (wanted | wanted_main):
            title_score = 2
        else:
            continue
        evidence = f"{c.description} {paren}".lower().strip()
        if evidence and not _has_word(evidence, wiki_words):
            continue
        if not evidence and title_score < 3:
            continue
        score = (title_score + 4 * bool(evidence)
                 + 2 * bool(work.year and str(work.year) in evidence)
                 + 2 * bool(surname and _has_word(normalize_title(evidence), (surname,)))
                 - 0.1 * rank)
        if score > best_score:
            best, best_score = c, score
    return best


def _lead_names(extract: str, work: Work, wiki_words: tuple[str, ...]) -> bool:
    lead = normalize_title(_HEADING.split(extract, maxsplit=1)[0][:1500])
    surname = _surname(work.creator)
    return bool(surname and _has_word(lead, (surname,))) or _has_word(
        lead, tuple(normalize_title(w) for w in wiki_words))


def _priority(heading: str) -> int | None:
    if _DROP.search(heading):
        return None
    return next((i for i, p in enumerate(_PRIORITY) if p.search(heading)), -1)


def _keep_sections(extract: str, page_url: str) -> tuple[HumanText, ...]:
    """One HumanText per kept section, filling WIKIPEDIA_CHARS in priority order.

    A section is kept when its heading names criticism, themes, style or legacy and
    nothing in _DROP. A heading that names neither (a country, a year) inherits its
    parent's verdict, so 'Reception > Japan' is kept and 'Box office > Japan' is not.
    """
    sections, verdicts = [], {}
    parts = _HEADING.split(extract)
    for i in range(1, len(parts) - 2, 3):
        level, heading, body = len(parts[i]), parts[i + 1], parts[i + 2]
        for deeper in [lv for lv in verdicts if lv >= level]:
            del verdicts[deeper]
        own = _priority(heading)
        parent = verdicts[max(verdicts)] if verdicts else None
        verdict = parent if own == -1 else own
        verdicts[level] = verdict
        if verdict is not None:
            sections.append((verdict, len(sections), heading, body))

    kept, room = [], WIKIPEDIA_CHARS
    for _, _, heading, body in sorted(sections):
        if room < MIN_TEXT_CHARS:
            break
        text = HumanText.make(provider="wikipedia", kind="critical",
                              label=f"Wikipedia: {heading}",
                              url=f"{page_url}#{quote(heading.replace(' ', '_'))}",
                              raw=body, cap=room)
        if text:
            kept.append(text)
            room -= len(text.text)
    return tuple(kept)

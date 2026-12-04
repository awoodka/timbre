import re
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from app.services.sources._common import (
    USER_AGENT, WIKIPEDIA_CHARS, MIN_TEXT_CHARS, HumanText, Throttle, Work, get_json,
    near_year, normalize_title,
)

API = "https://en.wikipedia.org/w/api.php"
_THROTTLE = Throttle(1.0)

_PRIORITY = (
    re.compile(r"theme|style|analys|interpret|tone|symbol|motif|genre", re.I),
    re.compile(r"recep|critic|reviews|response|reaction", re.I),
    re.compile(r"legacy|influence|impact|cultural|retrospect", re.I),
)
_RECEPTION = _PRIORITY[1]
_RELEASE = re.compile(r"release", re.I)
_DROP = re.compile(
    r"accolade|award|nominat|box office|sales|commercial|release|home media|merchandis|"
    r"soundtrack|music|cast|production|development|plot|synopsis|summary|character|"
    r"adaptation|sequel|rating|viewership|episode|broadcast|publication|see also|"
    r"references|notes|external links|further reading|bibliography|sources|gameplay",
    re.I,
)
_HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1\s*$", re.M)
_PAREN = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")
_NOT_THE_WORK = re.compile(r"\b(?:soundtrack|album|song|franchise|character)\b", re.I)
_YEAR = re.compile(r"\b\d{4}\b")
_SUBTITLE = re.compile(r"\s*(?::|\s-\s|\s–\s)\s*")


@dataclass(frozen=True)
class Candidate:
    title: str
    description: str
    url: str
    redirect: str = ""


async def fetch(work: Work, noun: str, wiki_words: tuple[str, ...],
                titles: tuple[str, ...]) -> tuple[str | None, tuple[HumanText, ...]]:
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
        queries = [f"{work.title} {noun}"] + ([f"{work.title} {work.creator} {noun}"] if work.creator else [])
        cands: dict[str, Candidate] = {}
        for query in queries:
            for c in await _search(client, query):
                cands.setdefault(c.title, c)
        page = (_pick_article(list(cands.values()), titles, work, wiki_words)
                or _pick_article(await _lookup(client, titles), titles, work, wiki_words))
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


async def lead_image(article: str) -> str:
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
        found = await _query(client, {
            "titles": article, "redirects": 1, "prop": "pageimages", "piprop": "thumbnail",
            # Most covers are non-free files. 330 is a width Wikimedia serves; it refuses 300.
            "pithumbsize": 330, "pilicense": "any",
        })
    return next(iter(found.get("pages", [])), {}).get("thumbnail", {}).get("source", "")


async def _query(client: httpx.AsyncClient, params: dict) -> dict:
    data = await get_json(client, "GET", API, provider="wikipedia", throttle=_THROTTLE,
                          params={"action": "query", "format": "json", "formatversion": 2, **params})
    return data.get("query", {})


async def _search(client: httpx.AsyncClient, query: str) -> list[Candidate]:
    found = await _query(client, {
        "generator": "search", "gsrsearch": query, "gsrlimit": 8,
        "gsrprop": "redirecttitle", "prop": "description|info", "inprop": "url",
    })
    pages = sorted(found.get("pages", []), key=lambda p: p.get("index", 0))
    return [Candidate(p["title"], p.get("description", ""), p.get("fullurl", ""), p.get("redirecttitle", ""))
            for p in pages if "missing" not in p]


async def _lookup(client: httpx.AsyncClient, titles: tuple[str, ...]) -> list[Candidate]:
    found = await _query(client, {
        "titles": "|".join(dict.fromkeys(t for t in titles if t)), "redirects": 1,
        "prop": "description|info", "inprop": "url",
    })
    via = {r["to"]: r["from"] for r in found.get("redirects", [])}
    return [Candidate(p["title"], p.get("description", ""), p.get("fullurl", ""), via.get(p["title"], ""))
            for p in found.get("pages", []) if "missing" not in p and "invalid" not in p]


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words)


def _surname(creator: str) -> str:
    words = normalize_title(creator).split()
    return words[-1] if words else ""


def _pick_article(cands: list[Candidate], titles: tuple[str, ...], work: Work,
                  wiki_words: tuple[str, ...]) -> Candidate | None:
    wanted = {normalize_title(t) for t in titles if t} - {""}
    best, best_score = None, 0.0
    for rank, c in enumerate(cands):
        score = max(_score(name, c.description, wanted, work, wiki_words)
                    for name in (c.title, c.redirect) if name) - 0.1 * rank
        if score > best_score:
            best, best_score = c, score
    return best


def _score(name: str, description: str, wanted: set[str], work: Work,
           wiki_words: tuple[str, ...]) -> float:
    m = _PAREN.match(name)
    base, paren = (m.group(1), m.group(2)) if m else (name, "")
    year = _YEAR.search(paren)
    if _NOT_THE_WORK.search(paren) or (year and work.year and not near_year(work.year, year.group())):
        return 0
    if normalize_title(base) in wanted:
        title_score = 3
    elif normalize_title(_SUBTITLE.split(base, maxsplit=1)[0]) in wanted:
        title_score = 2
    else:
        return 0
    evidence = f"{description} {paren}".lower().strip()
    if evidence and not _has_word(evidence, wiki_words):
        return 0
    if not evidence and title_score < 3:
        return 0
    surname = _surname(work.creator)
    return (title_score + 4 * bool(evidence)
            + 2 * bool(work.year and str(work.year) in evidence)
            + 2 * bool(surname and _has_word(normalize_title(evidence), (surname,))))


def _lead_names(extract: str, work: Work, wiki_words: tuple[str, ...]) -> bool:
    lead = normalize_title(_HEADING.split(extract, maxsplit=1)[0][:1500])
    surname = _surname(work.creator)
    return bool(surname and _has_word(lead, (surname,))) or _has_word(
        lead, tuple(normalize_title(w) for w in wiki_words))


def _priority(heading: str) -> int | None:
    if _DROP.search(heading) and not _RECEPTION.search(heading):
        return None
    return next((i for i, p in enumerate(_PRIORITY) if p.search(heading)), -1)


def _keep_sections(extract: str, page_url: str) -> tuple[HumanText, ...]:
    sections, verdicts = [], {}
    parts = _HEADING.split(extract)
    for i in range(1, len(parts) - 2, 3):
        level, heading, body = len(parts[i]), parts[i + 1], parts[i + 2]
        for deeper in [lv for lv in verdicts if lv >= level]:
            del verdicts[deeper]
        own = _priority(heading)
        parent = verdicts[max(verdicts)] if verdicts else None
        if own is None and parent is not None and _PRIORITY[parent] is _RECEPTION:
            own = _priority(_RELEASE.sub("", heading))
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

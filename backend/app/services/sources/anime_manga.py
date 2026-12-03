"""Anime and manga: AniList GraphQL (no key).

One query returns up to ten candidates with their metadata and top-rated user reviews,
so the reviews always belong to the work the metadata matched. Ten, because a long
series' later seasons and specials can push its first season down the results. Titles
are stored as the English title when there is one, so a manga and its anime share a
title.
"""

import re

import httpx

from app.services.sources._common import (
    REVIEW_CHARS, REVIEWS_PER_WORK, USER_AGENT, Found, HumanText, SourceUnavailable,
    Throttle, Work, clean_markup, get_json, normalize_title, same_name,
)

ANILIST = "https://graphql.anilist.co"
# AniList's limit is 90 requests a minute, degraded to 30 at the time of writing.
_THROTTLE = Throttle(2.1)

QUERY = """query ($search: String, $type: MediaType) {
  Page(perPage: 10) {
    media(search: $search, type: $type, sort: SEARCH_MATCH) {
      id siteUrl format startDate { year }
      title { english romaji } synonyms
      description(asHtml: false) genres averageScore coverImage { extraLarge }
      studios(isMain: true) { nodes { name } }
      staff(perPage: 6, sort: RELEVANCE) { edges { role node { name { full } } } }
      reviews(sort: RATING_DESC, perPage: 4) { nodes { body(asHtml: false) score siteUrl user { name } } }
    }
  }
}"""

_FORMATS = {"ANIME": {"TV", "TV_SHORT", "ONA"}, "MANGA": {"MANGA", "ONE_SHOT"}}
# 'Story & Art (vols 1-41)' and 'Original Story' are authors; 'Touch-up Art & Lettering' is not.
_AUTHOR_ROLE = re.compile(r"(original )?(story|art|creator)\b", re.I)


async def fetch_anime(work: Work) -> Found:
    return await _fetch(work, "ANIME")


async def fetch_manga(work: Work) -> Found:
    return await _fetch(work, "MANGA")


async def _fetch(work: Work, kind: str) -> Found:
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
        data = await get_json(client, "POST", ANILIST, provider="anilist", throttle=_THROTTLE,
                              json={"query": QUERY, "variables": {"search": work.title, "type": kind}})
    page = (data.get("data") or {}).get("Page")
    if page is None:
        raise SourceUnavailable("anilist", f"no data: {data.get('errors')}")
    m = _pick(page["media"], work, kind)
    if m is None:
        return Found({})
    return Found(_metadata(m, kind), _reviews(m))


def _titles(m: dict) -> list[str]:
    return [t for t in (m["title"].get("english"), m["title"].get("romaji"), *(m.get("synonyms") or [])) if t]


def _creators(m: dict, kind: str) -> list[str]:
    if kind == "ANIME":
        return [n["name"] for n in m["studios"]["nodes"]]
    return [e["node"]["name"]["full"] for e in m["staff"]["edges"] if _AUTHOR_ROLE.match(e["role"])]


def _strip_year(title: str) -> str:
    """'Hunter x Hunter (2011)' is the 2011 'Hunter x Hunter'."""
    words = normalize_title(title).split()
    return " ".join(words[:-1]) if len(words) > 1 and words[-1].isdigit() and len(words[-1]) == 4 else " ".join(words)


def _pick(media: list[dict], work: Work, kind: str) -> dict | None:
    """The candidate that is this work. Only candidates whose title or creator (main
    studio for anime, Story/Art staff for manga) matches qualify, and one that started
    more than a year from the work's year needs both. Among them, exact title 3,
    creator 2, start year 2 (off by one 1), a series format 1. Ties keep AniList's
    search order."""
    wanted = normalize_title(work.title)
    best, best_score = None, 0
    for m in media:
        title = any(_strip_year(t) == wanted for t in _titles(m))
        creator = any(same_name(c, work.creator) for c in _creators(m, kind))
        year = (m.get("startDate") or {}).get("year")
        far = bool(work.year and year and abs(year - work.year) > 1)
        if not (title and creator if far else title or creator):
            continue
        score = (3 * title + 2 * creator
                 + (2 if work.year and year == work.year else 1 if work.year and year and abs(year - work.year) == 1 else 0)
                 + (m.get("format") in _FORMATS[kind]))
        if score > best_score:
            best, best_score = m, score
    return best


def _metadata(m: dict, kind: str) -> dict:
    titles = _titles(m)
    return {
        "title": titles[0] if titles else "",
        "creators": _creators(m, kind),
        "description": clean_markup(m.get("description") or ""),
        "categories": m.get("genres") or [],
        "average_rating": m["averageScore"] / 10 if m.get("averageScore") is not None else None,
        "published_date": str((m.get("startDate") or {}).get("year") or ""),
        "cover_image_url": (m.get("coverImage") or {}).get("extraLarge") or "",
        "ref": f"anilist:{m['id']}",
        "aliases": titles[1:],
    }


def _reviews(m: dict) -> tuple[HumanText, ...]:
    out = []
    for r in m.get("reviews", {}).get("nodes", []):
        user = (r.get("user") or {}).get("name") or "anonymous"
        text = HumanText.make(provider="anilist", kind="audience",
                              label=f"AniList review by {user} ({r.get('score')}/100)",
                              url=r.get("siteUrl", ""), raw=r.get("body") or "", cap=REVIEW_CHARS)
        if text:
            out.append(text)
    return tuple(out[:REVIEWS_PER_WORK])

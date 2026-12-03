"""TV-show metadata and user reviews: TMDB TV API (requires a free TMDB_API_KEY).

Mirrors film.py. Disambiguates reboots and international versions (e.g. The Office
US/UK, Battlestar Galactica 1978/2004) by the work's year and then the showrunner in
`created_by`, which is in /tv/{id} details. Those also carry the reviews when asked.
"""

import logging

import httpx

from app.config import settings
from app.services.sources._common import (
    USER_AGENT, Found, Work, get_json, near_year, tmdb_reviews,
)

logger = logging.getLogger(__name__)

TMDB = "https://api.themoviedb.org/3"
POSTER_BASE = "https://image.tmdb.org/t/p/w500"


def _creator_matches(created_by: list, creator: str) -> bool:
    if not creator or not created_by:
        return False
    c = creator.lower()
    last = c.split()[-1]
    return any(
        n.get("name") and (n["name"].lower() == c or last in n["name"].lower())
        for n in created_by
    )


async def fetch(work: Work) -> Found:
    """TMDB metadata plus up to REVIEWS_PER_WORK user reviews. Found({}) without a key
    or a match. Raises SourceUnavailable when TMDB does not answer."""
    key = settings.tmdb_api_key
    if not key:
        logger.warning("TMDB_API_KEY not set; skipping show metadata for '%s'", work.title)
        return Found({})

    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": USER_AGENT}) as client:
        results = (await get_json(client, "GET", f"{TMDB}/search/tv", provider="tmdb",
                                  params={"api_key": key, "query": work.title})).get("results", [])
        if not results:
            logger.info(f"TMDB: no TV results for '{work.title}'")
            return Found({})

        candidates = sorted(results, key=lambda r: (not near_year(work.year, r.get("first_air_date")),
                                                    -r.get("popularity", 0)))[: 5 if work.creator else 1]
        first = chosen = None
        for cand in candidates:
            d = await get_json(client, "GET", f"{TMDB}/tv/{cand['id']}", provider="tmdb",
                               params={"api_key": key, "append_to_response": "reviews"})
            first = first or d
            if _creator_matches(d.get("created_by", []), work.creator):
                chosen = d
                break
        chosen = chosen or first

    poster, original = chosen.get("poster_path"), chosen.get("original_name", "")
    return Found(
        {
            "title": chosen.get("name", ""),
            "creators": [c["name"] for c in chosen.get("created_by", [])],
            "description": chosen.get("overview", ""),
            "categories": [g["name"] for g in chosen.get("genres", [])],
            "average_rating": chosen.get("vote_average"),
            "published_date": chosen.get("first_air_date", ""),
            "cover_image_url": f"{POSTER_BASE}{poster}" if poster else "",
            "ref": f"tmdb:tv/{chosen['id']}",
            "aliases": [original] if original and original != chosen.get("name") else [],
        },
        tmdb_reviews(chosen),
    )

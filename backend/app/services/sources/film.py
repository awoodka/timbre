"""Film metadata and user reviews: TMDB (requires a free TMDB_API_KEY).

Disambiguates remakes and sequels (Solaris 1972 vs 2002, Dune 2021 vs Dune: Part Three)
by the work's year and then the director, since the most popular result is often the
wrong version. Each candidate's details come with its credits and reviews in the same
request.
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


def _director_matches(director: str, creator: str) -> bool:
    if not director or not creator:
        return False
    d, c = director.lower(), creator.lower()
    return d == c or c.split()[-1] in d  # exact or shared last-name token


def _director(details: dict) -> str:
    crew = details.get("credits", {}).get("crew", [])
    return next((c.get("name", "") for c in crew if c.get("job") == "Director"), "")


async def fetch(work: Work) -> Found:
    """TMDB metadata plus up to REVIEWS_PER_WORK user reviews. Found({}) without a key
    or a match. Raises SourceUnavailable when TMDB does not answer."""
    key = settings.tmdb_api_key
    if not key:
        logger.warning("TMDB_API_KEY not set; skipping film metadata for '%s'", work.title)
        return Found({})

    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": USER_AGENT}) as client:
        results = (await get_json(client, "GET", f"{TMDB}/search/movie", provider="tmdb",
                                  params={"api_key": key, "query": work.title})).get("results", [])
        if not results:
            logger.info(f"TMDB: no results for '{work.title}'")
            return Found({})

        candidates = sorted(results, key=lambda r: (not near_year(work.year, r.get("release_date")),
                                                    -r.get("popularity", 0)))[: 5 if work.creator else 1]
        first = chosen = None
        for cand in candidates:
            d = await get_json(client, "GET", f"{TMDB}/movie/{cand['id']}", provider="tmdb",
                               params={"api_key": key, "append_to_response": "credits,reviews"})
            first = first or d
            if _director_matches(_director(d), work.creator):
                chosen = d
                break
        chosen = chosen or first

    director, poster = _director(chosen), chosen.get("poster_path")
    original = chosen.get("original_title", "")
    return Found(
        {
            "title": chosen.get("title", ""),
            "creators": [director] if director else [],
            "description": chosen.get("overview", ""),
            "categories": [g["name"] for g in chosen.get("genres", [])],
            "average_rating": chosen.get("vote_average"),
            "published_date": chosen.get("release_date", ""),
            "cover_image_url": f"{POSTER_BASE}{poster}" if poster else "",
            "ref": f"tmdb:movie/{chosen['id']}",
            "aliases": [original] if original and original != chosen.get("title") else [],
        },
        tmdb_reviews(chosen),
    )

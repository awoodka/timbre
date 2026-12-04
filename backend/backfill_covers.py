"""Backfill cover images for any media items still missing one.

Cover-only and idempotent: for each item with an empty cover_image_url, re-fetch
ONLY the per-medium metadata (TMDB / RAWG / AniList / Google Books, no Claude)
via the same `lookup_metadata` the analysis uses, and store any cover it returns.
When that has none, use the lead image of the Wikipedia article the analysis
matched. For a book that is usually its first-edition cover, and books always
need it: keyless Google Books refuses nearly every request.

Run after seeding a new batch: items arrive cover-less whenever a metadata key was
missing or an external API was throttled. Safe to re-run: only touches items that
still lack a cover.

Usage:  docker compose exec backend python -m backfill_covers
"""

import asyncio
import json
import logging

from sqlalchemy import or_, select

from app.database import async_session, init_db
from app.models.media import MediaItem
from app.services.sources import lookup_metadata, wikipedia

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _article(item: MediaItem) -> str | None:
    return (json.loads(item.raw_response or "{}").get("sources") or {}).get("article")


async def main():
    await init_db()
    async with async_session() as session:
        items = (await session.execute(
            select(MediaItem)
            .where(or_(MediaItem.cover_image_url.is_(None), MediaItem.cover_image_url == ""))
            .order_by(MediaItem.medium, MediaItem.title)
        )).scalars().all()
        logger.info(f"{len(items)} items missing a cover")

        filled = 0
        for item in items:
            url = ""
            try:
                meta = await lookup_metadata(item.medium, item.title, item.creator)
                url = meta.get("cover_image_url") or ""
                if not url and (article := _article(item)):
                    url = await wikipedia.lead_image(article)
            except Exception as e:
                logger.warning(f"  lookup failed: [{item.medium}] {item.title} -- {e}")

            if url:
                item.cover_image_url = url
                filled += 1
                logger.info(f"  cover:  [{item.medium}] {item.title}")
            else:
                logger.info(f"  NONE:   [{item.medium}] {item.title}")
            await session.commit()
            await asyncio.sleep(0.4)  # stay under external rate limits

        logger.info(f"Done. Filled {filled}/{len(items)} missing covers.")


if __name__ == "__main__":
    asyncio.run(main())

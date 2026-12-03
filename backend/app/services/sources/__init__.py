from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.services.sources import anime_manga, book, film, game, show, wikipedia
from app.services.sources._common import (
    SYNOPSIS_CHARS, Dossier, Found, HumanText, SourceUnavailable, Work, clean_markup, clip,
)

__all__ = ["MEDIA", "Dossier", "HumanText", "SourceUnavailable", "Work", "gather", "lookup_metadata"]


@dataclass(frozen=True)
class MediumSpec:
    noun: str
    # An anime's article is often the manga's or light novel's.
    wiki_words: tuple[str, ...]
    fetch: Callable[[Work], Awaitable[Found]]


MEDIA: dict[str, MediumSpec] = {
    "book": MediumSpec("book", ("novel", "novella", "book", "memoir", "short story",
                                "short stories", "poem", "poetry", "play", "graphic novel"), book.fetch),
    "film": MediumSpec("film", ("film",), film.fetch),
    "show": MediumSpec("TV show", ("television series", "tv series", "miniseries", "sitcom", "web series",
                                   "drama series", "anthology series", "television program",
                                   "television programme"), show.fetch),
    "anime": MediumSpec("anime series", ("anime", "manga", "light novel", "visual novel"), anime_manga.fetch_anime),
    "manga": MediumSpec("manga", ("manga", "manhwa"), anime_manga.fetch_manga),
    "game": MediumSpec("video game", ("game", "games"), game.fetch),
}


async def gather(work: Work) -> Dossier:
    spec = MEDIA[work.medium]
    found = await spec.fetch(work)
    meta = found.metadata
    titles = (work.title, meta.get("title", ""), *meta.get("aliases", ()))
    article, wiki = await wikipedia.fetch(work, spec.noun, spec.wiki_words, titles)
    synopsis = clip(clean_markup(meta.get("description") or ""), SYNOPSIS_CHARS)
    return Dossier(work, meta, synopsis, article, wiki + found.reviews)


async def lookup_metadata(medium: str, title: str, creator: str = "") -> dict:
    try:
        return (await MEDIA[medium].fetch(Work(medium, title, creator))).metadata
    except (KeyError, SourceUnavailable):
        return {}

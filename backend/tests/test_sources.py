import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.services.sources import MEDIA, Work, anime_manga, film, wikipedia
from app.services.sources._common import WIKIPEDIA_CHARS, HumanText, Throttle, clean_markup, clip
from app.services.sources.wikipedia import Candidate, _keep_sections, _pick_article

FIXTURES = Path(__file__).parent / "fixtures"
WIKI = "https://en.wikipedia.org/wiki/"


@pytest.fixture
def serve(monkeypatch):
    real_client = httpx.AsyncClient

    def install(handler):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=handler(request)))
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw))
        monkeypatch.setattr(wikipedia, "_THROTTLE", Throttle(0))
        monkeypatch.setattr(anime_manga, "_THROTTLE", Throttle(0))

    return install


def _pick(work: Work, cands: list[Candidate]) -> str | None:
    spec = MEDIA[work.medium]
    page = _pick_article(cands, (work.title,), work, spec.wiki_words)
    return page and page.title


THE_ROAD = [
    Candidate("Cormac McCarthy", "American writer (1933-2023)", WIKI + "Cormac_McCarthy"),
    Candidate("The Road (2009 film)", "2009 film by John Hillcoat", WIKI + "The_Road_(2009_film)"),
    Candidate("The Road", "2006 novel by Cormac McCarthy", WIKI + "The_Road"),
    Candidate("The Road (disambiguation)", "Topics referred to by the same term", WIKI + "The_Road_(disambiguation)"),
]


def test_the_road_novel_gets_the_novel_not_the_film_or_the_author():
    assert _pick(Work("book", "The Road", "Cormac McCarthy", 2006), THE_ROAD) == "The Road"


def test_the_road_film_gets_the_film():
    assert _pick(Work("film", "The Road", "John Hillcoat", 2009), THE_ROAD) == "The Road (2009 film)"


def test_a_page_about_the_work_in_another_medium_is_never_used():
    adaptations = [c for c in THE_ROAD if c.title != "The Road"]
    assert _pick(Work("book", "The Road", "Cormac McCarthy", 2006), adaptations) is None


UP = Candidate("Up (2009 film)", "2009 American animated film by Pixar", WIKI + "Up_(2009_film)")
UP_IN_THE_AIR = Candidate("Up in the Air (2009 film)", "2009 film by Jason Reitman", WIKI + "Up_in_the_Air_(2009_film)")


def test_up_in_the_air_gets_its_own_film_not_up():
    work = Work("film", "Up in the Air", "Jason Reitman", 2009)
    assert _pick(work, [UP, UP_IN_THE_AIR]) == "Up in the Air (2009 film)"
    assert _pick(work, [UP]) is None


def test_a_title_matches_its_own_main_title_before_a_subtitle():
    anohana = Candidate("Anohana: The Flower We Saw That Day", "Japanese anime television series", WIKI + "Anohana")
    assert _pick(Work("anime", "Anohana", "A-1 Pictures", 2011), [anohana]) == anohana.title


def test_a_page_without_a_short_description_needs_an_exact_title():
    bare = Candidate("Haibane Renmei", "", WIKI + "Haibane_Renmei")
    assert _pick(Work("anime", "Haibane Renmei", "Radix", 2002), [bare]) == "Haibane Renmei"
    assert _pick(Work("anime", "Haibane Renmei: Charcoal Feathers", "Radix", 2002), [bare]) is None


def test_a_subtitled_work_never_gets_a_sibling_with_another_subtitle():
    totk = Candidate("The Legend of Zelda: Tears of the Kingdom", "2023 video game",
                     WIKI + "The_Legend_of_Zelda:_Tears_of_the_Kingdom")
    assert _pick(Work("game", "The Legend of Zelda: Breath of the Wild", "Nintendo", 2017), [totk]) is None


def _wikipedia(fixture: str):
    data = json.loads((FIXTURES / fixture).read_text())
    search = data["search"]
    unasked = {**search, "query": {"pages": [{k: v for k, v in p.items() if k != "redirecttitle"}
                                             for p in search["query"]["pages"]]}}

    def handler(request: httpx.Request) -> dict:
        params = request.url.params
        if "generator" in params:
            if params.get("gsrprop") != "redirecttitle":
                return unasked
            return data.get("searches", {}).get(params["gsrsearch"], search)
        if params.get("prop") == "extracts":
            return data.get("extract", {"query": {"pages": [{"title": params["titles"], "extract": ""}]}})
        return data["lookup"]

    return handler


def _fetch_article(work: Work, provider_titles: tuple[str, ...] = ()):
    spec = MEDIA[work.medium]
    return asyncio.run(wikipedia.fetch(work, spec.noun, spec.wiki_words, (work.title, *provider_titles)))


def test_a_work_whose_title_is_a_redirect_gets_the_article_it_redirects_to(serve):
    serve(_wikipedia("wikipedia_1984.json"))
    article, texts = _fetch_article(Work("book", "1984", "George Orwell", 1949))
    assert article == "Nineteen Eighty-Four"
    assert texts


def test_a_sequel_never_gets_the_page_of_the_work_it_follows(serve):
    serve(_wikipedia("wikipedia_clannad_after_story.json"))
    anilist_titles = ("Clannad: After Story", "CLANNAD: After Story")
    work = Work("anime", "Clannad: After Story", "Kyoto Animation", 2008)
    assert _fetch_article(work, anilist_titles) == (None, ())


def test_an_article_with_one_short_reception_section_gives_just_that(serve):
    serve(_wikipedia("wikipedia_norwegian_wood.json"))
    article, texts = _fetch_article(Work("book", "Norwegian Wood", "Haruki Murakami", 1987))
    assert article == "Norwegian Wood (novel)"
    assert [t.label for t in texts] == ["Wikipedia: Reception"]


def test_a_page_titled_for_another_year_is_never_used(serve):
    serve(_wikipedia("wikipedia_how_to_train_your_dragon.json"))
    work = Work("film", "How to Train Your Dragon", "Dean DeBlois", 2010)
    assert _fetch_article(work)[0] == "How to Train Your Dragon (2010 film)"


def test_a_soundtrack_page_is_never_used(serve):
    serve(_wikipedia("wikipedia_spider_verse.json"))
    work = Work("film", "Spider-Man: Into the Spider-Verse", "Bob Persichetti", 2018)
    assert _fetch_article(work)[0] == "Spider-Man: Into the Spider-Verse"


def test_a_title_written_with_a_multiplication_sign_matches_one_written_with_x(serve):
    serve(_wikipedia("wikipedia_spy_x_family.json"))
    work = Work("anime", "Spy x Family", "Wit Studio", 2022)
    assert _fetch_article(work, ("SPY x FAMILY",))[0] == "Spy × Family (TV series)"


def test_a_show_gets_its_own_page_before_a_sequel_named_after_it(serve):
    serve(_wikipedia("wikipedia_narcos.json"))
    assert _fetch_article(Work("show", "Narcos", "Chris Brancato", 2015))[0] == "Narcos"


def test_a_title_shared_with_another_authors_book_gets_the_one_by_the_works_creator(serve):
    serve(_wikipedia("wikipedia_the_stranger.json"))
    article, _ = _fetch_article(Work("book", "The Stranger", "Albert Camus", 1942))
    assert article == "The Stranger (Camus novel)"


@pytest.mark.parametrize("fixture, work, article", [
    ("wikipedia_se7en.json", Work("film", "Se7en", "David Fincher", 1995), "Seven (1995 film)"),
    ("wikipedia_avatar.json", Work("show", "Avatar: The Last Airbender", "Michael Dante DiMartino", 2005),
     "Avatar: The Last Airbender"),
])
def test_a_work_the_search_misses_is_found_under_its_own_title(serve, fixture, work, article):
    serve(_wikipedia(fixture))
    assert _fetch_article(work)[0] == article


def test_a_works_cover_is_the_lead_image_of_its_article(serve):
    data = json.loads((FIXTURES / "wikipedia_dune_image.json").read_text())
    serve(lambda request: data)
    url = asyncio.run(wikipedia.lead_image("Dune (novel)"))
    assert url.startswith("https://thumb.wikimedia.org/")
    assert "/330px-Dune_by_Frank_Herbert_first_edition_cover.jpg" in url


def test_an_article_without_a_lead_image_gives_no_cover(serve):
    serve(lambda request: {"query": {"pages": [{"pageid": 1, "ns": 0, "title": "Haibane Renmei"}]}})
    assert asyncio.run(wikipedia.lead_image("Haibane Renmei")) == ""


def _paragraph(topic: str, n: int = 4) -> str:
    return " ".join(f"Critics wrote about the {topic} of the work at some length, sentence {i}." for i in range(n))


def _wiki_responses(lead: str):
    extract = f"{lead}\n\n== Reception ==\n{_paragraph('reception')}\n\n== Plot ==\n{_paragraph('plot')}"

    def handler(request: httpx.Request) -> dict:
        if "generator" in request.url.params:
            return {"query": {"pages": [{"title": "Haibane Renmei", "index": 1,
                                         "fullurl": WIKI + "Haibane_Renmei"}]}}
        return {"query": {"pages": [{"title": "Haibane Renmei", "extract": extract}]}}

    return handler


def test_a_page_without_a_short_description_is_used_when_its_lead_names_the_medium(serve):
    serve(_wiki_responses("Haibane Renmei is a 2002 Japanese anime television series."))
    work = Work("anime", "Haibane Renmei", "Radix", 2002)
    article, texts = asyncio.run(wikipedia.fetch(work, "anime series", MEDIA["anime"].wiki_words, (work.title,)))
    assert article == "Haibane Renmei"
    assert [t.label for t in texts] == ["Wikipedia: Reception"]


def test_a_page_without_a_short_description_is_skipped_when_its_lead_is_about_something_else(serve):
    serve(_wiki_responses("Haibane Renmei is a 1998 album by a Finnish band."))
    work = Work("anime", "Haibane Renmei", "Radix", 2002)
    assert asyncio.run(wikipedia.fetch(work, "anime series", MEDIA["anime"].wiki_words, (work.title,))) == (None, ())


EXTRACT = f"""The Road is a 2006 novel.

== Plot ==
{_paragraph('plot')}

== Release ==
{_paragraph('release')}

=== Critical response ===
{_paragraph('critical response')}

== Reception ==
{_paragraph('reception')}

=== Box office ===
{_paragraph('box office')}

=== Accolades ===
{_paragraph('awards')}

=== Japan ===
{_paragraph('Japanese reception')}

== Themes ==
{_paragraph('themes')}
"""


def test_keep_sections_keeps_criticism_and_themes_and_drops_the_rest():
    labels = [t.label for t in _keep_sections(EXTRACT, WIKI + "The_Road")]
    assert labels == ["Wikipedia: Themes", "Wikipedia: Critical response",
                      "Wikipedia: Reception", "Wikipedia: Japan"]


def test_keep_sections_keeps_reception_named_with_release_or_awards_and_drops_writing_history():
    extract = "\n\n".join(f"== {h} ==\n{_paragraph(h)}" for h in (
        "Writing", "Release and reception", "Critical reception and awards", "Box office analysis",
        "Opening theme music"))
    labels = [t.label for t in _keep_sections(f"Lead.\n\n{extract}", WIKI + "Rebecca_(novel)")]
    assert labels == ["Wikipedia: Release and reception", "Wikipedia: Critical reception and awards"]


def test_keep_sections_keeps_reviews_split_by_release_under_reception_and_nothing_else_named_release():
    extract = "\n\n".join(f"{'=' * level} {h} {'=' * level}\n{_paragraph(h)}" for level, h in (
        (2, "Marketing and release"), (2, "Reception"), (3, "Original release"), (3, "Later releases"),
        (3, "Release and box office"), (3, "Awards")))
    labels = [t.label for t in _keep_sections(f"Lead.\n\n{extract}", WIKI + "Dark_Souls_(video_game)")]
    assert labels == ["Wikipedia: Reception", "Wikipedia: Original release", "Wikipedia: Later releases"]


def test_keep_sections_links_each_section_and_stays_within_the_cap():
    huge = f"Lead.\n\n== Themes ==\n{_paragraph('themes', 400)}\n\n== Reception ==\n{_paragraph('reception', 400)}"
    texts = _keep_sections(huge, WIKI + "The_Road")
    assert texts[0].url == WIKI + "The_Road#Themes"
    assert sum(len(t.text) for t in texts) <= WIKIPEDIA_CHARS


def test_clip_cuts_at_the_last_paragraph_break_that_fits():
    first, second = "One. " * 120, "Two. " * 120
    assert clip(f"{first.strip()}\n\n{second.strip()}", 800) == first.strip()


def test_clip_cuts_at_a_sentence_end_when_no_paragraph_break_fits():
    text = " ".join(f"Sentence number {i} is here." for i in range(200))
    clipped = clip(text, 1000)
    assert len(clipped) <= 1000 and text.startswith(clipped) and clipped.endswith(".")
    assert len(clipped) > 900


def test_clip_leaves_text_that_fits_alone():
    assert clip("Short.", 100) == "Short."


def test_human_text_records_how_long_the_original_was_and_skips_scraps():
    long = HumanText.make(provider="tmdb", kind="audience", label="x", url="u", raw="Word. " * 1000, cap=3000)
    assert long.clipped_from == len(("Word. " * 1000).strip()) and len(long.text) <= 3000
    assert HumanText.make(provider="tmdb", kind="audience", label="x", url="u", raw="Too short.", cap=3000) is None


def test_clean_markup_removes_anilist_markup_and_keeps_paragraphs():
    raw = ("<center>img220(https://i.imgur.com/x.jpg)</center>\n~~~__Fruits Basket__~~~\n\n"
           "<h1><b>Story</b></h1>\n\nTohru is *kind*.<br><br>~!Kyo&#039;s true form!~ is a "
           "[twist](https://anilist.co/x).\n\n\n\nyoutube(abc123)\n---\nScore: 9/10")
    assert clean_markup(raw) == ("Fruits Basket\n\nStory\n\nTohru is kind.\n\nKyo's true form is a twist."
                                 "\n\nScore: 9/10")


def _anilist(fixture: str):
    data = json.loads((FIXTURES / fixture).read_text())

    def handler(request: httpx.Request) -> dict:
        per_page = int(re.search(r"Page\(perPage: (\d+)\)", json.loads(request.content)["query"]).group(1))
        media = data["data"]["Page"]["media"][:per_page]
        return {"data": {"Page": {"media": media}}}

    return data, handler


def _review_urls(data: dict, media_id: int) -> set[str]:
    media = next(m for m in data["data"]["Page"]["media"] if m["id"] == media_id)
    return {r["siteUrl"] for r in media["reviews"]["nodes"]}


def test_anilist_picks_the_2011_madhouse_hunter_x_hunter_not_the_1999_one(serve):
    data, handler = _anilist("anilist_hunter_x_hunter_anime.json")
    serve(handler)
    found = asyncio.run(anime_manga.fetch_anime(Work("anime", "Hunter x Hunter", "Madhouse", 2011)))
    assert found.metadata["ref"] == "anilist:11061"
    assert found.reviews and {r.url for r in found.reviews} <= _review_urls(data, 11061)


def test_anilist_matches_the_studio_when_the_year_is_unknown(serve):
    _, handler = _anilist("anilist_hunter_x_hunter_anime.json")
    serve(handler)
    found = asyncio.run(anime_manga.fetch_anime(Work("anime", "Hunter x Hunter", "Madhouse")))
    assert found.metadata["ref"] == "anilist:11061"


def test_anilist_picks_the_2019_tms_fruits_basket_not_the_2001_one(serve):
    data, handler = _anilist("anilist_fruits_basket_anime.json")
    serve(handler)
    found = asyncio.run(anime_manga.fetch_anime(Work("anime", "Fruits Basket", "TMS Entertainment", 2019)))
    assert found.metadata["ref"] == "anilist:105334"
    assert found.reviews and {r.url for r in found.reviews} <= _review_urls(data, 105334)


def test_anilist_matches_a_manga_author_across_romanizations(serve):
    _, handler = _anilist("anilist_berserk_manga.json")
    serve(handler)
    found = asyncio.run(anime_manga.fetch_manga(Work("manga", "Berserk", "Kentaro Miura", 1989)))
    assert found.metadata["ref"] == "anilist:30002"
    assert "Kentarou Miura" in found.metadata["creators"]
    assert all("Translator" not in c for c in found.metadata["creators"])


def test_anilist_finds_a_first_season_that_later_seasons_push_down_the_results(serve):
    _, handler = _anilist("anilist_natsumes_book_of_friends_anime_top10.json")
    serve(handler)
    found = asyncio.run(anime_manga.fetch_anime(Work("anime", "Natsume's Book of Friends", "Brain's Base", 2008)))
    assert found.metadata["ref"] == "anilist:4081" and len(found.reviews) == 4


def test_anilist_never_takes_a_spin_off_from_another_year_that_shares_only_the_title(serve):
    _, handler = _anilist("anilist_natsumes_book_of_friends_anime.json")
    serve(handler)
    found = asyncio.run(anime_manga.fetch_anime(Work("anime", "Natsume's Book of Friends", "Brain's Base", 2008)))
    assert found.metadata == {} and found.reviews == ()


def test_anilist_returns_nothing_when_no_candidate_matches(serve):
    _, handler = _anilist("anilist_hunter_x_hunter_anime.json")
    serve(handler)
    found = asyncio.run(anime_manga.fetch_anime(Work("anime", "Cowboy Bebop", "Sunrise", 1998)))
    assert found.metadata == {} and found.reviews == ()


DUNE_SEARCH = [
    {"id": 1170608, "title": "Dune: Part Three", "release_date": "2026-12-15", "popularity": 310.2},
    {"id": 693134, "title": "Dune: Part Two", "release_date": "2024-02-27", "popularity": 160.7},
    {"id": 438631, "title": "Dune", "release_date": "2021-09-15", "popularity": 120.4},
    {"id": 841, "title": "Dune", "release_date": "1984-12-14", "popularity": 30.9},
]
DIRECTORS = {1170608: "Denis Villeneuve", 693134: "Denis Villeneuve", 438631: "Denis Villeneuve", 841: "David Lynch"}


def _tmdb_movies(request: httpx.Request) -> dict:
    if request.url.path.endswith("/search/movie"):
        return {"results": DUNE_SEARCH}
    movie_id = int(request.url.path.rsplit("/", 1)[1])
    movie = next(m for m in DUNE_SEARCH if m["id"] == movie_id)
    return movie | {"credits": {"crew": [{"job": "Director", "name": DIRECTORS[movie_id]}]},
                    "reviews": {"results": []}}


@pytest.mark.parametrize("work, ref", [
    (Work("film", "Dune", "Denis Villeneuve", 2021), "tmdb:movie/438631"),
    (Work("film", "Dune", "David Lynch", 1984), "tmdb:movie/841"),
])
def test_tmdb_picks_the_film_from_the_works_year_not_a_more_popular_sequel(serve, monkeypatch, work, ref):
    monkeypatch.setattr(settings, "tmdb_api_key", "test")
    serve(_tmdb_movies)
    assert asyncio.run(film.fetch(work)).metadata["ref"] == ref

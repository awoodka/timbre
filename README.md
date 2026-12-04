# Timbre

Timbre finds books, films, shows, anime, manga and games by how they make you feel. It's live at **[timbre.alexwoodka.com](https://timbre.alexwoodka.com)**, where anyone can browse the catalogue, explore the map, compose a mood and run three free-text searches a day. Rating things and getting recommendations for you need a free account.

Most recommendation engines sort by genre, so liking one space opera gets you nine more space operas, whether or not any of them feel like the one you liked. I wanted something that could tell me which game hits the way a particular novel did.

The idea is that what you're after when you love something is mostly how it made you feel, and that carries across mediums. So Timbre scores every work on the same set of feelings and puts them all in one shared space, where "what feels like this?" becomes a nearest-neighbor search. Some of what that turns up in the current catalogue:

- Outer Wilds' closest book is Piranesi (0.75 cosine similarity), and Piranesi's closest game is Hollow Knight (0.82).
- Stardew Valley sits right next to the Barakamon anime (0.92) and Ted Lasso (0.86).
- Cormac McCarthy's novel The Road comes out closer to No Country for Old Men (0.77) than to its own film adaptation (0.66).
- The Great Gatsby and Baz Luhrmann's film of it have almost nothing in common (−0.09). The film scores high on joy, frenetic energy and sensuality, while the book is mostly melancholy with a bleak ending.

![The catalogue page](docs/screenshots/catalogue.png)

## How it works

Every work goes through Claude Haiku 5.5 twice, at medium effort. Before the first call, Timbre gathers what people have written about the work: the themes, style, reception and legacy sections of its English Wikipedia article, user reviews from TMDB for films and shows, and user reviews from AniList for anime and manga. The first call reads those sources and the work's metadata and writes a two-paragraph profile of its emotional signature and arc. The second reads only that profile and scores the work from 0 to 1 on 31 dimensions: 25 felt emotions (isolation, wonder, dread, melancholy, warmth, nostalgia, grief, hope, stillness and so on) and 6 structural ones for the shape of the experience (pacing, emotional complexity, predictability, catharsis, emotional trajectory, and how the ending lands).

Those scores become a 31-dimensional vector, the work's emotional fingerprint, and similarity is the cosine between two vectors, computed in Postgres with pgvector. Before normalizing, each vector has the catalogue's average subtracted from it. That step matters because the catalogue leans dark. The highest averages are tension (0.50) and melancholy (0.48), and the lowest are serenity (0.20) and confusion (0.21). Without centering, works would match mostly on the heaviness they all share. Since the average moves whenever a work is added, adding one re-centers the whole catalogue.

Recommendations for you come from your ratings. When you rate something, you mark how strongly each of its top six emotions landed for you, from −2 to +2, and you can add stars if you want. After four ratings, Timbre turns those marks into a weight vector and ranks the catalogue against it. It also runs k-means over the works you loved, and if they split cleanly into groups (a silhouette score of at least 0.5), it treats them as up to three separate modes. That way a quiet, melancholy streak and a taste for thrillers each get their own row on your For You page instead of being averaged into one. Each row is spread out with maximal marginal relevance (MMR), which trades a little similarity for variety, so it isn't twelve versions of the same thing.

## What you can do with it

- Rate things by how they made you feel. Your For You page then has a row per mode, plus preset rows for comfort, awe, a thrill, something tender, uplifting endings and a good cry.
- Describe a feeling in plain words, like "something tense and lonely that ends on a little bit of hope." Gemini turns that into emotions to seek and avoid, an ending tone and an optional medium, and Timbre searches with those. The model never picks titles itself.
- Compose a mood by hand. Tap feelings to seek or avoid them, choose how you want it to end, and press Find it.
- Ask why something was recommended. Gemini writes a short note based on the rated works closest to it in feeling. Notes are cached, and you can regenerate one.
- Explore the catalogue as a 3D map. The axes are distressing to pleasant, calm to intense and intimate to epic, you can swap any of them for a single emotion, and a marker shows where your taste sits.
- See your own fingerprint on the Your Taste page: the emotions you're drawn to, the ones you steer around, and how you like things to end.
- Add a work that isn't in the catalogue yet. Timbre looks it up, pulls metadata and a cover, and scores it in the background.

## Where it is

This is a working prototype. I'm building it to the point where I can hand it to friends and have it feel real. The catalogue is 500 works I picked by hand: 100 each of books, films, shows and games, and 50 each of anime and manga. Music is what I most want to add next, since a song has no plot to lean on and would be the cleanest test of the idea.

Accounts are free, but I pay for every new work (two Claude calls) and every explanation and described-feeling search (one Gemini call each). So each account gets a daily allowance (5 new works, 20 explanations and 30 searches), and there's a site-wide cap on top of that.

Each fingerprint is one model's reading of a work, so the scores are interpretations. The first catalogue was also meant to draw on web context, and most of it never arrived. A scraper was supposed to find critical essays and Reddit threads about each work, but 390 of the 500 works got no essays, none got Reddit threads, and a lot of what it did find was off target (dictionary and grammar sites, streaming pages). So the rebuild reads sources that have an API instead: Wikipedia, TMDB reviews and AniList reviews. In a check of all 500 works before any scoring, 484 got text from their Wikipedia article, 272 of the 300 films, shows, anime and manga got user reviews, and 5 got neither, so their profiles rest on metadata and what Claude already knows. If a source turns out to be about a different work, such as an adaptation or a namesake, Claude names it and leaves it out of the profile.

The first catalogue's profiles were also cut short. I let a token cap trim the long ones, betting that the dominant emotions came up first, but Gemini's hidden thinking counted against the same cap, so 207 of the 500 profiles stopped mid-sentence. Now the cap is 8,000 output tokens a call, far above what a profile needs. The largest of the 500 profiles was 1,447 tokens. Timbre also stores a profile only when Claude finishes it (`stop_reason` is `end_turn`). A response that hits the cap or is refused marks the work failed, and the next `seed --analyze` run tries it again.

## Built with

The frontend is Next.js 14 (App Router, plain JSX) with Plotly for the 3D map and Recharts for the charts. The backend is FastAPI with async SQLAlchemy, and the database is Postgres 16 with pgvector. Claude Haiku 5.5, through the Anthropic Python SDK, writes the profiles and the scores. Gemini 2.5 Flash, through the google-genai SDK, does the free-text search and the explanations. Metadata and covers come from TMDB for films and shows, RAWG for games, and AniList for anime and manga. Books get metadata from Google Books, and their cover is the lead image of their Wikipedia article, usually the first edition's cover. The text each profile reads comes from Wikipedia, TMDB user reviews and AniList user reviews.

## Running it

Everything runs as one Docker Compose stack.

```bash
cp .env.example .env     # add ANTHROPIC_API_KEY, GEMINI_API_KEY, TMDB_API_KEY and RAWG_API_KEY
make up                  # Postgres, the API and the web app, with hot reload
```

The backend won't start without a Gemini key. It starts without an Anthropic key, but then it can't analyze works. `seed --analyze` stops before it analyzes anything, and a work someone adds is marked failed. The TMDB and RAWG keys are only needed for films, shows and games, and books, anime and manga need no key. `SECRET_KEY` and `COOKIE_SECURE` only matter for the production stack, and the daily allowances are defaults in `backend/app/config.py` (to override one without editing code, add it, e.g. `DAILY_NEW_WORKS_PER_USER`, to the backend's `environment` in the compose file, since the backend only sees the variables listed there). The app runs at http://localhost:3000, the API at http://localhost:8000 (with interactive docs at `/docs`), and Postgres on port 5432.

To load the starter catalogue, score it and fetch covers:

```bash
docker compose exec backend python -m seed
docker compose exec backend python -m seed --analyze --limit 2 --max-cost 1
docker compose exec backend python -m seed --analyze
docker compose exec backend python -m backfill_covers
```

`seed` adds the 500 starter works as pending. `seed --analyze` adds any that are missing, then analyzes every work that is pending, failed, or was analyzed by another version of the pipeline. `--limit N` takes at most N works per medium, which makes a cheap pilot. `--max-cost D` stops the run before the next work once it has spent D dollars (5 by default). Each work commits on its own, so you can stop a run at any point. Rerun `seed --analyze` until it reports no failures. Every run ends with a report of what it spent, the tokens in and out for each of the two calls, the largest output against the cap, and the projected cost of the works still left. Works are analyzed one at a time. All 500 works cost $0.62, about $0.0012 a work, and took about 100 minutes.

To see what each work's sources return before you pay for anything, run `seed --sources`:

```bash
docker compose exec backend python -m seed --sources --out /app/coverage.json
```

It touches neither the database nor Claude. It prints the Wikipedia article and the provider entry each starter work matched, how many texts it got, and a count by medium, so you can spot a wrong match. All 500 works took about 100 minutes when I ran it, because Wikipedia allows about one request a second and sometimes asks for a longer wait.

`make rebuild` picks up dependency changes, `make logs` tails everything, `make ps` shows what's running, and `make down` stops the stack (the database volume stays). `make prod` brings up the hardened production stack, which is meant to sit behind a Cloudflare Tunnel.

A change to the model, the prompts or the dimensions changes the pipeline version, which marks every analyzed work stale, and the next `seed --analyze` redoes them. The backend also has two maintenance scripts. `rebuild_embeddings.py` recomputes the centered vectors, and `eval_recommend.py` prints a report card on recommendation quality. The tests in `backend/tests/test_sources.py` and `backend/tests/test_analysis.py` need no database, network or API key. The rest run against the seeded database and need at least 40 scored works. Most of them check the scores themselves (does Fleabag come out melancholy, do cozy games cluster), and 19 of the 419 fail against the current catalogue; they're there to show where the scoring falls short, so I haven't loosened them. pytest isn't in the image, so install it first:

```bash
docker compose exec backend sh -c "pip install pytest && python -m pytest"
```

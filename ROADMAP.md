# Timbre roadmap

This started as the post-MVP list in April 2026. Updated in September and December 2026 to show what's been built since.

## Done

- **Cross-media.** Films, shows, anime, manga and games sit alongside books in the same 31-dimension space, and recommendations cross mediums freely (`backend/tests/test_cross_media.py` checks this).
- **Natural-language search.** It works differently from the original plan: Gemini turns the request into emotions to seek and avoid, an ending tone and an optional medium, instead of embedding the query text.
- **Explanations.** "Why this fits you" is generated on demand from your closest rated works and cached. Re-ranking stayed deterministic (MMR for variety, an optional enjoyment tilt, a penalty for the wrong kind of ending) rather than an LLM pass over the top 20.
- **Batch re-analysis** when the model, prompts or dimensions change. The change marks every analyzed work stale, and `seed --analyze` redoes them. `rebuild_embeddings.py` recomputes the centered vectors.
- **Accounts and taste.** Accounts, a saved list, a taste profile built from per-emotion ratings, taste modes, the Your Taste page, and a "you are here" marker on the Explore map.
- **Metadata** from Google Books, TMDB, RAWG (instead of IGDB) and AniList (instead of Jikan, which timed out on every request from the server). Book covers are the lead image of each book's Wikipedia article (instead of Open Library, which loaded slowly in browsers and not at all from the server).
- **Complete profiles.** Gemini's thinking tokens shared the profile call's tight token cap, so 207 of 500 profiles were cut off. Profiles and scores now come from Claude Haiku 5.5 with an 8,000-token cap per call, and a response is stored only when Claude finishes it. A cut-off or refused response marks the work failed, and the next `seed --analyze` retries it.
- **Better context for scoring.** The essay and Reddit scraper is gone. Each profile now reads the themes, style, reception and legacy sections of the work's Wikipedia article, plus TMDB user reviews for films and shows and AniList user reviews for anime and manga. `seed --sources` shows what each work gets before any money is spent.
- **Open sign-ups and user-added works.** Anyone can make an account and add what's missing. Daily allowances on the actions that call Claude or Gemini (`backend/app/services/quota.py`) keep the bill bounded.

## Not done

- **Music.** The medium I most want to add next.
- **Few-shot calibration.** The scoring prompt has anchor values but no scored examples, so runs can drift.
- **Score corrections.** Let people adjust a work's scores. Today's per-emotion ratings describe your reaction, not the work.
- **A text embedding** of each emotional profile stored next to the 31 scores, for richer similarity search while keeping the scores for visualization and explanations.

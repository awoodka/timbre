import asyncio
import html
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Literal

import httpx

USER_AGENT = "TimbreBot/1.0"

SYNOPSIS_CHARS = 1_500
WIKIPEDIA_CHARS = 10_000
REVIEWS_PER_WORK = 4
REVIEW_CHARS = 3_000
MIN_TEXT_CHARS = 200


@dataclass(frozen=True)
class Work:
    medium: str
    title: str
    creator: str
    year: int | None = None


@dataclass(frozen=True)
class HumanText:
    provider: Literal["wikipedia", "tmdb", "anilist"]
    kind: Literal["critical", "audience"]
    label: str
    url: str
    text: str
    clipped_from: int | None = None

    @classmethod
    def make(cls, *, provider, kind, label: str, url: str, raw: str, cap: int) -> "HumanText | None":
        text = clean_markup(raw)
        if len(text) < MIN_TEXT_CHARS:
            return None
        clipped = clip(text, cap)
        return cls(provider, kind, label, url, clipped,
                   len(text) if len(clipped) < len(text) else None)


@dataclass(frozen=True)
class Found:
    metadata: dict
    reviews: tuple[HumanText, ...] = ()


@dataclass(frozen=True)
class Dossier:
    work: Work
    metadata: dict
    synopsis: str
    article: str | None
    texts: tuple[HumanText, ...]

    def provenance(self) -> dict:
        meta = self.metadata
        return {
            "metadata": {k: meta.get(k) for k in ("ref", "title", "published_date", "cover_image_url")
                         if meta.get(k)},
            "article": self.article,
            "texts": [
                {"provider": t.provider, "kind": t.kind, "label": t.label, "url": t.url,
                 "chars": len(t.text), "clipped_from": t.clipped_from}
                for t in self.texts
            ],
            "human_chars": sum(len(t.text) for t in self.texts),
        }


def tmdb_reviews(details: dict) -> tuple[HumanText, ...]:
    out = []
    for r in sorted(details.get("reviews", {}).get("results", []),
                    key=lambda r: -len(r.get("content") or "")):
        rating = (r.get("author_details") or {}).get("rating")
        label = f"TMDB review by {r.get('author') or 'anonymous'}" + (f" ({rating:g}/10)" if rating else "")
        text = HumanText.make(provider="tmdb", kind="audience", label=label, url=r.get("url", ""),
                              raw=r.get("content") or "", cap=REVIEW_CHARS)
        if text:
            out.append(text)
    return tuple(out[:REVIEWS_PER_WORK])


class SourceUnavailable(Exception):
    def __init__(self, provider: str, detail: str):
        super().__init__(f"{provider}: {detail}")
        self.provider = provider


class Throttle:
    def __init__(self, interval: float):
        self._interval = interval
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self, at_least: float = 0.0) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = max(self._next - now, at_least)
            if delay > 0:
                await asyncio.sleep(delay)
            self._next = time.monotonic() + self._interval


async def get_json(client: httpx.AsyncClient, method: str, url: str, *, provider: str,
                   throttle: Throttle | None = None, attempts: int = 4, **kwargs) -> dict:
    last, backoff = "", 0.0
    for attempt in range(attempts):
        if throttle:
            await throttle.wait(backoff)
        elif backoff:
            await asyncio.sleep(backoff)
        try:
            r = await client.request(method, url, **kwargs)
        except httpx.TransportError as e:
            last, backoff = repr(e), 2.0 ** (attempt + 1)
            continue
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                raise SourceUnavailable(provider, "response was not JSON")
        last = f"HTTP {r.status_code}"
        if r.status_code not in (429, 500, 502, 503, 504):
            raise SourceUnavailable(provider, last)
        try:
            backoff = min(float(r.headers.get("retry-after", "")), 60.0)
        except ValueError:
            backoff = 2.0 ** (attempt + 1)
    raise SourceUnavailable(provider, f"{last} after {attempts} attempts")


_MARKUP = [
    (re.compile(r"\r\n?"), "\n"),
    (re.compile(r"(?<![\w])(?:img|image|webm|youtube)\d*%?\([^)]*\)", re.I), ""),
    (re.compile(r"~!|!~|~~~"), ""),
    (re.compile(r"<br\s*/?>", re.I), "\n"),
    (re.compile(r"</?(?:p|div|h\d|li|ul|ol|blockquote|center|hr)\b[^>]*>", re.I), "\n"),
    (re.compile(r"<[^>]+>"), ""),
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""),
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
    (re.compile(r"(\*\*|__)(.+?)\1", re.S), r"\2"),
    (re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])"), r"\1"),
    (re.compile(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])"), r"\1"),
    (re.compile(r"~~(.+?)~~"), r"\1"),
    (re.compile(r"^[ \t]*#{1,6}[ \t]*", re.M), ""),
    (re.compile(r"^[ \t]*(?:[-*_][ \t]*){3,}$", re.M), ""),
    (re.compile(r"[ \t ]+"), " "),
    (re.compile(r" *\n *"), "\n"),
    (re.compile(r"\n{3,}"), "\n\n"),
]


def clean_markup(text: str) -> str:
    text = html.unescape(text or "")
    for pattern, repl in _MARKUP:
        text = pattern.sub(repl, text)
    return text.strip()


_SENTENCE_END = re.compile(r"[.!?][\"'”’)\]]*(?=\s)")


def clip(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    head = text[: cap + 1]
    cut = head.rfind("\n\n", 0, cap)
    if cut < cap // 2:
        ends = [m.end() for m in _SENTENCE_END.finditer(head) if m.end() <= cap]
        cut = ends[-1] if ends else -1
    if cut < cap // 2:
        cut = head.rfind(" ", 0, cap)
    if cut <= 0:
        cut = cap
    return text[:cut].rstrip()


def near_year(year: int | None, date: str | None) -> bool:
    y = (date or "")[:4]
    return bool(year and y.isdigit() and abs(int(y) - year) <= 1)


def normalize_title(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").replace("×", "x")).encode("ascii", "ignore").decode()
    s = re.sub(r"['’`]", "", s.lower()).replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _flat_name(s: str) -> str:
    flat = normalize_title(s).replace(" ", "")
    return flat.replace("ou", "o").replace("oo", "o").replace("uu", "u")


def same_name(a: str, b: str) -> bool:
    a_flat, b_flat = _flat_name(a), _flat_name(b)
    if not a_flat or not b_flat:
        return False
    return a_flat == b_flat or (min(len(a_flat), len(b_flat)) >= 4 and (a_flat in b_flat or b_flat in a_flat))

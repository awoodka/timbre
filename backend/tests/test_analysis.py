"""What analyze_item writes to a work for each way a Claude call can end.

No network, no database and no API key: gather is replaced by a fixed dossier and the
Anthropic client by one that returns real SDK Message objects.
"""

import asyncio
import json

import anthropic
import httpx
import pytest
from anthropic.types import Message

from app.dimensions import DIMENSION_KEYS
from app.models.media import MediaItem
from app.services import emotional_analysis as ea
from app.services.sources import Dossier, HumanText, SourceUnavailable, Work

WORK = Work("film", "Schindler's List", "Steven Spielberg", 1993)
DOSSIER = Dossier(
    WORK,
    {"title": "Schindler's List", "categories": ["Drama", "History"], "ref": "tmdb:movie/424",
     "cover_image_url": "https://image.tmdb.org/t/p/w500/poster.jpg"},
    "The true story of Oskar Schindler.",
    "Schindler's List",
    (HumanText("wikipedia", "critical", "Wikipedia: Themes", "https://en.wikipedia.org/wiki/x#Themes",
               "Critics describe a slow descent into horror. " * 10),),
)
PROFILE = {"off_target_sources": [], "dominant_emotions": ["grief", "dread", "moral awe"],
           "arc": "dread → grief, then fragile hope", "texture": "A **grief** that never lifts.",
           "trajectory": "It descends, then lands on a small mercy."}
SCORES = {k: 0.5 for k in DIMENSION_KEYS} | {"grief": 1.4, "joy": -0.2}


def message(stop_reason: str, payload: dict | None = None, *, output_tokens: int = 900,
            stop_details: dict | None = None) -> Message:
    content = [{"type": "thinking", "thinking": "", "signature": "sig"}]
    if payload is not None:
        content.append({"type": "text", "text": json.dumps(payload)})
    return Message.model_validate({
        "id": "msg_test", "type": "message", "role": "assistant", "model": ea.MODEL,
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "stop_details": stop_details,
        "usage": {"input_tokens": 5000, "output_tokens": output_tokens,
                  "output_tokens_details": {"thinking_tokens": output_tokens - 300}},
    })


class FakeClient:
    def __init__(self, *outcomes):
        self.outcomes, self.requests = list(outcomes), []
        self.messages = self

    async def create(self, **request):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeSession:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1


def new_item(**fields) -> MediaItem:
    return MediaItem(**{"medium": WORK.medium, "title": WORK.title, "creator": WORK.creator,
                        "metadata_": {"year": 1993}, "analysis_status": "pending", **fields})


@pytest.fixture
def analyze(monkeypatch):
    def run(*outcomes, item=None, gather_error=None):
        client = FakeClient(*outcomes)

        async def gather(work):
            if gather_error:
                raise gather_error
            return DOSSIER

        monkeypatch.setattr(ea, "_client", lambda: client)
        monkeypatch.setattr(ea, "gather", gather)
        item = item if item is not None else new_item()
        session = FakeSession()
        record = asyncio.run(ea.analyze_item(session, item))
        return record, item, client, session

    return run


def stored(item: MediaItem) -> dict:
    return json.loads(item.raw_response)


def test_end_turn_with_valid_json_completes_the_work(analyze):
    record, item, client, session = analyze(message("end_turn", PROFILE), message("end_turn", SCORES))
    assert record.completed and item.analysis_status == "completed" and session.commits == 1
    assert item.description == (
        "A **grief** that never lifts.\n\nIt descends, then lands on a small mercy.\n\n"
        "Dominant emotions: grief, dread, moral awe\nArc & resolution: dread → grief, then fragile hope")
    assert item.emotion_breakdown["grief"] == 1.0 and item.emotion_breakdown["joy"] == 0.0
    assert set(item.emotion_breakdown) == set(DIMENSION_KEYS) and len(item.emotion_vector) == len(DIMENSION_KEYS)
    assert item.cover_image_url == DOSSIER.metadata["cover_image_url"]
    raw = stored(item)
    assert raw["pipeline"] == ea.PIPELINE_VERSION and raw["status"] == "completed"
    assert [(c["step"], c["stop_reason"], c["output_tokens"]) for c in raw["calls"]] == [
        ("profile", "end_turn", 900), ("scores", "end_turn", 900)]
    assert raw["cost_usd"] == pytest.approx(2 * (5000 * 0.10 + 900 * 0.50) / 1e6)


def test_emotion_labels_lose_markdown_and_the_paragraphs_keep_it(analyze):
    marked = PROFILE | {"dominant_emotions": ["**grief**", "*dread*", "__moral awe__"]}
    record, item, _, _ = analyze(message("end_turn", marked), message("end_turn", SCORES))
    assert record.completed
    assert stored(item)["profile"]["dominant_emotions"] == ["grief", "dread", "moral awe"]
    assert "A **grief** that never lifts." in item.description
    assert "Dominant emotions: grief, dread, moral awe\n" in item.description


def test_requests_use_haiku_at_medium_effort_with_structured_output(analyze):
    _, _, client, _ = analyze(message("end_turn", PROFILE), message("end_turn", SCORES))
    for request, schema in zip(client.requests, (ea.PROFILE_SCHEMA, ea.SCORES_SCHEMA)):
        assert request["model"] == "claude-haiku-5-5"
        assert request["thinking"] == {"type": "adaptive"}
        assert request["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": schema}}
        assert request["messages"][-1]["role"] == "user"
        assert not {"temperature", "top_p", "top_k"} & set(request)
    assert "Critics describe a slow descent" in client.requests[0]["messages"][0]["content"]
    assert "A **grief** that never lifts." in client.requests[1]["messages"][0]["content"]
    assert "Critics describe" not in client.requests[1]["messages"][0]["content"]


def test_a_profile_cut_off_by_max_tokens_is_never_stored(analyze):
    record, item, client, _ = analyze(message("max_tokens", output_tokens=ea.MAX_TOKENS))
    assert not record.completed and record.profile is None
    assert item.analysis_status == "failed" and item.description is None and item.emotion_breakdown is None
    raw = stored(item)
    assert raw["failure"]["reason"] == "truncated" and raw["failure"]["step"] == "profile"
    assert raw["calls"][0]["output_tokens"] == ea.MAX_TOKENS and raw["cost_usd"] > 0
    assert len(client.requests) == 1


def test_a_refusal_is_recorded_with_its_category_and_yields_no_profile(analyze):
    refusal = message("refusal", stop_details={"type": "refusal", "category": "general_harms",
                                               "explanation": "declined"})
    record, item, _, _ = analyze(refusal)
    assert not record.completed and record.profile is None and item.description is None
    failure = stored(item)["failure"]
    assert failure["reason"] == "refused" and "general_harms" in failure["detail"]


def test_a_failed_reanalysis_keeps_the_previous_fingerprint_and_counts_both_calls(analyze):
    old = new_item(description="old profile", emotion_breakdown={"grief": 0.9}, analysis_status="completed")
    record, item, _, _ = analyze(message("end_turn", PROFILE), message("max_tokens", output_tokens=ea.MAX_TOKENS), item=old)
    assert not record.completed and item.analysis_status == "failed"
    assert item.description == "old profile" and item.emotion_breakdown == {"grief": 0.9}
    raw = stored(item)
    assert raw["failure"] == {"reason": "truncated", "step": "scores", "detail": "stop_reason=max_tokens"}
    assert [c["step"] for c in raw["calls"]] == ["profile", "scores"]


def test_a_source_outage_fails_the_work_before_any_claude_call(analyze):
    record, item, client, _ = analyze(gather_error=SourceUnavailable("wikipedia", "HTTP 429 after 4 attempts"))
    assert not record.completed and client.requests == [] and record.cost_usd == 0
    assert stored(item)["failure"]["reason"] == "source_unavailable"


def test_a_transient_api_error_is_recorded_not_raised(analyze):
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    record, item, _, _ = analyze(error)
    assert not record.completed and stored(item)["failure"]["reason"] == "api_error"


def test_a_bad_key_is_recorded_and_stops_the_caller(analyze):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.AuthenticationError("invalid x-api-key", response=httpx.Response(401, request=request), body=None)
    item = new_item()
    with pytest.raises(anthropic.AuthenticationError):
        analyze(error, item=item)
    assert item.analysis_status == "failed" and stored(item)["failure"]["reason"] == "config_error"


def test_needs_analysis(analyze):
    _, current, _, _ = analyze(message("end_turn", PROFILE), message("end_turn", SCORES))
    gemini_era = new_item(analysis_status="completed",
                          raw_response=json.dumps({"medium": "film", "profile": "...", "scores": {}}))
    older = new_item(analysis_status="completed", raw_response=json.dumps({"pipeline": "000000000000"}))
    not_json = new_item(analysis_status="completed", raw_response="something went wrong")
    assert ea.needs_analysis(new_item(analysis_status="pending"))
    assert ea.needs_analysis(new_item(analysis_status="failed"))
    assert not ea.needs_analysis(current)
    assert ea.needs_analysis(gemini_era) and ea.needs_analysis(older) and ea.needs_analysis(not_json)

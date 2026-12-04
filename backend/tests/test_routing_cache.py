"""Regression tests for RoutingEngine Redis candidate discovery cache."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.routing.candidates import Candidate, CandidateDiscoveryResult
from app.services.routing.engine import RoutingEngine
from app.services.routing.scoring import ScoreBreakdown, ScoredCandidate


def _make_ctx(user_id=None, key_id=None, model="groq:llama-3.3-70b-versatile"):
    uid = user_id or uuid.uuid4()
    kid = key_id or uuid.uuid4()
    policy = SimpleNamespace(
        routing_mode="preset",
        routing_preset="balanced",
        quality_weight=Decimal("0.2500"),
        speed_weight=Decimal("0.2500"),
        availability_weight=Decimal("0.2500"),
        cost_weight=Decimal("0.2500"),
    )
    return SimpleNamespace(
        user=SimpleNamespace(id=uid),
        key=SimpleNamespace(id=kid),
        policy=policy,
        requested_model=model,
        alias=None,
        is_explicit=True,
        requires_tools=False,
        requires_vision=False,
        requires_streaming=False,
        requires_structured_output=False,
    )


def _make_scored_candidate() -> ScoredCandidate:
    cand = Candidate(
        provider="groq",
        provider_model_id="llama-3.3-70b-versatile",
        gateway_model_id="groq:llama-3.3-70b-versatile",
        credential_id=uuid.uuid4(),
        credential_display_name="Groq Prod",
        canonical_model_id=uuid.uuid4(),
        canonical_name="Llama 3.3 70B",
        context_window=131072,
        max_output_tokens=8192,
        input_price_per_million=Decimal("0.59"),
        output_price_per_million=Decimal("0.79"),
        supports_streaming=True,
        supports_tools=True,
        supports_structured_output=True,
        supports_vision=False,
        supports_reasoning=False,
        input_modalities=["text"],
        output_modalities=["text"],
        availability_status="available",
        last_seen_at=datetime.now(UTC),
        capability_metadata={"tier": "production"},
        provider_model=None,
    )
    breakdown = ScoreBreakdown(
        final_score=0.9123,
        quality_score=0.9,
        speed_score=0.95,
        availability_score=0.99,
        cost_score=0.8,
        effective_weights={"quality": 0.25, "speed": 0.25, "availability": 0.25, "cost": 0.25},
        data_confidence="high",
        missing_measurements=[],
        explanation="Balanced score",
    )
    return ScoredCandidate(candidate=cand, score_breakdown=breakdown)


@pytest.mark.asyncio
async def test_routing_cache_cold_and_warm_round_trip():
    engine = RoutingEngine()
    sc = _make_scored_candidate()
    ctx = _make_ctx()
    mock_db = AsyncMock()

    engine.discovery_service = MagicMock()
    engine.discovery_service.discover_candidates = AsyncMock(
        return_value=CandidateDiscoveryResult(eligible=[sc.candidate], excluded={})
    )
    engine.metrics_service = MagicMock()
    engine.metrics_service.get_metrics_for_candidates = AsyncMock(return_value={})
    engine.scorer = MagicMock()
    engine.scorer.resolve_effective_weights = MagicMock(return_value=sc.score_breakdown.effective_weights)
    engine.scorer.rank_candidates = MagicMock(return_value=[sc])

    store: dict[str, object] = {}

    async def fake_get(k: str):
        return store.get(k)

    async def fake_set(k: str, v: object, ttl_seconds: int = 15):
        store[k] = v

    with (
        patch("app.services.routing.engine.get_cached_json", side_effect=fake_get),
        patch("app.services.routing.engine.set_cached_json", side_effect=fake_set),
    ):
        cold = await engine.get_ranked_candidates(mock_db, ctx)
        assert len(cold) == 1
        assert len(store) == 1
        assert engine.discovery_service.discover_candidates.call_count == 1

        warm = await engine.get_ranked_candidates(mock_db, ctx)
        assert len(warm) == 1
        assert engine.discovery_service.discover_candidates.call_count == 1
        assert warm[0].candidate.credential_id == sc.candidate.credential_id
        assert warm[0].candidate.input_price_per_million == Decimal("0.59")
        assert warm[0].score_breakdown.final_score == pytest.approx(0.9123, rel=1e-4)


@pytest.mark.asyncio
async def test_routing_cache_user_and_key_isolation():
    engine = RoutingEngine()
    sc = _make_scored_candidate()
    ctx_a = _make_ctx()
    ctx_b = _make_ctx()
    mock_db = AsyncMock()

    engine.discovery_service = MagicMock()
    engine.discovery_service.discover_candidates = AsyncMock(
        return_value=CandidateDiscoveryResult(eligible=[sc.candidate], excluded={})
    )
    engine.metrics_service = MagicMock()
    engine.metrics_service.get_metrics_for_candidates = AsyncMock(return_value={})
    engine.scorer = MagicMock()
    engine.scorer.resolve_effective_weights = MagicMock(return_value=sc.score_breakdown.effective_weights)
    engine.scorer.rank_candidates = MagicMock(return_value=[sc])

    store: dict[str, object] = {}

    async def fake_get(k: str):
        return store.get(k)

    async def fake_set(k: str, v: object, ttl_seconds: int = 15):
        store[k] = v

    with (
        patch("app.services.routing.engine.get_cached_json", side_effect=fake_get),
        patch("app.services.routing.engine.set_cached_json", side_effect=fake_set),
    ):
        await engine.get_ranked_candidates(mock_db, ctx_a)
        await engine.get_ranked_candidates(mock_db, ctx_b)
        assert len(store) == 2
        assert engine.discovery_service.discover_candidates.call_count == 2


@pytest.mark.asyncio
async def test_routing_cache_malformed_payload_falls_back_to_db():
    engine = RoutingEngine()
    sc = _make_scored_candidate()
    ctx = _make_ctx()
    mock_db = AsyncMock()

    engine.discovery_service = MagicMock()
    engine.discovery_service.discover_candidates = AsyncMock(
        return_value=CandidateDiscoveryResult(eligible=[sc.candidate], excluded={})
    )
    engine.metrics_service = MagicMock()
    engine.metrics_service.get_metrics_for_candidates = AsyncMock(return_value={})
    engine.scorer = MagicMock()
    engine.scorer.resolve_effective_weights = MagicMock(return_value=sc.score_breakdown.effective_weights)
    engine.scorer.rank_candidates = MagicMock(return_value=[sc])

    with (
        patch("app.services.routing.engine.get_cached_json", new=AsyncMock(return_value=[{"bad": "data"}])),
        patch("app.services.routing.engine.set_cached_json", new=AsyncMock()),
    ):
        res = await engine.get_ranked_candidates(mock_db, ctx)
        assert len(res) == 1
        assert engine.discovery_service.discover_candidates.call_count == 1


def test_health_aware_ranking_penalizes_unreliable_fast_model():
    """Task 2: fast but unreliable model must not outrank healthy model under speed or balanced presets."""
    from app.services.routing.metrics import CandidateMetrics
    from app.services.routing.scoring import ModelScorer

    scorer = ModelScorer()
    fast_unreliable = _make_scored_candidate().candidate
    fast_unreliable.provider = "openrouter"
    fast_unreliable.provider_model_id = "gemma-4"

    healthy = _make_scored_candidate().candidate
    healthy.provider = "groq"
    healthy.provider_model_id = "gpt-oss-20b"

    unmeasured = _make_scored_candidate().candidate
    unmeasured.provider = "gemini"
    unmeasured.provider_model_id = "gemini-3.8-flash"

    metrics_map = {
        ("openrouter", "gemma-4", fast_unreliable.credential_id): CandidateMetrics(
            sample_count=10, avg_latency_ms=200.0, non_streaming_avg_latency_ms=200.0,
            success_rate=0.2, data_confidence="high",
        ),
        ("groq", "gpt-oss-20b", healthy.credential_id): CandidateMetrics(
            sample_count=10, avg_latency_ms=600.0, non_streaming_avg_latency_ms=600.0,
            success_rate=1.0, data_confidence="high",
        ),
    }

    for preset in ("balanced", "speed_first"):
        weights = scorer.resolve_effective_weights(
            routing_mode="preset", routing_preset=preset,
            quality_weight=0.25, speed_weight=0.25, availability_weight=0.25, cost_weight=0.25,
        )
        ranked = scorer.rank_candidates([fast_unreliable, healthy, unmeasured], metrics_map, weights)
        assert ranked[0].candidate.provider == "groq"
        assert ranked[-1].candidate.provider == "openrouter"
        # Unmeasured model receives neutral 0.50 speed and 0.75 availability
        unm = next(r for r in ranked if r.candidate.provider == "gemini")
        assert unm.score_breakdown.speed_score == pytest.approx(0.50)
        assert unm.score_breakdown.availability_score == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_free_only_never_uses_cached_candidates():
    engine = RoutingEngine()
    ctx = _make_ctx(model="auto")
    ctx.policy.maximum_cost_per_request = Decimal("0")
    engine.discovery_service = MagicMock(
        discover_candidates=AsyncMock(
            return_value=CandidateDiscoveryResult(eligible=[], excluded={})
        )
    )
    with patch("app.services.routing.engine.get_cached_json", new=AsyncMock()) as get_cache:
        assert await engine.get_ranked_candidates(AsyncMock(), ctx) == []
        get_cache.assert_not_awaited()
    engine.discovery_service.discover_candidates.assert_awaited_once()

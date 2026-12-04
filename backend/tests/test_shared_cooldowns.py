"""Regression tests for shared Redis-backed cooldowns and auto-routing failover."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.gateway_errors import OpenAIHTTPException
from app.models.reliability import CredentialHealth, HealthStatus
from app.providers.exceptions import ProviderTimeoutError, RateLimitError
from app.schemas.chat import (
    ChatChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    ChatResponseMessage,
    CompletionUsage,
)
from app.services.reliability.cooldown_manager import CooldownManager
from app.services.reliability.error_classifier import ClassifiedError, ErrorCategory
from app.services.reliability.failover_engine import FailoverExecutionEngine
from app.services.routing.candidates import Candidate
from app.services.routing.scoring import ScoreBreakdown, ScoredCandidate


def _cand(provider: str, model: str, cred_id: uuid.UUID) -> ScoredCandidate:
    c = Candidate(
        provider=provider,
        provider_model_id=model,
        gateway_model_id=f"{provider}:{model}",
        credential_id=cred_id,
        credential_display_name=f"{provider}-key",
        canonical_model_id=uuid.uuid4(),
        canonical_name=model,
        context_window=128000,
        max_output_tokens=4096,
        input_price_per_million=Decimal("0"),
        output_price_per_million=Decimal("0"),
        supports_streaming=True,
        supports_tools=True,
        supports_structured_output=True,
        supports_vision=False,
        supports_reasoning=False,
    )
    sb = ScoreBreakdown(
        final_score=0.9,
        quality_score=0.9,
        speed_score=0.9,
        availability_score=0.9,
        cost_score=1.0,
        effective_weights={"quality": 0.25, "speed": 0.25, "availability": 0.25, "cost": 0.25},
        data_confidence="high",
    )
    return ScoredCandidate(candidate=c, score_breakdown=sb)


@pytest.mark.asyncio
async def test_shared_redis_cooldown_visible_across_workers_and_respects_retry_after():
    """Verify worker B sees cooldown applied by worker A via Redis and respects Retry-After."""
    cred_or = uuid.uuid4()
    cred_groq = uuid.uuid4()

    worker_a = CooldownManager()
    worker_b = CooldownManager()

    health = CredentialHealth(
        credential_id=cred_or,
        health_status=HealthStatus.HEALTHY,
        failure_count=1,
        consecutive_failures=1,
    )
    err = ClassifiedError(
        category=ErrorCategory.RATE_LIMITED,
        provider="openrouter",
        message="429",
        status_code=429,
        retry_after=15.0,
        retryable=True,
    )
    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    expiry, _ = await worker_a.apply_cooldown(mock_db, health, err, model_id="gemma-4")
    assert (expiry - datetime.now(UTC)).total_seconds() >= 14.0

    batch = await worker_b.get_active_cooldowns_batch(
        [(cred_or, "gemma-4"), (cred_groq, "gpt-oss-20b")]
    )
    assert batch[(cred_or, "gemma-4")] is True
    assert batch[(cred_groq, "gpt-oss-20b")] is False

    await worker_a.clear_shared_cooldown(cred_or, "gemma-4")
    batch_after = await worker_b.get_active_cooldowns_batch([(cred_or, "gemma-4")])
    assert batch_after[(cred_or, "gemma-4")] is False


@pytest.mark.asyncio
async def test_shared_cooldown_redis_outage_fails_open():
    mgr = CooldownManager()
    cred_id = uuid.uuid4()
    with patch(
        "app.services.reliability.cooldown_manager.get_redis",
        side_effect=RuntimeError("redis down"),
    ):
        batch = await mgr.get_active_cooldowns_batch([(cred_id, "gpt-oss-20b")])
    assert batch[(cred_id, "gpt-oss-20b")] is False


@pytest.mark.asyncio
async def test_production_sequence_openrouter_429_gemini_timeout_groq_success_then_skip():
    """Reproduce OpenRouter 429 -> Gemini timeout -> Groq success, then verify subsequent request skips failed candidates."""
    cred_or = uuid.uuid4()
    cred_gem = uuid.uuid4()
    cred_groq = uuid.uuid4()

    ranked = [
        _cand("openrouter", "google/gemma-4-26b-a4b-it:free", cred_or),
        _cand("gemini", "gemini-3.8-flash", cred_gem),
        _cand("groq", "openai/gpt-oss-20b", cred_groq),
    ]

    shared_cd = CooldownManager()
    await shared_cd.clear_shared_cooldown(cred_or, "google/gemma-4-26b-a4b-it:free")
    await shared_cd.clear_shared_cooldown(cred_gem, "gemini-3.8-flash")
    await shared_cd.clear_shared_cooldown(cred_groq, "openai/gpt-oss-20b")

    call_log: list[str] = []

    class FakeAdapter:
        def __init__(self, provider: str):
            self.provider = provider

        async def create_chat_completion(self, api_key, request, provider_model_id):
            call_log.append(f"{self.provider}:{provider_model_id}")
            if self.provider == "openrouter":
                raise RateLimitError("rate limited", provider="openrouter", status_code=429, retry_after=30.0)
            if self.provider == "gemini":
                raise ProviderTimeoutError("timeout", provider="gemini")
            return ChatCompletionResponse(
                id="chatcmpl-groq-ok",
                created=1700000000,
                model=request.model,
                choices=[
                    ChatChoice(
                        index=0,
                        message=ChatResponseMessage(role="assistant", content="OK"),
                        finish_reason="stop",
                    )
                ],
                usage=CompletionUsage(prompt_tokens=5, completion_tokens=1, total_tokens=6),
            )

    provider_mgr = MagicMock()
    provider_mgr.get_provider.side_effect = lambda p: FakeAdapter(p)

    routing_engine = MagicMock()
    routing_engine.get_ranked_candidates = AsyncMock(return_value=ranked)

    cred_pool = AsyncMock()
    cred_pool.get_decrypted_key = AsyncMock(return_value="sk-test-key")
    cred_pool.get_credential_secret = AsyncMock(return_value="sk-test-key")

    usage_svc = MagicMock()
    usage_svc.record_request = AsyncMock()

    health_svc = MagicMock()
    health_svc.get_health_map = AsyncMock(return_value={})
    health_svc.is_candidate_eligible = MagicMock(return_value=True)
    health_svc.record_success = AsyncMock()

    async def fake_record_failure(db, credential_id, error, model_id=None):
        h = CredentialHealth(
            credential_id=credential_id,
            health_status=HealthStatus.HEALTHY,
            failure_count=1,
            consecutive_failures=1,
        )
        await shared_cd.apply_cooldown(db, h, error, model_id=model_id)

    health_svc.record_failure = AsyncMock(side_effect=fake_record_failure)

    circuit = MagicMock()
    circuit.reserve_candidate_probe = AsyncMock(return_value=True)
    circuit.record_candidate_failure = AsyncMock()
    circuit.record_candidate_success = AsyncMock()
    circuit.release_candidate_probe = AsyncMock()

    event_rec = AsyncMock()

    engine = FailoverExecutionEngine(
        routing_engine=routing_engine,
        provider_manager=provider_mgr,
        cooldown_manager=shared_cd,
        health_service=health_svc,
        circuit_breaker=circuit,
        credential_pool=cred_pool,
        event_recorder=event_rec,
        usage_service=usage_svc,
    )

    user = SimpleNamespace(id=uuid.uuid4())
    key = SimpleNamespace(id=uuid.uuid4())
    policy = SimpleNamespace(
        routing_mode="preset",
        routing_preset="balanced",
        maximum_cost_per_request=Decimal("0"),
        preferred_provider=None,
    )
    req = ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")])
    mock_db = AsyncMock()
    mock_db.add = MagicMock()

    res1, _ = await engine.execute_chat_completion(mock_db, user, key, req, "req-1", policy)
    assert res1.id == "chatcmpl-groq-ok"
    assert call_log == [
        "openrouter:google/gemma-4-26b-a4b-it:free",
        "gemini:gemini-3.8-flash",
        "groq:openai/gpt-oss-20b",
    ]

    call_log.clear()
    engine.cooldown_manager = CooldownManager()
    res2, _ = await engine.execute_chat_completion(mock_db, user, key, req, "req-2", policy)
    assert res2.id == "chatcmpl-groq-ok"
    assert call_log == ["groq:openai/gpt-oss-20b"]

    await shared_cd.clear_shared_cooldown(cred_or, "google/gemma-4-26b-a4b-it:free")
    await shared_cd.clear_shared_cooldown(cred_gem, "gemini-3.8-flash")


@pytest.mark.asyncio
async def test_shorter_cooldown_does_not_overwrite_longer_retry_after():
    """Audit finding #6: shorter cooldown must not overwrite longer Retry-After, and stale clear is fenced."""
    mgr = CooldownManager()
    cred_id = uuid.uuid4()
    key = f"relay:cooldown:model:{cred_id}:m1"
    await mgr.clear_shared_cooldown(cred_id, "m1")

    await mgr._set_redis_cooldown(key, 60.0)
    await mgr._set_redis_cooldown(key, 5.0)

    from app.db.session import get_redis

    redis = await get_redis()
    ttl = await redis.ttl(key)
    assert ttl > 30

    past_ts = datetime.now(UTC).timestamp() - 10.0
    await mgr.clear_shared_cooldown(cred_id, "m1", if_started_before=past_ts)
    batch = await mgr.get_active_cooldowns_batch([(cred_id, "m1")])
    assert batch[(cred_id, "m1")] is True

    await mgr.clear_shared_cooldown(cred_id, "m1")


@pytest.mark.asyncio
async def test_admission_exception_never_fails_open():
    """Audit finding #2: circuit admission exception skips candidate and raises 503 if none admissible."""
    cred_id = uuid.uuid4()
    ranked = [_cand("groq", "openai/gpt-oss-20b", cred_id)]

    routing_engine = MagicMock()
    routing_engine.get_ranked_candidates = AsyncMock(return_value=ranked)
    health_svc = MagicMock()
    health_svc.get_health_map = AsyncMock(return_value={})
    health_svc.is_candidate_eligible = MagicMock(return_value=True)
    circuit = MagicMock()
    circuit.reserve_candidate_probe = AsyncMock(side_effect=RuntimeError("db down"))

    engine = FailoverExecutionEngine(
        routing_engine=routing_engine,
        provider_manager=MagicMock(),
        cooldown_manager=CooldownManager(),
        health_service=health_svc,
        circuit_breaker=circuit,
        credential_pool=AsyncMock(),
        event_recorder=AsyncMock(),
        usage_service=AsyncMock(),
    )
    user = SimpleNamespace(id=uuid.uuid4())
    key = SimpleNamespace(id=uuid.uuid4())
    policy = SimpleNamespace(
        routing_mode="preset",
        routing_preset="balanced",
        maximum_cost_per_request=None,
        preferred_provider=None,
    )
    req = ChatCompletionRequest(model="auto", messages=[ChatMessage(role="user", content="hi")])

    with pytest.raises(OpenAIHTTPException) as exc_info:
        await engine.execute_chat_completion(AsyncMock(), user, key, req, "req-err", policy)
    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_stale_health_record_success_fenced_by_request_started_at():
    """Audit finding #7: delayed record_success must not clear newer CredentialHealth failure."""
    from datetime import timedelta

    from app.services.reliability.health_service import HealthService

    cred_id = uuid.uuid4()
    cd_mgr = CooldownManager()
    svc = HealthService(cooldown_manager=cd_mgr)
    t_start = datetime.now(UTC)
    newer_failure = CredentialHealth(
        credential_id=cred_id,
        health_status=HealthStatus.COOLING_DOWN,
        failure_count=2,
        consecutive_failures=2,
        last_failure_at=t_start + timedelta(seconds=2),
        cooldown_until=t_start + timedelta(seconds=30),
    )
    svc.get_or_create_health = AsyncMock(return_value=newer_failure)

    mock_db = AsyncMock()
    res = await svc.record_success(
        mock_db, cred_id, model_id="m1", request_started_at=t_start
    )
    assert res.health_status == HealthStatus.COOLING_DOWN
    assert res.consecutive_failures == 2
    assert res.cooldown_until is not None


@pytest.mark.asyncio
async def test_credential_only_failure_does_not_poison_shared_model_or_provider_circuit():
    """Audit finding #4: tenant A credential-only 401/403 must not trip shared model/provider circuit."""
    from sqlalchemy import delete, select

    from app.db.session import get_session_factory
    from app.models.reliability import CircuitBreakerState, CircuitState
    from app.services.reliability.probe_leases import (
        record_closed_completion,
        reserve_probes,
    )

    factory = get_session_factory()
    model_scope = ("model", f"groq:shared-{uuid.uuid4()}")
    prov_scope = ("provider", f"prov-{uuid.uuid4()}")
    cred_a_scope = ("credential", str(uuid.uuid4()))

    try:
        async with factory.begin() as db:
            res = await reserve_probes(
                db, [model_scope, prov_scope, cred_a_scope],
                open_seconds=1, lease_seconds=60, limit=1,
            )
        assert res is not None

        async with factory.begin() as db:
            await record_closed_completion(
                db,
                res,
                succeeded=False,
                failure_threshold=1,
                observation_window_seconds=60,
                is_provider_wide=False,
                is_credential_only=True,
            )

        async with factory.begin() as db:
            cred_row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == cred_a_scope[0],
                CircuitBreakerState.scope_id == cred_a_scope[1],
            ))).scalar_one()
            assert cred_row.state == CircuitState.OPEN

            model_row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == model_scope[0],
                CircuitBreakerState.scope_id == model_scope[1],
            ))).scalar_one_or_none()
            assert model_row is None
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_id.in_([model_scope[1], prov_scope[1], cred_a_scope[1]])
            ))

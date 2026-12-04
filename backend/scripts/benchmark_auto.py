"""Opt-in comparison of auto routing with explicit registered model IDs, plus deterministic local mocked benchmarks.

Live mode requires RELAY_BENCHMARK_KEY and --execute (requests may incur charges).
Local mocked mode (--local-mock) uses isolated local DB/Redis and mocked upstream providers.
"""

import argparse
import asyncio
import math
import os
import statistics
import time
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx


def _p95(ordered: list[float]) -> float:
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


async def _run_local_mock_benchmark(samples: int) -> None:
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
    from app.services.reliability.failover_engine import FailoverExecutionEngine
    from app.services.routing.candidates import Candidate
    from app.services.routing.scoring import ScoreBreakdown, ScoredCandidate

    def make_cand(provider: str, model: str, cred_id: uuid.UUID) -> ScoredCandidate:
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

    cred_or, cred_gem, cred_groq = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ranked_auto = [
        make_cand("openrouter", "google/gemma-4-26b-a4b-it:free", cred_or),
        make_cand("gemini", "gemini-3.8-flash", cred_gem),
        make_cand("groq", "openai/gpt-oss-20b", cred_groq),
    ]
    ranked_explicit = [make_cand("groq", "openai/gpt-oss-20b", cred_groq)]

    shared_cd = CooldownManager()
    await shared_cd.clear_shared_cooldown(cred_or, "google/gemma-4-26b-a4b-it:free")
    await shared_cd.clear_shared_cooldown(cred_gem, "gemini-3.8-flash")
    await shared_cd.clear_shared_cooldown(cred_groq, "openai/gpt-oss-20b")

    class MockAdapter:
        def __init__(self, provider: str, simulate_outage: bool):
            self.provider = provider
            self.simulate_outage = simulate_outage

        async def create_chat_completion(self, api_key, request, provider_model_id):
            if self.simulate_outage:
                if self.provider == "openrouter":
                    raise RateLimitError("429", provider="openrouter", status_code=429, retry_after=30.0)
                if self.provider == "gemini":
                    raise ProviderTimeoutError("timeout", provider="gemini")
            return ChatCompletionResponse(
                id="chatcmpl-bench",
                created=1700000000,
                model=request.model,
                choices=[ChatChoice(index=0, message=ChatResponseMessage(role="assistant", content="OK"), finish_reason="stop")],
                usage=CompletionUsage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
            )

    user = SimpleNamespace(id=uuid.uuid4())
    key = SimpleNamespace(id=uuid.uuid4())
    policy = SimpleNamespace(
        routing_mode="preset", routing_preset="balanced",
        maximum_cost_per_request=Decimal("0"), preferred_provider=None,
    )
    mock_db = AsyncMock()
    mock_db.add = MagicMock()

    async def bench_scenario(label: str, model: str, candidates: list[ScoredCandidate], simulate_outage: bool) -> None:
        durations: list[float] = []
        attempts_list: list[int] = []
        first_attempt_ok = 0

        provider_mgr = MagicMock()
        provider_mgr.get_provider.side_effect = lambda p: MockAdapter(p, simulate_outage)
        routing_engine = MagicMock()
        routing_engine.get_ranked_candidates = AsyncMock(return_value=candidates)
        cred_pool = AsyncMock()
        cred_pool.get_decrypted_key = AsyncMock(return_value="sk-bench")
        health_svc = MagicMock()
        health_svc.get_health_map = AsyncMock(return_value={})
        health_svc.is_candidate_eligible = MagicMock(return_value=True)
        health_svc.record_success = AsyncMock()

        async def fake_fail(db, credential_id, error, model_id=None):
            h = CredentialHealth(credential_id=credential_id, health_status=HealthStatus.HEALTHY, failure_count=1, consecutive_failures=1)
            await shared_cd.apply_cooldown(db, h, error, model_id=model_id)

        health_svc.record_failure = AsyncMock(side_effect=fake_fail)
        circuit = MagicMock()
        circuit.reserve_candidate_probe = AsyncMock(return_value=True)
        circuit.record_candidate_failure = AsyncMock()
        circuit.record_candidate_success = AsyncMock()
        circuit.release_candidate_probe = AsyncMock()

        engine = FailoverExecutionEngine(
            routing_engine=routing_engine,
            provider_manager=provider_mgr,
            cooldown_manager=shared_cd,
            health_service=health_svc,
            circuit_breaker=circuit,
            credential_pool=cred_pool,
            event_recorder=AsyncMock(),
            usage_service=AsyncMock(),
        )
        req = ChatCompletionRequest(model=model, messages=[ChatMessage(role="user", content="bench")])
        for _ in range(samples):
            t0 = time.perf_counter()
            _, trace = await engine.execute_chat_completion(mock_db, user, key, req, f"req-{uuid.uuid4().hex[:8]}", policy)
            durations.append((time.perf_counter() - t0) * 1000)
            att = sum(1 for a in trace.attempts if a.status != "skipped")
            attempts_list.append(att)
            if att == 1:
                first_attempt_ok += 1

        ordered = sorted(durations)
        print(
            f"local_mock {label:28s} n={samples:2d}  "
            f"p50={statistics.median(ordered):6.2f}ms  p95={_p95(ordered):6.2f}ms  "
            f"avg_attempts={statistics.mean(attempts_list):.2f}  "
            f"first_attempt_ok={first_attempt_ok}/{samples}"
        )

    await bench_scenario("explicit_groq_warm", "groq:openai/gpt-oss-20b", ranked_explicit, False)
    await bench_scenario("auto_with_shared_cooldown", "auto", ranked_auto, True)
    await shared_cd.clear_shared_cooldown(cred_or, "google/gemma-4-26b-a4b-it:free")
    await shared_cd.clear_shared_cooldown(cred_gem, "gemini-3.8-flash")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-mock", action="store_true", help="Run deterministic local mocked benchmark")
    parser.add_argument("--gemini", help="Registered Gemini gateway model ID (live mode)")
    parser.add_argument("--groq", help="Registered Groq gateway model ID (live mode)")
    parser.add_argument("--url", default="https://api.relayapi.site/v1")
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--execute", action="store_true", help="Explicitly allow billable requests")
    args = parser.parse_args()

    if args.local_mock:
        asyncio.run(_run_local_mock_benchmark(args.samples))
        return

    if not args.execute:
        parser.error("Requests may incur provider charges; pass --execute to run (or --local-mock).")
    if not args.gemini or not args.groq:
        parser.error("Live mode requires --gemini and --groq.")
    key = os.environ.get("RELAY_BENCHMARK_KEY")
    if not key or args.samples < 1:
        parser.error("Set RELAY_BENCHMARK_KEY and use a positive sample count.")

    selected: set[str] = set()
    groups = [("auto", "auto"), ("gemini", args.gemini), ("groq", args.groq)]
    with httpx.Client(timeout=120) as client:
        index = 0
        while index < len(groups):
            label, model = groups[index]
            durations: list[float] = []
            failures = 0
            for sample in range(args.samples):
                payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": "Explain how a rainbow forms in one sentence."}],
                    "max_tokens": args.max_tokens,
                }
                start = time.perf_counter()
                try:
                    response = client.post(
                        f"{args.url.rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {key}"}, json=payload,
                    )
                    elapsed = (time.perf_counter() - start) * 1000
                    actual = response.json().get("model") if response.is_success else None
                    if label == "auto" and actual:
                        selected.add(actual)
                    failures += not response.is_success
                    durations.append(elapsed)
                    print(f"{label} sample={sample + 1} status={response.status_code} "
                          f"ms={elapsed:.1f} selected={actual or 'unavailable'} "
                          f"server_timing={response.headers.get('server-timing', 'unavailable')}")
                except (httpx.HTTPError, ValueError):
                    failures += 1
                    print(f"{label} sample={sample + 1} request_failed")
            if durations:
                ordered = sorted(durations)
                p95 = _p95(ordered)
                print(f"{label} n={args.samples} p50_ms={statistics.median(ordered):.1f} "
                      f"p95_ms={p95:.1f} errors={failures}")
            if label == "auto":
                groups.extend(("auto-selected", item) for item in sorted(selected))
            index += 1


if __name__ == "__main__":
    main()

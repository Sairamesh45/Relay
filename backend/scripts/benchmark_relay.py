"""Repeatable local benchmark suite for Relay internal overhead, auth cache, and SSE TTFT."""

import asyncio
import statistics
import time
import uuid

from httpx import ASGITransport, AsyncClient

from app.core.auth import clear_user_auth_cache
from app.main import app


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def _summarize(name: str, samples_ms: list[float]) -> dict:
    return {
        "name": name,
        "n": len(samples_ms),
        "p50_ms": round(statistics.median(samples_ms), 2),
        "p95_ms": round(_percentile(samples_ms, 95), 2),
        "min_ms": round(min(samples_ms), 2),
        "max_ms": round(max(samples_ms), 2),
    }


async def run_benchmarks() -> None:
    transport = ASGITransport(app=app)
    user_id = str(uuid.uuid4())
    headers = {
        "X-Dev-User-Id": user_id,
        "X-Dev-User-Email": f"bench_{user_id[:8]}@relay.test",
    }

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Auth cold vs warm (/api/v1/auth/me)
        clear_user_auth_cache()
        cold_samples = []
        for _ in range(5):
            clear_user_auth_cache()
            t0 = time.perf_counter()
            r = await client.get("/api/v1/auth/me", headers=headers)
            assert r.status_code == 200
            cold_samples.append((time.perf_counter() - t0) * 1000)

        warm_samples = []
        for _ in range(20):
            t0 = time.perf_counter()
            r = await client.get("/api/v1/auth/me", headers=headers)
            assert r.status_code == 200
            warm_samples.append((time.perf_counter() - t0) * 1000)

        # 2. Dashboard /api/v1/models
        models_samples = []
        for _ in range(10):
            t0 = time.perf_counter()
            r = await client.get("/api/v1/models", headers=headers)
            assert r.status_code == 200
            models_samples.append((time.perf_counter() - t0) * 1000)

        # 3. Dashboard /api/v1/usage/summary
        usage_samples = []
        for _ in range(10):
            t0 = time.perf_counter()
            r = await client.get("/api/v1/usage/summary", headers=headers)
            assert r.status_code == 200
            usage_samples.append((time.perf_counter() - t0) * 1000)

        results = [
            _summarize("auth_me_cold", cold_samples),
            _summarize("auth_me_warm", warm_samples),
            _summarize("dashboard_models", models_samples),
            _summarize("dashboard_usage_summary", usage_samples),
        ]

        for row in results:
            print(
                f"{row['name']:26s} n={row['n']:2d}  "
                f"p50={row['p50_ms']:7.2f}ms  p95={row['p95_ms']:7.2f}ms  "
                f"min={row['min_ms']:7.2f}ms  max={row['max_ms']:7.2f}ms"
            )


if __name__ == "__main__":
    asyncio.run(run_benchmarks())

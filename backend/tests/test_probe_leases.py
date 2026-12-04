"""Independent-session integration coverage for PostgreSQL probe fencing."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from app.db.session import get_session_factory
from app.models.reliability import CircuitBreakerState, CircuitProbeLease, CircuitState
from app.services.reliability.circuit_breaker import CircuitBreakerEngine
from app.services.reliability.probe_leases import (
    ProbeReservation,
    complete_probe,
    record_closed_completion,
    renew_probes,
    reserve_probes,
)


@pytest.mark.asyncio
async def test_concurrent_leases_expire_and_fence_old_completions() -> None:
    factory = get_session_factory()
    scope = ("model", f"test:{uuid.uuid4()}")
    async with factory.begin() as db:
        db.add(CircuitBreakerState(scope_type=scope[0], scope_id=scope[1],
                                   state=CircuitState.OPEN, failure_count=5,
                                   success_count=0, probe_requests_in_flight=0,
                                   last_state_change=datetime.now(UTC) - timedelta(minutes=1)))
    try:
        async def reserve():
            async with factory.begin() as db:
                return await reserve_probes(db, [scope], open_seconds=1,
                                            lease_seconds=60, limit=1)

        attempts = await asyncio.gather(*(reserve() for _ in range(8)))
        admitted = [item for item in attempts if item is not None]
        assert len(admitted) == 1
        old = admitted[0]
        async with factory.begin() as db:
            await db.execute(update(CircuitProbeLease).where(
                CircuitProbeLease.id == old.leases[scope]
            ).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        new = await reserve()
        assert new is not None
        async with factory.begin() as db:
            assert await complete_probe(db, old, succeeded=False, success_threshold=1,
                                        failure_threshold=5) == 0
        async with factory.begin() as db:
            assert await complete_probe(db, new, succeeded=True, success_threshold=1,
                                        failure_threshold=5) == 1
        async with factory.begin() as db:
            assert await complete_probe(db, new, succeeded=False, success_threshold=1,
                                        failure_threshold=5) == 0
            row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))).scalar_one()
            assert row.state == CircuitState.CLOSED
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))


@pytest.mark.asyncio
async def test_failed_probe_reopens_and_fences_other_probe_success() -> None:
    factory = get_session_factory()
    scope = ("model", f"test:{uuid.uuid4()}")
    async with factory.begin() as db:
        db.add(CircuitBreakerState(scope_type=scope[0], scope_id=scope[1],
                                   state=CircuitState.OPEN, failure_count=5,
                                   success_count=0, probe_requests_in_flight=0,
                                   last_state_change=datetime.now(UTC) - timedelta(minutes=1)))
    try:
        async def reserve():
            async with factory.begin() as db:
                return await reserve_probes(db, [scope], open_seconds=1,
                                            lease_seconds=60, limit=2)

        first, second = await reserve(), await reserve()
        assert first is not None and second is not None
        async with factory.begin() as db:
            assert await complete_probe(db, first, succeeded=False, success_threshold=1,
                                        failure_threshold=5) == 1
        async with factory.begin() as db:
            assert await complete_probe(db, second, succeeded=True, success_threshold=1,
                                        failure_threshold=5) == 0
            row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))).scalar_one()
            assert row.state == CircuitState.OPEN
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))


@pytest.mark.asyncio
async def test_closed_completion_generation_fencing_and_absent_rows() -> None:
    factory = get_session_factory()
    scope = ("model", f"test:{uuid.uuid4()}")
    try:
        async with factory.begin() as db:
            r1 = await reserve_probes(db, [scope], open_seconds=1, lease_seconds=60, limit=1)
        async with factory.begin() as db:
            r2 = await reserve_probes(db, [scope], open_seconds=1, lease_seconds=60, limit=1)
        assert r1 is not None and r2 is not None
        assert r1.generations[scope] is None

        async with factory.begin() as db:
            await record_closed_completion(
                db, r1, succeeded=False, failure_threshold=5, observation_window_seconds=60
            )
        async with factory.begin() as db:
            await record_closed_completion(
                db, r2, succeeded=False, failure_threshold=5, observation_window_seconds=60
            )
        async with factory.begin() as db:
            row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))).scalar_one()
            assert row.failure_count == 2
            old_gen = row.generation
            row.generation = uuid.uuid4()
            row.failure_count = 0

        stale_res = ProbeReservation(generations={scope: old_gen}, leases={})
        async with factory.begin() as db:
            await record_closed_completion(
                db, stale_res, succeeded=False, failure_threshold=5, observation_window_seconds=60
            )
        async with factory.begin() as db:
            row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))).scalar_one()
            assert row.failure_count == 0
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))


@pytest.mark.asyncio
async def test_circuit_breaker_engine_lease_release_on_cancellation() -> None:
    factory = get_session_factory()
    model_id = f"test-cancel-{uuid.uuid4()}"
    scope = ("model", f"groq:{model_id}")
    engine = CircuitBreakerEngine(open_duration_seconds=1, probe_concurrency_limit=1)
    async with factory.begin() as db:
        db.add(CircuitBreakerState(scope_type=scope[0], scope_id=scope[1],
                                   state=CircuitState.OPEN, failure_count=5,
                                   success_count=0, probe_requests_in_flight=0,
                                   last_state_change=datetime.now(UTC) - timedelta(minutes=1)))
    try:
        async with factory.begin() as db:
            lease1 = await engine.reserve_candidate_lease(db, "groq", model_id=model_id, lease_seconds=60)
        assert lease1 is not None and scope in lease1.leases

        async with factory.begin() as db:
            lease2 = await engine.reserve_candidate_lease(db, "groq", model_id=model_id, lease_seconds=60)
        assert lease2 is None

        async with factory.begin() as db:
            await engine.release_candidate_lease(db, lease1)
        async with factory.begin() as db:
            lease3 = await engine.reserve_candidate_lease(db, "groq", model_id=model_id, lease_seconds=60)
        assert lease3 is not None
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))


@pytest.mark.asyncio
async def test_delayed_healthy_success_cannot_clear_newer_below_threshold_failure() -> None:
    """Audit finding #1: delayed success from gen0 must not clear newer failure 0->1."""
    factory = get_session_factory()
    scope = ("model", f"test:{uuid.uuid4()}")
    async with factory.begin() as db:
        db.add(CircuitBreakerState(scope_type=scope[0], scope_id=scope[1],
                                   state=CircuitState.CLOSED, failure_count=0,
                                   success_count=0, probe_requests_in_flight=0,
                                   last_state_change=datetime.now(UTC) - timedelta(minutes=1)))
    try:
        async with factory.begin() as db:
            r_healthy = await reserve_probes(db, [scope], open_seconds=1, lease_seconds=60, limit=1)
        async with factory.begin() as db:
            r_fail = await reserve_probes(db, [scope], open_seconds=1, lease_seconds=60, limit=1)
        assert r_healthy is not None and r_fail is not None

        async with factory.begin() as db:
            await record_closed_completion(
                db, r_fail, succeeded=False, failure_threshold=5, observation_window_seconds=60
            )
        async with factory.begin() as db:
            await record_closed_completion(
                db, r_fail, succeeded=False, failure_threshold=5, observation_window_seconds=60
            )
        async with factory.begin() as db:
            await record_closed_completion(
                db, r_healthy, succeeded=True, failure_threshold=5, observation_window_seconds=60
            )
        async with factory.begin() as db:
            row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))).scalar_one()
            assert row.failure_count == 1
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))


@pytest.mark.asyncio
async def test_absent_row_delayed_failure_cannot_reopen_after_trip_and_recovery() -> None:
    """Audit finding #1: delayed failure with expected_gen=None is fenced if row transitioned later."""
    factory = get_session_factory()
    scope = ("model", f"test:{uuid.uuid4()}")
    try:
        async with factory.begin() as db:
            r_stale = await reserve_probes(db, [scope], open_seconds=1, lease_seconds=60, limit=1)
        assert r_stale is not None and r_stale.generations[scope] is None

        async with factory.begin() as db:
            db.add(CircuitBreakerState(
                scope_type=scope[0], scope_id=scope[1],
                state=CircuitState.CLOSED, failure_count=0, success_count=1,
                probe_requests_in_flight=0,
                last_state_change=datetime.now(UTC) + timedelta(seconds=1),
            ))

        async with factory.begin() as db:
            await record_closed_completion(
                db, r_stale, succeeded=False, failure_threshold=5, observation_window_seconds=60
            )
        async with factory.begin() as db:
            row = (await db.execute(select(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))).scalar_one()
            assert row.failure_count == 0
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))


@pytest.mark.asyncio
async def test_renew_probes_extends_active_lease() -> None:
    """Audit finding #3: active streaming recovery probe can renew its lease."""
    factory = get_session_factory()
    scope = ("model", f"test:{uuid.uuid4()}")
    async with factory.begin() as db:
        db.add(CircuitBreakerState(scope_type=scope[0], scope_id=scope[1],
                                   state=CircuitState.OPEN, failure_count=5,
                                   success_count=0, probe_requests_in_flight=0,
                                   last_state_change=datetime.now(UTC) - timedelta(minutes=1)))
    try:
        async with factory.begin() as db:
            res = await reserve_probes(db, [scope], open_seconds=1, lease_seconds=5, limit=1)
        assert res is not None
        async with factory.begin() as db:
            renewed = await renew_probes(db, res, lease_seconds=120)
            assert renewed == 1
            lease = (await db.execute(select(CircuitProbeLease).where(
                CircuitProbeLease.id == res.leases[scope]
            ))).scalar_one()
            assert (lease.expires_at - datetime.now(UTC)).total_seconds() > 60
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))


@pytest.mark.asyncio
async def test_renew_probes_returns_zero_when_lease_expired() -> None:
    """Task 1: expired lease cannot be renewed (returns 0 so caller aborts stalled stream)."""
    factory = get_session_factory()
    scope = ("model", f"test:{uuid.uuid4()}")
    async with factory.begin() as db:
        db.add(CircuitBreakerState(scope_type=scope[0], scope_id=scope[1],
                                   state=CircuitState.OPEN, failure_count=5,
                                   success_count=0, probe_requests_in_flight=0,
                                   last_state_change=datetime.now(UTC) - timedelta(minutes=1)))
    try:
        async with factory.begin() as db:
            res = await reserve_probes(db, [scope], open_seconds=1, lease_seconds=5, limit=1)
        assert res is not None
        async with factory.begin() as db:
            await db.execute(update(CircuitProbeLease).where(
                CircuitProbeLease.id == res.leases[scope]
            ).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        async with factory.begin() as db:
            assert await renew_probes(db, res, lease_seconds=60) == 0
    finally:
        async with factory.begin() as db:
            await db.execute(delete(CircuitBreakerState).where(
                CircuitBreakerState.scope_type == scope[0],
                CircuitBreakerState.scope_id == scope[1],
            ))

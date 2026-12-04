"""PostgreSQL-backed recovery admission and generation-fenced completion.

Callers must use a short-lived transaction for each operation and commit it
before inference.  Neither an ORM session nor a row lock is a lease.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.reliability import CircuitBreakerState, CircuitProbeLease, CircuitState


@dataclass(frozen=True)
class ProbeReservation:
    """Snapshot of each existing circuit generation and its optional lease."""

    generations: dict[tuple[str, str], uuid.UUID | None]
    leases: dict[tuple[str, str], uuid.UUID]
    reserved_at: datetime | None = None
    completed_keys: set[tuple[str, str]] = field(default_factory=set)


async def reserve_probes(
    db: AsyncSession,
    scopes: list[tuple[str, str]],
    *,
    open_seconds: float,
    lease_seconds: float,
    limit: int,
) -> ProbeReservation | None:
    """Atomically reserve capacity on all existing relevant circuit rows."""
    keys = sorted(set(scopes))
    if not keys:
        return ProbeReservation({}, {})
    if lease_seconds <= 0 or limit <= 0:
        raise ValueError("Probe lease duration and limit must be positive")
    rows = (await db.execute(
        select(CircuitBreakerState)
        .where(tuple_(CircuitBreakerState.scope_type, CircuitBreakerState.scope_id).in_(keys))
        .order_by(CircuitBreakerState.scope_type, CircuitBreakerState.scope_id)
        .with_for_update()
    )).scalars().all()
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    states = {(row.scope_type, row.scope_id): row for row in rows}
    generations = {key: states[key].generation if key in states else None for key in keys}
    pending: list[tuple[tuple[str, str], CircuitBreakerState]] = []
    for key, state in states.items():
        if state.state == CircuitState.CLOSED:
            continue
        if state.state == CircuitState.OPEN:
            if (now - state.last_state_change).total_seconds() < open_seconds:
                return None
        else:
            active = (await db.execute(
                select(func.count()).select_from(CircuitProbeLease).where(
                    CircuitProbeLease.circuit_id == state.id,
                    CircuitProbeLease.generation == state.generation,
                    CircuitProbeLease.expires_at > now,
                )
            )).scalar_one()
            if active >= limit:
                return None
        pending.append((key, state))
    leases = {}
    for key, state in pending:
        if state.state == CircuitState.OPEN:
            state.state = CircuitState.HALF_OPEN
            state.generation = uuid.uuid4()
            state.last_state_change = now
            state.success_count = 0
            state.probe_requests_in_flight = 0
            generations[key] = state.generation
        # Expired leases are removed only while holding their parent row lock.
        await db.execute(delete(CircuitProbeLease).where(
            CircuitProbeLease.circuit_id == state.id,
            CircuitProbeLease.expires_at <= now,
        ))
        lease_id = uuid.uuid4()
        db.add(CircuitProbeLease(id=lease_id, circuit_id=state.id,
                                 generation=state.generation,
                                 expires_at=now + timedelta(seconds=lease_seconds)))
        leases[key] = lease_id
    await db.flush()
    return ProbeReservation(generations, leases, reserved_at=now)


async def renew_probes(
    db: AsyncSession,
    reservation: ProbeReservation,
    *,
    lease_seconds: float,
) -> int:
    """Extend active unexpired leases owned by this reservation."""
    lease_ids = list(reservation.leases.values())
    if not lease_ids or lease_seconds <= 0:
        return 0
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    res = await db.execute(
        update(CircuitProbeLease)
        .where(
            CircuitProbeLease.id.in_(lease_ids),
            CircuitProbeLease.expires_at > now,
        )
        .values(expires_at=now + timedelta(seconds=lease_seconds))
    )
    await db.flush()
    return int(res.rowcount or 0)


async def complete_probe(
    db: AsyncSession,
    reservation: ProbeReservation,
    *,
    succeeded: bool,
    success_threshold: int,
    failure_threshold: int,
) -> int:
    """Complete only unexpired owned probes in their original generation."""
    keys = sorted(reservation.leases)
    if not keys:
        return 0
    rows = (await db.execute(
        select(CircuitBreakerState)
        .where(tuple_(CircuitBreakerState.scope_type, CircuitBreakerState.scope_id).in_(keys))
        .order_by(CircuitBreakerState.scope_type, CircuitBreakerState.scope_id)
        .with_for_update()
    )).scalars().all()
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    completed = 0
    for state in rows:
        key = (state.scope_type, state.scope_id)
        if state.state != CircuitState.HALF_OPEN or state.generation != reservation.generations[key]:
            continue
        lease = (await db.execute(select(CircuitProbeLease).where(
            CircuitProbeLease.id == reservation.leases[key],
            CircuitProbeLease.circuit_id == state.id,
            CircuitProbeLease.generation == state.generation,
            CircuitProbeLease.expires_at > now,
        ))).scalar_one_or_none()
        if lease is None:
            continue
        await db.delete(lease)
        reservation.completed_keys.add(key)
        completed += 1
        if succeeded:
            state.success_count += 1
            if state.success_count >= success_threshold:
                state.state = CircuitState.CLOSED
                state.failure_count = 0
                state.success_count = 0
                state.generation = uuid.uuid4()
                state.last_state_change = now
        else:
            state.state = CircuitState.OPEN
            state.failure_count = failure_threshold
            state.success_count = 0
            state.generation = uuid.uuid4()
            state.last_state_change = now
    await db.flush()
    return completed


async def release_probes(
    db: AsyncSession,
    reservation: ProbeReservation,
) -> int:
    """Release any unexpired leases held by this reservation without changing circuit state."""
    lease_ids = list(reservation.leases.values())
    if not lease_ids:
        return 0
    res = await db.execute(
        delete(CircuitProbeLease).where(CircuitProbeLease.id.in_(lease_ids))
    )
    await db.flush()
    return int(res.rowcount or 0)


async def record_closed_completion(
    db: AsyncSession,
    reservation: ProbeReservation,
    *,
    succeeded: bool,
    failure_threshold: int,
    observation_window_seconds: float,
    is_provider_wide: bool = False,
    is_credential_only: bool = False,
) -> None:
    """Apply generation-fenced success/failure updates for non-lease (CLOSED) scopes.

    Healthy CLOSED requests with no prior failure history perform zero DB writes.
    """
    non_lease_keys = [
        k
        for k in sorted(reservation.generations)
        if k not in reservation.leases and k not in reservation.completed_keys
    ]
    if not non_lease_keys:
        return

    if succeeded:
        existing_keys = [
            k for k in non_lease_keys if reservation.generations[k] is not None
        ]
        if not existing_keys:
            return
        rows = (await db.execute(
            select(CircuitBreakerState)
            .where(
                tuple_(
                    CircuitBreakerState.scope_type, CircuitBreakerState.scope_id
                ).in_(existing_keys)
            )
            .order_by(CircuitBreakerState.scope_type, CircuitBreakerState.scope_id)
            .with_for_update()
        )).scalars().all()
        for state in rows:
            key = (state.scope_type, state.scope_id)
            if (
                state.state == CircuitState.CLOSED
                and state.generation == reservation.generations[key]
                and state.failure_count > 0
            ):
                state.failure_count = 0
                state.success_count += 1
                state.generation = uuid.uuid4()
            reservation.completed_keys.add(key)
        await db.flush()
        return

    # Failure path for non-lease scopes
    failure_keys = [
        k
        for k in non_lease_keys
        if (k[0] == "credential")
        or (not is_credential_only and k[0] == "model")
        or (not is_credential_only and k[0] == "provider" and is_provider_wide)
    ]
    if not failure_keys:
        return

    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()

    # Ensure initially-absent rows exist atomically without failing on concurrent inserts
    missing_keys = [k for k in failure_keys if reservation.generations[k] is None]
    if missing_keys:
        stmt = (
            pg_insert(CircuitBreakerState)
            .values(
                [
                    {
                        "scope_type": k[0],
                        "scope_id": k[1],
                        "state": CircuitState.CLOSED,
                        "failure_count": 0,
                        "success_count": 0,
                        "probe_requests_in_flight": 0,
                        "last_state_change": reservation.reserved_at or now,
                    }
                    for k in missing_keys
                ]
            )
            .on_conflict_do_nothing(index_elements=["scope_type", "scope_id"])
        )
        await db.execute(stmt)

    rows = (await db.execute(
        select(CircuitBreakerState)
        .where(
            tuple_(
                CircuitBreakerState.scope_type, CircuitBreakerState.scope_id
            ).in_(failure_keys)
        )
        .order_by(CircuitBreakerState.scope_type, CircuitBreakerState.scope_id)
        .with_for_update()
    )).scalars().all()

    for state in rows:
        key = (state.scope_type, state.scope_id)
        expected_gen = reservation.generations[key]
        reservation.completed_keys.add(key)
        if state.state != CircuitState.CLOSED:
            continue
        if expected_gen is not None:
            if state.generation != expected_gen:
                continue
        elif (
            reservation.reserved_at is not None
            and state.last_state_change > reservation.reserved_at
        ):
            # Row already transitioned (tripped/recovered) after this request was reserved.
            continue

        elapsed = (now - state.last_state_change).total_seconds()
        if elapsed > observation_window_seconds and state.failure_count > 0:
            state.failure_count = 1
            state.last_state_change = now
            state.generation = uuid.uuid4()
        else:
            if state.failure_count == 0:
                # Rotate generation on 0 -> 1 so in-flight healthy requests cannot clear this failure.
                state.generation = uuid.uuid4()
            state.failure_count += 1
        if state.failure_count >= failure_threshold:
            state.state = CircuitState.OPEN
            state.last_state_change = now
            state.success_count = 0
            state.generation = uuid.uuid4()

    await db.flush()

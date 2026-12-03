# Relay performance optimization progress

## Completed

- Reconciled local, GitHub, and production commits at `7df19b3`.
- Created `perf/production-optimization-2026-12-03`.
- Captured and applied the exact production CORS patch.
- Audited frontend, backend/gateway, database access patterns, Azure VM, systemd, Nginx, Vercel, and migrations.
- Collected low-volume production frontend/API baselines and a production bundle baseline.
- Confirmed long-lived pooled upstream HTTP clients already exist.
- Confirmed frontend baseline tests (68/68) and Ruff pass.

## Current

- Correct performance instrumentation.
- Fix reasoning-field normalization and the empty-content compatibility gap.
- Implement high-impact frontend navigation/cache changes.
- Reduce gateway authentication write overhead.

## Pending

- Complete full backend baseline suite and record pre-existing failures.
- Add benchmark harnesses and before/after runs.
- Verify OpenAI SDK non-streaming/streaming behavior and CORS.
- Independent security review of the complete diff.
- Push, integrate, deploy, and production-verify.

## Files modified so far

- `backend/app/main.py`
- `backend/app/middleware/route_cors.py`
- `docs/performance/*`

## Blockers

- None currently. Database/Redis region diagnostics are still being collected.

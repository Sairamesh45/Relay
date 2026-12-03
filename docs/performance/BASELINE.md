# Relay performance baseline

Date: 2026-12-03 (Asia/Calcutta)

## Protected state

- Local, GitHub `origin/main`, and the production checkout all started at commit `7df19b376b0ec09bfd4efde88554a578f69f5fe5`.
- Work is isolated on `perf/production-optimization-2026-12-03`.
- Production had an uncommitted route-specific CORS patch. It was captured at `C:\Projects\relay-production-cors-2026-12-03.patch` (SHA-256 `4C37103D1A7C08455CB20EDC913D251C7308AAE48FD1774258770809BE55F40C`) and applied to the branch before other changes.
- Rollback base is `7df19b3`; the production `.env` is never copied into the repository.

## Architecture

- Frontend: React 18, React Router, Vite, Vercel.
- Backend: FastAPI/Uvicorn behind Nginx on an Azure `Standard_B2ats_v2` VM in Central India.
- Runtime: one Uvicorn worker, 2 vCPU, 841 MiB RAM, no swap; about 129 MiB RSS at inspection.
- Data: PostgreSQL through SQLAlchemy async sessions and Redis for rate limiting.
- Provider clients: one long-lived `httpx.AsyncClient` with HTTP/2 and keep-alive pooling.

## Initial production measurements

Measurements were deliberately low-volume. Dashboard endpoint samples are three sequential authenticated requests from the existing Relay browser session after a session refresh.

| Endpoint | Median browser latency | Median backend `total` | Response bytes |
| --- | ---: | ---: | ---: |
| `/api/v1/auth/me` | 652 ms | 613 ms | 317 |
| `/api/v1/usage/summary` | 1,370 ms | 1,328 ms | 1,026 |
| `/api/v1/providers/credentials` | 868 ms | 838 ms | 1,984 |
| `/api/v1/models?limit=500` | 3,169 ms | 2,422 ms | 1,599,994 |
| `/api/v1/keys` | 1,110 ms | 1,080 ms | 2,055 |
| `/api/v1/usage/requests?limit=100` | 1,116 ms | 1,084 ms | 10,759 |
| `/api/v1/reliability/summary` | 1,823 ms | 1,794 ms | 264 |
| `/api/v1/health/providers` | 1,081 ms | 1,052 ms | 696 |
| `/api/v1/quotas` | 1,118 ms | 1,088 ms | 44 |
| `/api/v1/reliability/events?limit=50` | 1,269 ms | 1,208 ms | 17,450 |

Public unauthenticated health-path TCP/TLS requests showed roughly 112-131 ms warm client total while FastAPI reported under 1 ms, demonstrating about 110-130 ms of client/network/TLS overhead for new curl connections.

Frontend HTML warm total was 136-210 ms. The production bundle baseline was 201.82 kB JS (66.64 kB gzip) plus 35.17 kB CSS (7.59 kB gzip); route chunks were 5.4 kB gzip or less. Bundle size is not the primary navigation bottleneck.

## Confirmed bottlenecks and issues

1. Every authenticated dashboard request performs a database-backed user lookup. Production `/auth/me` alone spends about 600-715 ms inside the backend.
2. Dashboard endpoints then perform additional sequential database round trips; the observed stepwise 0.6/0.9/1.2/1.8 second timings strongly match multiple high-latency database operations.
3. `/models?limit=500` returns about 1.6 MB and takes about 2.4 seconds inside FastAPI plus roughly 0.7 seconds for delivery/parsing.
4. Request Explorer forces a network refresh on every mount even when the shared frontend cache contains fresh data.
5. The router-wide Suspense boundary can blank the entire dashboard on a first route-chunk load, and sidebar links do not prefetch chunks.
6. Reliability fans out to seven endpoint classes; client deduplication prevents two exact duplicates but the cold waterfall remains expensive.
7. Current `Server-Timing` is incomplete. `db` is nested inside `auth`, but `proc` subtracts both and therefore double-subtracts. Most dashboard DB work is not instrumented.
8. API-key authentication commits `last_used_at` on every gateway request, adding a write round trip and row contention.
9. `auto` rewards reasoning-capable models. OpenRouter and Groq normalization discard upstream reasoning fields, so a low output limit can report completion tokens with empty visible content.
10. Nginx has no explicit streaming location/buffering policy. This must be verified against application `X-Accel-Buffering` behavior before changing it.

## Initial health and tests

- Frontend: 7 files / 68 tests passed.
- Backend Ruff: passed before changes.
- Full backend test suite is recorded separately when complete.
- A targeted pre-existing backend subset had 40 passes and 2 unrelated failures: OpenRouter paid-model expectation drift and Gemini invalid-key classification.
- Nginx syntax is valid; `relay.service` was active; database migration head is `c8e12f345678`.

## Known limitations of this baseline

- The reported 12.92-second gateway example predates the instrumentation changes, so its exact Relay/upstream split cannot be reconstructed from existing headers.
- The browser session required a token refresh before authenticated endpoint sampling; the initial 401 samples are excluded from the table.
- p99 is not reported for three-sample endpoint measurements.

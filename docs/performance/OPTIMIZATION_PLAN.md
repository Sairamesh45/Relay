# Relay performance optimization plan

| Priority | Task | Evidence | Expected impact | Risk/status |
| --- | --- | --- | --- | --- |
| P0 | Preserve and test production route-specific CORS | Production drift was not in Git | Prevent a security/functionality regression | Applied; tests pending |
| P0 | Correct and extend gateway timing | Existing phases cannot split the 12.92 s request | Enables evidence-based gateway work | In progress |
| P0 | Preserve reasoning output fields | Reasoning-capable auto candidates plus discarded fields explain empty content | Fixes missing-output compatibility issue | In progress |
| P0 | Remove per-request `last_used_at` commit | Auth currently performs a lookup and a write | Saves one DB round trip on most gateway calls | Planned |
| P1 | Improve warm dashboard auth safely | `/auth/me` backend median is 613 ms | Removes one DB round trip during tab bursts | Planned; bounded revocation required |
| P1 | Prefetch route chunks and preserve dashboard layout | Router-wide blank Suspense fallback | Faster perceived first navigation | In progress |
| P1 | Use cached Request Explorer data before revalidation | Initial mount forces network | Near-instant warm revisit | In progress |
| P1 | Reduce models payload and delivery cost | 1.6 MB / 3.17 s median | Largest cold-tab improvement | Measure schema use, then implement |
| P1 | Reduce dashboard query round trips | Endpoint latency rises in DB-round-trip-sized steps | 0.3-1.2 s per endpoint | Inspect queries and combine safely |
| P1 | Verify/fix SSE buffering and measure TTFT | Nginx lacks targeted SSE configuration | Prompt token forwarding | Planned |
| P2 | Add repeatable browser/API/gateway benchmark scripts | No harness exists | Reproducible before/after results | Planned |
| P2 | Review worker/pool/logging configuration | One worker, large per-worker DB pool, SQL logs at INFO | Stability and lower I/O | Planned after load evidence |

Paid infrastructure changes, database-region migration, and destructive production operations are excluded unless separately approved.

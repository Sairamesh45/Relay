# Relay benchmark results

## Methodology

- Date: 2026-12-03.
- Production requests were low-volume and sequential.
- Dashboard samples were executed from the existing authenticated Relay Brave tab using `fetch(..., {credentials: 'include', cache: 'no-store'})`; only status, byte size, timings, and `Server-Timing` were retained.
- New-connection DNS/TCP/TLS timings used `curl` from the development workstation.
- Frontend bundle sizes came from a production Vite build using existing locked dependencies.
- Three-sample endpoint sets support medians but not a meaningful p95/p99; larger controlled samples will be collected after implementation.

## Before changes

See `BASELINE.md` for the endpoint table. Key values:

- Authenticated `/auth/me`: 652 ms client median, 613 ms backend median.
- `/usage/summary`: 1,370 ms client median.
- `/models?limit=500`: 3,169 ms client median, 1,599,994 bytes.
- `/reliability/summary`: 1,823 ms client median.
- First observed Overview -> Providers navigation issued a credentials request lasting about 1,508 ms.
- Main JS: 201.82 kB raw / 66.64 kB gzip.

## After changes

Pending implementation and comparable production deployment.

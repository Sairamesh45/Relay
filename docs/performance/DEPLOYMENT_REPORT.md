# Relay performance deployment report

## Current status

Not deployed. Work is on `perf/production-optimization-2026-12-03` from base commit `7df19b3`.

## Protected production state

- Backend checkout: `/var/www/relay`.
- Service: `relay.service`.
- Production CORS patch backup: `C:\Projects\relay-production-cors-2026-12-03.patch`.
- Database migration head before work: `c8e12f345678`.
- Nginx syntax was valid before work.

## Planned rollback

1. Keep the pre-deployment checkout/config backup and recorded commit.
2. If verification fails, restore the prior application commit and preserved CORS/config files.
3. Restart `relay.service`; validate health, CORS, auth, models, non-streaming, and streaming.
4. Reload Nginx only after `nginx -t` succeeds.

## Deployment verification

Pending tests, benchmark review, security review, publication, and deployment.

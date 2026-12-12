# Testing strategy

## Automated (backend): `cd backend && .venv/Scripts/python -m pytest`

| Suite | Covers |
|---|---|
| `tests/test_units.py` | Phone normalization (7 formats), invalid and wildcard/injection inputs, masking, read-only SQL guard, identifier quoting, signed refs (tamper, wrong user, wrong purpose, expiry), password hashing, log scrubbing |
| `tests/test_api.py` | Full HTTP flows on mock data: CSRF, login/lockout/logout, cookie flags, phone/loan search, multi-customer matches, dedupe, masking per role, overview KPIs, section paging/sort/filter, unavailable sections, ref binding (cross-user and cross-customer), RBAC, audit trail contents, rate limit and daily quota |
| `tests/test_mysql_source.py` | The **real MySQL query builder** run against a SQLite fixture: grouping by customer key, dedupe of re-allocated loans, search via related table, enrichment (latest row wins), section pagination/sort/filter, unmapped sections, mapping validation (missing columns, unindexed columns, bad identifiers), shipped mapping file parses |

## Frontend
`cd frontend && npm run build` (includes `tsc` type checking).

## Integration (needs network access to the bastion)
1. `python -m scripts.discover_schema`: connectivity, grants and schema.
2. `python -m app.cli check-mapping`: every mapped name exists; review the unindexed list.
3. Run with `DATA_SOURCE=mysql`. Then check:
   - `/api/system/status` shows `tunnel.state=connected`, `database.reachable=true`, `mapping_status=verified`;
   - known phone and loan pairs from a data owner return the expected customer, loans and sections;
   - a number stored in each discovered format matches;
   - `EXPLAIN` the generated SQL (enable `LOG_LEVEL=DEBUG` temporarily in a non-prod environment) and confirm `type=ref/range`, never `ALL`, on large tables.
4. Resilience: kill the SSH session (or block the port). The status page shows `disconnected` and requests return `503 data_source_unavailable`. Restore it and the tunnel reconnects with backoff, with no restart needed.

## Security testing
- Try a non-GET without `X-Requested-With`, then expect 403. Try forged, expired and other-user refs, then expect 404.
- Confirm role masking: agent responses must never contain an unmasked phone or email (grep the response).
- Confirm the DB account cannot write: `INSERT` with the app credentials must fail at the server, not just in the app guard.
- Run OWASP ZAP baseline against the nginx endpoint. Check headers, cookie flags and the TLS config (testssl.sh).

## Performance testing
- k6 or Locust: 50 concurrent users, 1 search/10s per user plus section views. Targets: p95 search < 800 ms,
  p95 section < 500 ms over the tunnel. Watch pool saturation (`pool_timeout` errors) and DB `max_execution_time` hits.

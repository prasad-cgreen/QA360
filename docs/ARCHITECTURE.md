# QA360: Architecture

## 1. System overview

```mermaid
flowchart LR
  U[Employee browser] -- HTTPS --> N[nginx<br/>TLS, CSP, rate limits,<br/>static SPA]
  N -- /api --> A[FastAPI service]
  subgraph A [FastAPI service: one process per container]
    R[Routes + RBAC + CSRF] --> S[QA360Service<br/>masking, refs, KPIs]
    S --> D{DataSource}
    D -->|DATA_SOURCE=mock| M[MockDataSource<br/>synthetic, labelled]
    D -->|DATA_SOURCE=mysql| Q[MySQLDataSource<br/>query builder driven by<br/>verified schema mapping]
    Q --> P[ReadOnlyDB<br/>SQLAlchemy pool, read-only session,<br/>statement guard, timeouts]
    P --> T[SSHTunnel<br/>paramiko, pinned host key,<br/>keepalive, auto-reconnect]
    R --> AU[(App DB<br/>users, sessions, audit)]
  end
  T -- SSH :10210 --> B[Bastion 115.84.171.60]
  B -- TCP :46898 --> DB[(MySQL 8<br/>cgreeninternalworkdb<br/>replica/dump, READ ONLY)]
```

The diagram follows the requested workflow:
**Employee Login → Global Search → Backend Search Engine → SSH Tunnel → Data Aggregation → QA360 Dashboard.**

| Layer | Module | Responsibility |
|---|---|---|
| Edge | `nginx/nginx.conf` | TLS 1.2+, HSTS, CSP, per-IP rate limits, SPA hosting, `/api` proxy |
| Frontend | `frontend/` (React + TS + Tailwind + shadcn/ui) | Search, QA360 dashboard, audit log and status pages; no secrets, no PII in storage or URLs |
| API | `app/api/routes.py`, `deps.py` | Session auth, RBAC, CSRF header check, rate limits and quotas, audit hooks |
| Domain | `app/services/qa360.py` | Grouping, masking, signed refs, KPI aggregation, section metadata |
| Search input | `app/services/normalize.py` | Auto-detect phone vs loan, normalize +91/0-prefix, exact-match variants |
| Mapping | `app/services/mapping.py` + `config/schema_mapping.yaml` | Logical fields → **verified** tables and columns; validated against `information_schema` |
| Live data | `app/datasource/mysql_source.py` | Bounded, parameterized, index-friendly SELECTs; dedupe; one-to-many handling |
| DB access | `app/db/business.py` | Pool, `transaction_read_only=ON`, `max_execution_time`, SQL guard, sanitized errors |
| Tunnel | `app/db/tunnel.py` | Local forward on 127.0.0.1, host-key verification, reconnect with backoff |
| App DB | `app/db/appdb.py` | Users, server-side sessions (hashed tokens), append-only audit log |

## 2. Why a schema mapping instead of hard-coded SQL

The live schema could not be inspected while this was built, and the requirement was to never invent tables or
columns. So the query builder is generic, and **all** physical names come from `config/schema_mapping.yaml`:

- Every name is checked against `information_schema.COLUMNS` before the first query. If any is missing, the API
  refuses to query and the status page shows `mapping_status: invalid`.
- Columns used for search and joins are checked for a leading index. Missing ones are logged as full-scan risks.
  This matters because `dossier` is about 7 GB and `cdr_outcomes` is about 23 GB.
- The mapping is data, not code. Once discovery finishes, wiring up the real schema needs no code changes.

## 3. Search and aggregation flow

1. **Classify and normalize** the input. A phone becomes a 10-digit national number plus stored variants
   (`98…`, `098…`, `9198…`, `+9198…`, `+91 98…`, `91-98…`). A loan number becomes its as-typed and upper-case forms.
   Matching is **exact** (`IN (…)` on an indexed column); wildcards are impossible by construction.
2. **Locate lookup rows** (`dossier`) through each configured search source: a column on `dossier` itself, or a
   related table (e.g. contacts) linked back to `dossier`. Hard cap: 200 rows.
3. **Expand to the whole customer** when `customer.key` is mapped, so all of that customer's loans appear.
4. **Group and de-duplicate**. Rows → customers (by `customer.key`) → loans (by `loan_account_number`). The same
   loan in several monthly allocation files (the repeated `dossier_code` rows seen in DBeaver) collapses into
   **one loan** that keeps every row id, so related history from older allocations is still reachable.
   The newest non-null value wins for each field.
5. **Enrich** from joined 1:1 sources (e.g. a profile table, latest row by `order_by`).
6. **Mask and sign**. PII is masked by role. Each customer and loan gets an encrypted (AES-GCM), user-bound,
   expiring `ref`. Later requests can only open records the same user actually found.
7. **Sections** (payments, collections, communications, contacts, addresses) load **independently and
   lazily**, each one a separate endpoint with server-side sort, filter and has-more pagination (no `COUNT(*)`
   on huge tables; max 100 pages).

## 4. Security architecture (summary; see SECURITY.md)

Defense in depth for "never write to the business DB": a SELECT-only account, then a read-only session,
then a single-statement SELECT guard, then bound parameters plus whitelisted identifiers.
Anti-bulk-extraction: exact match only, result caps, signed refs (no ID enumeration), per-minute rate
limits, daily quotas, no export endpoint, and a full audit trail.

## 5. Scalability notes

- One API process per container. The SSH tunnel, DB pool (5 + 5 overflow) and in-memory rate limiter are
  per process. Scale horizontally with replicas, move `APP_DB_URL` to Postgres (shared sessions, audit and
  quotas), and swap the in-memory limiter for Redis.
- Blocking DB I/O runs in FastAPI's threadpool, so the event loop stays responsive.
- Per-statement timeout (`max_execution_time`), plus socket read timeout and pool timeout, bound the worst case.
- Data freshness: `MAX(<indexed column>)` or `information_schema.TABLES.UPDATE_TIME`, cached for 5 minutes.
- Caching of business data is deliberately **off** (PII). The only cached item is the freshness timestamp.

## 6. Alternatives considered

| Choice | Alternative | Why this one |
|---|---|---|
| Vite + React SPA | Next.js | Internal tool behind auth with no SEO/SSR need. A static SPA is simpler to secure, with no Node server in prod. |
| In-house paramiko tunnel | `sshtunnel` | `sshtunnel` is unmaintained and breaks with paramiko 4. |
| Local users + sessions | OIDC SSO | SSO needs IdP details we don't have. `AuthService.authenticate` is the single swap point. |
| SQLite app DB | Postgres | Zero-ops for a single instance. Move to Postgres when running more than one replica. |
| SSH tunnel from the app | VPN / private link | The tunnel works with today's access. A site-to-site VPN plus a direct private DB route would remove a moving part. |

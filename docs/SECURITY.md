# QA360: Security controls

| Requirement | Implementation | Where |
|---|---|---|
| Read-only DB account | Operational: create `c360_ro` with `GRANT SELECT ON cgreeninternalworkdb.* TO 'c360_ro'@'<bastion-ip>'`. Discovery flags write-capable grants. | `scripts/discover_schema.py` |
| Never write to business DB | `SET SESSION transaction_read_only=ON` on every pooled connection, plus a statement guard (single SELECT/WITH/SHOW/EXPLAIN only, no comments, no `FOR UPDATE`/`INTO OUTFILE`), plus no write code paths | `app/db/business.py` |
| SQL injection | All values are bound parameters. Identifiers come only from the mapping (regex-validated, checked against `information_schema`, backtick-quoted). Sort and filter accept only whitelisted logical keys. | `mysql_source.py`, `mapping.py` |
| Secrets | Environment or Docker secrets only. Pydantic `SecretStr`. Never logged or returned. The frontend has no config secrets. | `core/config.py`, `.env.example`, `docker-compose.yml` |
| Authentication | Local accounts (scrypt hashes, 12+ chars, 3 character classes), server-side sessions (token stored as SHA-256), fixed 8 h from sign-in with no inactivity logout (SESSION_ABSOLUTE_HOURS / SESSION_IDLE_MINUTES=0), lockout after 5 failures, constant-time unknown-user path | `services/auth.py`, `core/security.py` |
| SSO | `AuthService.authenticate()` is the single swap point for OIDC/SAML. Roles can map from IdP groups. | `services/auth.py` |
| RBAC | `agent` (masked PII), `supervisor` (full PII), `auditor` (audit log only), `admin`, `qa_auditor` (own call-quality audits only), `qa_admin` (the QA head: auditor rights plus the QA Admin panel). `qa_admin` is granted at sign-in only to employee codes in `QA_ADMIN_EMPLOYEE_CODES` or granted by a Super Admin in the portal (`c360_qa_admin_grants`), and every `/api/admin/*` call re-checks role **and** list (403 + `access_denied` otherwise). `super_admin`: portal only (own cookie): monitoring, account management (add QA auditors by employee code as QA Auditor or QA Admin, only active Customer360 quality analysts, with a read-only lookup and no password stored; deactivate/reactivate, unlock, QA Admin on/off, Super Admin accounts) and a read-only view and download of every auditor's audits; every change is logged. | `core/security.py`, `api/deps.py` |
| PII masking | Server-side by PII class (phone `98XXXXX210`, email `r***@domain`, address keeps only the last component). Raw values never reach unauthorized browsers. | `services/masking.py` |
| Audit logging | Login, failed login, logout, search (masked value plus keyed hash of the normalized query, so investigators can check "was this number searched?" without storing it), every overview and section view with the records touched, denials, rate-limit and quota hits. Fail-closed: if the audit write fails, the data isn't returned. | `services/audit.py`, `api/routes.py` |
| Rate limiting | nginx per-IP (20 r/s API, 10/min login), plus per-user searches/min, views/min, login attempts/IP/min | `nginx.conf`, `core/ratelimit.py` |
| Bulk-extraction prevention | Exact match only, max 25 customers and 200 rows per search, encrypted, user-bound, expiring refs (no ID enumeration, internal ids hidden), page size ≤ 50, page ≤ 100, daily quotas (300 searches, 3000 views), no export feature | `routes.py`, `qa360.py` |
| SSH host-key verification | `RejectPolicy` plus mandatory pinned `known_hosts`. A mismatch stops the tunnel and logs loudly. | `db/tunnel.py`, `core/config.py` |
| HTTPS and session security | TLS 1.2/1.3, HSTS. Cookie is `HttpOnly; Secure; SameSite=Strict; Path=/api`. CSRF: custom header required on every non-GET. | `nginx.conf`, `routes.py`, `main.py` |
| No raw errors | Uniform error envelope with `request_id`. DB and SSH exceptions are mapped to generic messages. Validation errors never echo input. | `core/errors.py`, `db/business.py` |
| Logging hygiene | Log scrubber masks digit runs, emails and `password=` patterns. SQLAlchemy `hide_parameters=True`. paramiko held at WARNING. | `core/logging.py` |
| Browser hardening | Strict CSP (no inline scripts), `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `Cache-Control: no-store` on API | `nginx.conf`, `main.py` |
| Container hardening | Non-root user, read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, API not published to the host | `Dockerfile`, `docker-compose.yml` |
| PII in the frontend | Search queries never go in URLs (POST body, kept in memory only). No PII in `localStorage`. | frontend |

## Data protection (India context)
This system processes personal and financial data of borrowers. Align with the **DPDP Act 2023** and the lender's
RBI outsourcing / recovery-agent guidelines: purpose limitation (collections servicing only), role-based minimization
(masking), access logging, retention limits on the audit log, and incident response. Agree with compliance on:
- audit log retention, plus export to the SIEM (ship JSON logs with `LOG_JSON=true`),
- which roles may unmask PII,
- whether recovery agents (third parties) may use the tool at all.

## Operational checklist before go-live
- [ ] Dedicated SELECT-only DB account; discovery shows `grants_write_capable: false`
- [ ] Bastion host key verified out of band; key file permissions restricted; key not in Downloads
- [ ] `APP_ENV=production`, `SESSION_COOKIE_SECURE=true`, `ENABLE_DOCS=false`, strong `APP_SECRET_KEY`
- [ ] Valid TLS certificate (internal CA is fine)
- [ ] App DB on Postgres with backups if more than one replica
- [ ] Quotas and limits reviewed with operations
- [ ] Penetration test / security review sign-off

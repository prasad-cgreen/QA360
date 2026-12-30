# QA360 — API Contract (v1)

Base path: `/api`. JSON everywhere. Interactive docs (when `ENABLE_DOCS=true`): `/api/docs` (Swagger) and `/api/openapi.json`.

## Conventions

- **Auth**: server-side session, delivered as the `c360_session` cookie (HttpOnly, SameSite=Strict, Secure in production). The SPA never sees a token.
- **CSRF**: every non-GET request must send the header `X-Requested-With: c360`. Requests without it get `403 csrf_failed`.
- **Errors** always use this shape (raw DB/SSH errors are never returned):
  ```json
  { "error": { "code": "invalid_query", "message": "Human readable text", "field": "query", "request_id": "…" } }
  ```
  Codes: `unauthenticated` (401), `forbidden` (403), `csrf_failed` (403), `invalid_query` / `validation_error` (400/422),
  `not_found` (404), `rate_limited` (429, has `retry_after` seconds), `quota_exceeded` (429),
  `account_locked` (429), `data_source_unavailable` (503), `internal_error` (500).
- **Opaque references**: search results return `ref` (customer group) and `loan_ref` (one loan) tokens. They are
  encrypted and authenticated (AES-256-GCM), bound to the user who searched, and expire (default 2h). Customer and section endpoints
  only accept these tokens, so nobody can enumerate records by ID. That limits bulk extraction.
- Every response that carries business data includes `"data_source": "mock" | "mysql"`. The UI **must** show a
  prominent "MOCK DATA" banner when it is `mock`.
- Monetary values are decimal **strings** (e.g. `"125000.00"`) to preserve precision. Dates are ISO-8601 strings.
  Any field can be `null`.
- PII fields are already masked server-side according to the caller's role (e.g. `98XXXXX210`). The UI shows them as-is.

## Auth

### `POST /api/auth/login`
Body `{ "username": "string", "password": "string" }` → `200`
```json
{ "user": { "username": "asha", "display_name": "Asha K", "role": "agent",
            "permissions": ["search", "view_customer"] } }
```
`401 invalid_credentials`, `429 account_locked` (after repeated failures).

### `POST /api/auth/logout` → `204`
### `GET /api/auth/me` → `200 { "user": {…} }` or `401`

Roles → permissions:

| role | permissions |
|---|---|
| `agent` | `search`, `view_customer` (PII masked) |
| `supervisor` | `search`, `view_customer`, `view_pii` |
| `auditor` | `view_audit` (the access audit log) |
| `qa_auditor` | `search`, `view_customer`, `qa_audit` (call-quality audits; own audits only) |
| `admin` | all of the above + `manage_users` |

## System

### `GET /api/health/live` (public) → `200 { "status": "ok" }`

### `GET /api/system/status` (authenticated)
```json
{
  "status": "ok | degraded | down",
  "data_source": "mock | mysql",
  "mapping_status": "verified | unverified | mock",
  "tunnel": { "state": "connected | connecting | disconnected | disabled", "since": "iso|null", "reconnects": 0 },
  "database": { "reachable": true, "latency_ms": 12.4, "server_version": "8.0.x|null" },
  "freshness": { "last_updated": "iso|null", "source": "column | table_stats | mock | null", "checked_at": "iso" }
}
```

## Search

### `POST /api/search` (permission `search`)
Body `{ "query": "9876543210", "type": "auto" | "phone" | "loan" }`

- `auto`: 10–13 digits (optionally `+`, spaces, dashes) → phone. Otherwise, if it matches the loan-number pattern → loan.
- Phone numbers are normalized (country code 91, leading 0 stripped) and matched **exactly** against all stored variants.
- No wildcard/partial search (anti bulk-extraction).

`200`:
```json
{
  "query_type": "phone",
  "normalized": "98XXXXX210",
  "data_source": "mock",
  "truncated": false,
  "results": [
    {
      "ref": "opaque",
      "customer": { "customer_id": "C-1001", "name": "R*** Sharma", "mobile": "98XXXXX210", "status": "Active" },
      "loans": [
        { "loan_ref": "opaque", "loan_account_number": "LN0001234567", "product": "Two Wheeler Loan",
          "lender": "Lender A", "loan_status": "Overdue", "dpd": 45, "outstanding_balance": "84500.00" }
      ]
    }
  ]
}
```
Empty match → `results: []` (not 404). `400 invalid_query` for malformed input. `429 rate_limited` / `quota_exceeded`.

## QA360

### `GET /api/customers/{ref}/overview` (permission `view_customer`)
```json
{
  "ref": "opaque",
  "data_source": "mock",
  "customer": {
    "available": true,
    "fields": { "customer_id": "C-1001", "name": "…", "mobile": "98XXXXX210", "alternate_mobile": null,
                "email": "r***@example.com", "address": "…", "city": "Pune", "state": "MH", "pincode": "411001",
                "status": "Active" }
  },
  "loans": [
    { "loan_ref": "opaque",
      "fields": { "loan_account_number": "…", "loan_type": "…", "product": "…", "lender": "…",
                  "sanctioned_amount": "150000.00", "disbursal_date": "2024-02-11", "tenure_months": 24,
                  "outstanding_balance": "84500.00", "emi_amount": "7250.00", "overdue_amount": "14500.00",
                  "dpd": 45, "bucket": "31-60", "loan_status": "Overdue", "allocation_code": "54S6H2",
                  "allocated_on": "2026-11-01" } }
  ],
  "kpis": { "total_loans": 2, "total_outstanding": "…", "total_overdue": "…", "max_dpd": 45, "total_emi": "…" },
  "sections": [
    { "key": "payments", "title": "Payments & Transactions", "kind": "payments", "scope": "loan", "available": true },
    { "key": "collections", "title": "Collections & Recovery", "kind": "collections", "scope": "loan", "available": true },
    { "key": "communications", "title": "Communication History", "kind": "communications", "scope": "loan", "available": true },
    { "key": "contacts", "title": "Contact Numbers", "kind": "contacts", "scope": "customer", "available": true },
    { "key": "addresses", "title": "Addresses", "kind": "addresses", "scope": "customer", "available": false }
  ]
}
```
`available: false` means the verified schema has no source for that section. Show an "unavailable" state, not an error.

### `GET /api/customers/{ref}/sections/{key}` (permission `view_customer`)
Query: `loan_ref` (optional, for `scope: loan` sections; omitted = all loans of the customer),
`page` (1-based, default 1), `page_size` (default 25, max 50), `sort` (a column key), `dir` (`asc|desc`),
`filter_field` + `filter_value` (exact match on a column with `filterable: true`).

```json
{
  "key": "payments", "title": "Payments & Transactions", "kind": "payments", "scope": "loan",
  "available": true, "data_source": "mock",
  "columns": [
    { "key": "payment_date", "label": "Payment Date", "type": "date", "sortable": true, "filterable": false },
    { "key": "amount", "label": "Amount", "type": "money", "sortable": true, "filterable": false },
    { "key": "status", "label": "Status", "type": "status", "sortable": false, "filterable": true }
  ],
  "rows": [ { "loan_account_number": "…", "payment_date": "2026-10-05", "amount": "7250.00", "status": "Success" } ],
  "page": 1, "page_size": 25, "has_more": true
}
```
No total count: counting very large tables is expensive, so pagination is "has_more" style.

Column `type` values: `text | date | datetime | money | number | status | phone | email | long_text | boolean`.

Known logical row keys per section kind (used for timelines; any may be absent):
- `payments`: `payment_date, amount, reference, method, status, remarks, loan_account_number`
- `collections`: `event_date, agent, disposition, collection_status, ptp_date, ptp_amount, next_followup, remarks, loan_account_number`
- `communications`: `sent_at, channel (sms|email|whatsapp|call|…), direction, recipient, message, delivery_status, response, loan_account_number`
- `contacts`: `contact_type, value, is_primary, source, updated_at`
- `addresses`: `address_type, address, city, state, pincode, updated_at`

## Call Details

Dialer calls from `cdr_outcomes`, their recordings, and transcripts from `transcriptions`.
Join keys: `cdr_outcomes.account_id` = loan account number; `transcriptions.cdr_case_id` = `cdr_outcomes.id`
(looked up together with `dossier_code`, which uses the `(dossier_code, cdr_case_id, entity)` index).

`POST /api/search` responses also carry `account_only`: for a loan search with no `dossier` match whose
number exists in `cdr_outcomes.account_id`, `{ "account_number": "…", "calls_ref": "…" }`; otherwise `null`.
The overview carries `calls_ref` (all of the customer's loans) and `loans[].calls_ref` (one loan).

### `GET /api/calls` (permission `view_customer`)
Query: `ref` (a `calls_ref`), and optionally **one** of `date=YYYY-MM-DD`, `month=YYYY-MM`, or `start=YYYY-MM-DD&end=YYYY-MM-DD`
(inclusive). The filter applies to `cdr_outcomes.call_start_date` (the day the call was made; a `DATE`, compared
directly, with no timezone shift). Until 2026-12-02 it applied to `created_at` (upload time), which can be days or weeks
after the call. Results are ordered by call date and time, newest first. Copies of the same call (re-uploads) are
merged, and the newest upload's details are shown. The service re-checks every row against the selected dates before
responding. `created_at` is still returned as "Uploaded On" for information.
```json
{ "data_source": "mysql", "accounts": ["3200013278"],
  "period": { "kind": "month", "value": "2026-04", "from": "2026-04-01", "to": "2026-04-30" },
  "summary": { "total_calls": 3, "answered": 1, "recordings": 1 }, "truncated": false,
  "fields": [ { "key": "account_id", "label": "Account ID", "type": "text", "available": true,
                "source": "cdr_outcomes.account_id" } ],
  "recordings": [ { "call_ref": "…", "copies": 1, "fields": { "account_id": "3200013278", "call_start_time": "10:17:38", "…": "…" } } ] }
```
- `recordings`: only `call_status = 'Answered'` with an `http(s)` `recording_url` (placeholders such as `-` are dropped),
  newest first, one entry per recording link (duplicate rows of the same call are merged; `copies` counts them).
- `fields`: the 18 Call Details columns. A column the connected database lacks (e.g. `wrap_up_duration_dcold`) has
  `available: false` and a `null` value. MySQL `TIME` values are returned as `"HH:MM:SS"`.
- At most 500 calls per request (`truncated: true` beyond that; narrow with `date`/`month`).

### `GET /api/calls/agent-performance` (permission `view_customer`)
Query: `call_ref`. Returns the Agent Performance Report (`apr_records`) of the agent who handled that call, for the
call's date: `apr_records.agent_id = cdr_outcomes.employee_code` (fallback `agent_name = connected_to_agent`) and
`call_date = cdr_outcomes.call_start_date`. `status` is `found | not_found | no_agent`. When the APR export holds more
than one row for the agent that day, `report` is the row with the calls and the others (extra login sessions, usually
with no calls and overlapping the shift) are listed in `other_sessions`, never summed. Audited as `view_apr`.

### `GET /api/calls/transcript` (permission `view_customer`)
Query: `call_ref` (from `recordings[]`).
```json
{ "status": "complete", "available": true, "transcription": "Hello. …", "final_disposition": null,
  "disposition_name": null, "reason": null, "updated_at": "iso", "source": "transcriptions.transcription (cdr_case_id = cdr_outcomes.id)" }
```
`status` is `transcriptions.status` (`complete | pending | in_queue | inprogress | failed | cancelled`) or `none` when
no transcription row exists. Error codes: `calls_not_configured` / `transcripts_not_configured` (`503`) when required
columns are missing from the connected database.

## Audit

### `GET /api/audit` (permission `view_audit`)
Query: `page`, `page_size` (max 100), `username`, `action`.
```json
{ "rows": [ { "id": 1, "ts": "iso", "username": "asha", "role": "agent", "action": "search",
              "detail": "phone 98XXXXX210 → 1 result", "ip": "10.0.0.5", "status": "ok" } ],
  "page": 1, "page_size": 50, "has_more": false }
```
Actions: `login, login_failed, logout, search, view_overview, view_section, view_calls, view_transcript, view_apr,
qa_context, qa_submit, qa_update, qa_delete, qa_export, rate_limited, quota_exceeded, access_denied`.

## Call-quality audits (`/api/qa`, permission `qa_audit`)

An auditor scores a call recording against the Revised Quality Evaluation Sheet (`Quality_Evaluation_Sheet.xlsx`):
6 sections, 30 questions, 100 marks. Each question is answered `Y`, `N` or `NA`; `Y` and `NA` earn the question's
marks, `N` earns 0. `%` = obtained / 100; grade A+ (≥ 90), A (≥ 80), B (≥ 70), C (≥ 60), else D (the QA sheet's formula).

**Isolation.** Every query filters on `auditor_id` = the signed-in user. Another auditor's audit id returns `404`, lists
and exports contain only the caller's audits, and call refs are user-bound. Audits are stored only in the app DB
(`cgreeninternalworkdb`: `c360_qa_audits`, `c360_qa_audit_sections`, `c360_qa_audit_answers`); the production database
is only read.

- `GET /api/qa/form`: sections, questions (`key`, `label`, `marks`), answer options, grade bands, `tl_names` (the
  current shared TL list, A–Z; starts with 14 names).
- TL names (`c360_qa_tl_names`, one list shared by all auditors): `GET /api/qa/tl-names`; `POST /api/qa/tl-names`
  body `{name}` adds a name (201; 200 with `added: false` if it is already listed, any case/spacing; letters, spaces,
  `.`, `'`, `-` only, 2–64 characters); `DELETE /api/qa/tl-names?name=` takes it off the list (404 if not listed;
  400 for the last name). Removed names are only hidden: audits that name them keep them and can still be edited
  with them; adding the name again brings it back. Recorded in the activity log as `qa_tl_add` / `qa_tl_remove`.
- `GET /api/qa/context?call_ref=`: the Audit Information for a recording (`call_ref` from `GET /api/calls`):
  `call.account_id`, `customer_name` (dossier), `process_name` (`cdr_outcomes.campaign_name`), `employee_id` /
  `agent_name` (`apr_records.agent_id` / `agent_name` for the call date; when the APR has no row, falls back to
  `cdr_outcomes.employee_code` / `connected_to_agent` with `agent_source: "cdr_outcomes"`), `recording_url`, `call_date`,
  `agent_disposition`; `auditor` (signed-in user); `audit_date` (today, India time); `existing` (this auditor's
  earlier audit of the same recording, or `null`).
- `POST /api/qa/audits` body `{call_ref, tl_name, answers: {"<section>.<question>": "Y|N|NA", … all 30}, summary,
  submission_id, actual_disposition?, committed_date?, intent_score? (1–10), capability_score? (1–10)}` →
  `201 {audit, created: true}`. One audit per auditor per recording: repeating the same `submission_id` returns
  `200 {audit, created: false}` (double-click safe); a different submission for an audited recording is
  `409 already_audited` (update it instead). Different recordings of one account are separate audits.
- `GET /api/qa/audits?start=&end=&page=&page_size=` (audit date, inclusive) → `{rows, total, average_percentage, has_more}`.
- `GET /api/qa/audits/{id}`, `PUT /api/qa/audits/{id}` (same body without `call_ref`), `DELETE /api/qa/audits/{id}`.
- **One update per audit.** `PUT` does not overwrite: the submitted row is kept as `status = "Edited"` (with its own
  sections and answers) and the update is stored as a **new** row, `status = "Active"`, `original_id` = the submitted
  row, `update_count = 1`. The response is that new row (new `id`), with `can_update: false`. Another `PUT`, to either
  row, is refused: `409 update_limit` (or `404` for the Edited row). Every read (list, context, export, `GET`) and
  `DELETE` sees only Active rows; Edited rows are history in the database. Each audit row carries `status`,
  `original_id`, `update_count` and `can_update`. Unique keys: one Active audit per auditor per recording
  (`auditor_id, recording_hash, active_slot`) and one update per original (`original_id`).
- `GET /api/qa/export?start=YYYY-MM-DD&end=YYYY-MM-DD` (≤ 1 year, by audit date) → a genuine `.xlsx` in the layout
  of `Quality Audit Sheet November Month 26.xlsx`: merged two-row header, then per audit a 4-row block (marks row,
  Y/N/NA row, data row with the sheet's live formulas for marks, Total Score, %, Grade; blank row). Header
  `X-Audit-Count` gives the number of audits.

## QA Admin panel (`/api/admin`, the head of the QA team only)

Same sign-in as the auditors (employee code + password). An account gets role `qa_admin` when its employee code is
listed in `QA_ADMIN_EMPLOYEE_CODES`; every call checks the role **and** the list, so anyone else (other auditors
included) gets `403 forbidden`, logged as `access_denied`. Read-only; only current (`Active`) audits.

- `GET /api/admin/auditors` → `{auditors: [{id, username, name, active}]}`: every QA account, plus anyone with audits.
- `GET /api/admin/summary?start=&end=` (audit date, inclusive; both or neither) → `{total, average_percentage, fatal,
  auditors_with_audits, auditors: [{id, username, name, audits, average_percentage, fatal, grades: {"A+", "A", "B",
  "C", "D"}, first_audit_date, last_audit_date, is_head}]}`. The QA head (`is_head: true`, from
  `QA_ADMIN_EMPLOYEE_CODES`) is listed first, then the other auditors by most audits. Logged as `admin_view`.
- `GET /api/admin/audits?start=&end=&auditor_id=&page=&page_size=` → like `GET /api/qa/audits`, every auditor's
  rows (or one auditor's) with `auditor_id`, `auditor_username`, `auditor_name`.
- `GET /api/admin/export?start=YYYY-MM-DD&end=YYYY-MM-DD[&auditor_id=]` → the same `.xlsx` as `GET /api/qa/export`
  (same builder, same layout; the "QA Name" column tells auditors apart), for one auditor or all auditors combined.
  ≤ 1 year. `X-Audit-Count` header. Logged as `admin_export`.

## Super Admin portal (`/api/superadmin`, role `super_admin`, own cookie `c360_admin_session`)

Sign-in `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`. A regular app session is never accepted here (401).
Monitoring: `GET /login-history`, `GET /audit` (activity log), `GET /status`.

**Accounts.** Every change is recorded in the activity log (`user_status`, `user_role`, `user_unlock`, `user_password`,
`user_create`; detail ends with "(Super Admin portal)").
- `GET /users` → `{users: [{id, username, display_name, role, is_active, kind: "customer360"|"local", locked,
  locked_until, created_at, last_login_at, last_logout_at, open_sessions, audits, qa_admin, qa_admin_source:
  "settings"|"portal"|null}]}`. No password data.
- `PATCH /users/{id}` body `{is_active}` **or** `{qa_admin}` (exactly one).
  - Deactivating ends the account's sessions at once. A deactivated Customer360 account can't sign in, even with
    the right password: `403 account_disabled`, said only after the password is verified.
  - Refused: your own account (`cannot_deactivate_self`) and the last active Super Admin (`last_super_admin`).
  - `qa_admin` applies to QA accounts only (`not_a_qa_account`). Granting stores a row in `c360_qa_admin_grants`
    and takes effect without a new sign-in.
  - A QA Admin from `QA_ADMIN_EMPLOYEE_CODES` can't be removed here: `409 set_in_settings`.
- `POST /users/{id}/unlock` clears the failed sign-ins and the lock.
- `POST /users/{id}/password` body `{password}`: Super Admin (local) accounts only; the account's sessions end.
  Customer360 accounts are refused: `400 customer360_account`.
- `GET /users/lookup?code=CNTR0235` → `{employee_code, status, name, user_type, account, settings_admin}`: who an
  employee code is in Customer360 (read-only; no password or PII columns). `status`: `ready` (can be added),
  `registered` (already has a QA360 account, in `account`), `not_found`, `inactive` (deactivated or deleted in
  Customer360), `not_qa` (user type not in `EXTERNAL_AUTH_USER_TYPES`). Errors: `invalid_code`, `customer360_off`
  (no Customer360 connection), `503` when the business DB is unreachable.
- `POST /users/auditors` body `{employee_code, role: "qa_auditor"|"qa_admin"}` → `201`: adds a new QA auditor before
  their first sign-in. They sign in with their employee code and Customer360 password; QA360 stores no password and
  writes nothing to Customer360. `qa_admin` also stores a row in `c360_qa_admin_grants`. Errors: `404 c360_not_found`,
  `c360_inactive`, `c360_not_qa`, `409 already_registered`, `invalid_role`. Logged as `user_create`.
- `POST /users` body `{username, display_name, password}` → `201`: a new Super Admin account.
  - Username: 3–64 characters, lower-case letters, digits, `.`, `_` or `-`.
  - Password: 12+ characters, at least 3 character classes.
  - Errors: `invalid_username`, `weak_password`, `409 username_taken`.
  - QA auditors are never created here; they come from Customer360.

**QA audits (read-only).** `GET /qa/summary`, `GET /qa/audits`, `GET /qa/export` have the same parameters and
responses as `/api/admin/summary|audits|export` (same functions, same `.xlsx`). Logged as `admin_view` /
`admin_export` with "(Super Admin portal)".


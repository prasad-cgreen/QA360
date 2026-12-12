# QA360: Local setup, connectivity validation and schema discovery

## 0. Status at hand-off (2026-11-24)

| Item | Status |
|---|---|
| DB engine | **MySQL 8** (verified from DBeaver connection config: driver `mysql8`) |
| DB address (from bastion) | `192.168.60.53:46898`, database `cgreeninternalworkdb`, user `cgreeninternalworkdbuser` |
| SSH bastion | `115.84.171.60:10210`, user `cgreenclientworkuser`, **public-key auth** (DBeaver uses a key file) |
| Reachability from the dev machine | **Port 10210 timed out** (ICMP ping OK). Likely an IP allow-list or VPN requirement. |
| Live schema discovery | **Not yet run** (blocked by the above). The app runs on labelled mock data until then. |
| Verified schema facts | Table names in the DBeaver tree, plus `dossier` columns `id, dossier_code, dossier_file, tenant_id, lender_id, product_id` |

### Open questions for the DB/infra owners
1. Which source IPs or VPN are allowed to reach `115.84.171.60:10210`? Will the production host be allowed?
2. Can we get a **dedicated SELECT-only** DB account (and confirm `cgreeninternalworkdbuser` grants)?
3. The SSH host key fingerprint of the bastion (for out-of-band verification, §3).
4. Refresh schedule of this replica/dump (for the freshness indicator). Is it a live replica or a periodic dump?
5. Which column(s) hold the customer mobile number and loan account number? Is there a stable customer id?
6. Data-protection policy: which roles may see unmasked phone, email and address? Audit log retention period?

## 1. Prerequisites
- Python 3.12+ (developed on 3.14), Node 20+ (developed on 24), Git
- Network access to the SSH bastion (for live mode only)

## 2. Run locally with mock data (no DB needed)

```bash
cp .env.example .env
#   set APP_SECRET_KEY (python -c "import secrets; print(secrets.token_urlsafe(48))")
#   keep DATA_SOURCE=mock, SESSION_COOKIE_SECURE=false for http://localhost

cd backend
python -m venv .venv
.venv/Scripts/activate            # Windows (Git Bash: source .venv/Scripts/activate) | Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python -m app.cli create-user admin --role admin --name "Local Admin"     # prompts for a strong password
python -m app.cli create-user agent --role agent --name "Test Agent"
uvicorn app.main:app_factory --factory --reload --port 8000

# second terminal
cd frontend
npm install
npm run dev            # http://localhost:5173 (proxies /api to :8000)
```

Mock test inputs (all synthetic):

| Input | Shows |
|---|---|
| `9000000001` / `+91 90000 00001` | one customer, one loan |
| `9000000003` | **two** customers share the number (one has 3 loans) |
| `9000000005` | closed account |
| `MOCK-LN-0002` (loan search) | loan lookup, with duplicate allocation rows collapsed |
| `9999999999` | no results |

Swagger UI: http://localhost:8000/api/docs

## 3. Prepare SSH access (live mode)

1. **Key file.** DBeaver currently points at `C:\Users\<you>\Downloads\Public.pem`. Despite its name, that file is
   an **OpenSSH private key**. Move it out of Downloads into a protected location, restrict it to your user,
   and reference it with `SSH_PRIVATE_KEY_PATH`:
   ```powershell
   New-Item -ItemType Directory -Force "$env:USERPROFILE\.ssh\c360"
   Move-Item "$env:USERPROFILE\Downloads\Public.pem" "$env:USERPROFILE\.ssh\c360\id_bastion"
   icacls "$env:USERPROFILE\.ssh\c360\id_bastion" /inheritance:r /grant:r "$env:USERNAME:(R)"
   ```
   Then update DBeaver's SSH tab to the new path.
2. **Pin the SSH host key** (required; the app refuses unknown host keys):
   ```bash
   ssh-keyscan -p 10210 115.84.171.60 > secrets/known_hosts
   ssh-keygen -lf secrets/known_hosts      # compare this fingerprint with the server admin's (question 3)
   ```
   Set `SSH_KNOWN_HOSTS_PATH` to that file. If the key ever changes, the tunnel stops with `host_key_mismatch`.
   Investigate before replacing it.
3. **Validate connectivity**:
   ```bash
   ssh -i <key> -p 10210 -o UserKnownHostsFile=secrets/known_hosts cgreenclientworkuser@115.84.171.60 -N -L 3307:192.168.60.53:46898
   mysql -h 127.0.0.1 -P 3307 -u cgreeninternalworkdbuser -p cgreeninternalworkdb -e "SELECT VERSION(), @@version_comment"
   ```

## 4. Run schema discovery (Phase 1–2)

With `.env` filled in (`DB_PASSWORD`, `SSH_PRIVATE_KEY_PATH`, `SSH_KNOWN_HOSTS_PATH`):
```bash
cd backend
python -m scripts.discover_schema                 # writes discovery/schema_report.{md,json}
python -m scripts.discover_schema --tables dossier customer_contacts customer_profiles collections_messages
```
The report contains engine/version, account grants (flags write-capable accounts), replication lag, all tables,
columns, indexes, declared FKs, **inferred** relationships (clearly marked), candidate phone, loan, customer-key
and timestamp columns, and a **PII-safe format profile** of each candidate (value shapes like `+99 9{10}`, null %,
duplicate ratio). Raw values are never printed. The report is still internal: don't share it outside the team.

## 5. Fill in the mapping

Edit `backend/config/schema_mapping.yaml` using **only** columns from the report. See
[DATABASE_MAPPING.md](DATABASE_MAPPING.md) for the format and a worked example. Then:
```bash
python -m app.cli check-mapping     # every name must exist; lists non-indexed search/join columns
```
Set `status: verified` once a data owner has reviewed it, then switch `.env` to `DATA_SOURCE=mysql`.

## 6. Run tests
See [TESTING.md](TESTING.md).

## 7. Troubleshooting

### `ImportError: DLL load failed … An Application Control policy has blocked this file`
Windows **Smart App Control** (or a WDAC policy) is blocking an unsigned compiled Python file (`.pyd`).
It decides per file using Microsoft's cloud reputation, which can change from one day to the next,
so a file that loaded yesterday may be blocked today.

1. Find out which file was blocked (PowerShell):
   ```powershell
   Get-WinEvent -LogName 'Microsoft-Windows-CodeIntegrity/Operational' -MaxEvents 200 |
     Where-Object Id -eq 3077 | Select-Object -First 5 TimeCreated, Message | Format-List
   ```
2. Install a different, widely used version of that package. Example (2026-11-25):
   `pydantic-core 2.50.x` was blocked and `pydantic==2.12.5` + `pydantic-core==2.41.5` is allowed
   (now pinned in `backend/requirements.txt`).
3. `sqlalchemy\cyextension\*.pyd` is also blocked on this machine. That's harmless: SQLAlchemy
   automatically falls back to its pure-Python implementation.

Avoid turning Smart App Control off: on Windows 11 it cannot be switched back on without
reinstalling or resetting Windows. If the block can't be worked around, run the backend in Docker or on a server.

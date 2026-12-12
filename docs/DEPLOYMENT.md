# Deployment (Docker + nginx)

## Topology
`web` (nginx: TLS, SPA, `/api` proxy) → `api` (FastAPI, one process) → SSH tunnel → MySQL.
Only `web` publishes ports. `api` is on the internal network only.

## Steps
1. **Host**: a Linux VM whose public egress IP is allowed by the bastion (`115.84.171.60:10210`).
2. **Files**:
   ```bash
   cp .env.example .env      # set APP_ENV=production, SESSION_COOKIE_SECURE=true, ENABLE_DOCS=false,
                             # LOG_JSON=true, TRUSTED_PROXY_COUNT=1, DATA_SOURCE=mysql, DB_PASSWORD, APP_SECRET_KEY,
                             # SSH_PRIVATE_KEY_PATH=/run/secrets/ssh_key, SSH_KNOWN_HOSTS_PATH=/run/secrets/known_hosts
   install -m 600 /path/to/key secrets/ssh_key
   ssh-keyscan -p 10210 115.84.171.60 > secrets/known_hosts   # verify the fingerprint out of band!
   cp tls.crt tls.key nginx/certs/
   ```
   In mock mode, `secrets/ssh_key` and `secrets/known_hosts` must still exist (they can be empty files).
3. **Mapping**: `backend/config/schema_mapping.yaml` (mounted read-only) must be verified.
4. **Start**: `docker compose up -d --build`
5. **First admin**: `docker compose exec api python -m app.cli create-user admin --role admin --name "Admin"`
6. **Verify**: `https://<host>/` → login → System Status shows tunnel `connected` and mapping `verified`.

## Operations
- Logs: `docker compose logs -f api` (JSON, PII-scrubbed). Ship them to the SIEM.
- Mapping change: edit the YAML, run `docker compose exec api python -m app.cli check-mapping`, then `docker compose restart api`.
- User admin: `python -m app.cli list-users | disable-user | unlock-user | set-password`.
- Backups: the `appdata` volume (users and audit) when using SQLite; otherwise back up the Postgres app DB.
- Scaling: more `api` replicas need `APP_DB_URL` on Postgres and a shared rate limiter (Redis).
- Rotating `APP_SECRET_KEY` invalidates outstanding refs (users simply search again) and changes audit query hashes.
  Record the rotation date.

## Without Docker (Windows/Linux service)
`uvicorn app.main:app_factory --factory --host 127.0.0.1 --port 8000` behind IIS/nginx with TLS, run as a
dedicated low-privilege service account. Serve `frontend/dist` as static files with the same headers as `nginx.conf`.

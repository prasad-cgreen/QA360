# QA360: Customer & Loan Information Dashboard

Internal, **read-only** web app. Authorized employees search by **phone number** or **loan account number** and get
a unified view of the customer, their loans, payments, collections and communications from the existing
`cgreeninternalworkdb` MySQL database (reached over an SSH tunnel).

> **Current data status (2026-11-24):** connected to the **live** `cgreeninternalworkdb` (MySQL 8.0.46) over the
> SSH bastion (`DATA_SOURCE=mysql`). The schema was discovered and `backend/config/schema_mapping.yaml` holds only
> verified tables and columns, with every join key checked against live data (see the header of that file).
> Mock mode (`DATA_SOURCE=mock`) remains for tests and offline UI work.
>
> The bastion path has about **430 ms per round trip** (ping is about 30 ms; DBeaver goes through the same path),
> so the data layer is built for minimal round trips: about 0.5 s per search or overview and about 0.9 s per
> section tab.

## Quick start (mock data)
```bash
cp .env.example .env                    # set APP_SECRET_KEY
cd backend && python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt
.venv/Scripts/python -m app.cli create-user admin --role admin --name "Admin"
cd ../frontend && npm install && npm run dev        # starts backend + frontend → http://localhost:5173
```
Try `9000000003` (two customers share a number) or loan `MOCK-LN-0002`.

## Documentation
| Doc | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System architecture, data flow, design decisions, alternatives |
| [docs/SETUP.md](docs/SETUP.md) | Local setup, SSH/key prep, connectivity validation, **schema discovery**, open questions |
| [docs/DATABASE_MAPPING.md](docs/DATABASE_MAPPING.md) | What's verified, mapping format, relationship hypotheses to confirm |
| [docs/API.md](docs/API.md) | REST contract (also Swagger at `/api/docs`) |
| [docs/SECURITY.md](docs/SECURITY.md) | Security controls matrix, data-protection notes, go-live checklist |
| [docs/TESTING.md](docs/TESTING.md) | Test strategy and how to run each layer |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Docker + nginx production deployment and operations |

## Roadmap status
| # | Phase | Status |
|---|---|---|
| 1 | Requirements and connectivity validation | Engine confirmed (MySQL 8, key-based SSH). **Network access blocked**: needs an allow-list or VPN. |
| 2 | Schema discovery and relationship mapping | Discovery tool built (`scripts/discover_schema.py`). **Run it once access works.** |
| 3 | Backend architecture and search API | Done |
| 4 | Customer and loan data retrieval | Done (mapping-driven; activates with a verified mapping) |
| 5 | Dashboard UI/UX | Done |
| 6 | Authentication and security | Done (local accounts; SSO swap point documented) |
| 7 | Testing | Backend unit, API and query-builder tests done. Live integration and performance tests pending DB access. |
| 8 | Docker and deployment | Done (compose, nginx, hardening) |

## Project structure
```
QA360/
├─ backend/
│  ├─ app/
│  │  ├─ api/            routes.py (auth, search, customers, audit, status), deps.py (auth/RBAC/IP)
│  │  ├─ core/           config, security (RBAC, hashing, signed refs), errors, logging (PII scrub), ratelimit
│  │  ├─ db/             tunnel.py (SSH), business.py (read-only MySQL), appdb.py (users/sessions/audit)
│  │  ├─ datasource/     base.py (interface), mysql_source.py (live), mock_source.py (synthetic)
│  │  ├─ services/       catalog, mapping, normalize, masking, qa360, auth, audit
│  │  ├─ cli.py          user admin + check-mapping
│  │  └─ main.py         app factory, middleware
│  ├─ config/schema_mapping.yaml     ← fill from discovery (verified names only)
│  ├─ scripts/discover_schema.py     ← Phase 1–2 tool (read-only, PII-safe)
│  ├─ tests/
│  └─ Dockerfile
├─ frontend/             Vite + React + TypeScript + Tailwind + shadcn/ui
├─ nginx/                TLS + proxy config
├─ docs/
├─ docker-compose.yml
└─ .env.example
```

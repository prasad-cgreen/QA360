# QA360: Frontend

React 19 + TypeScript (strict) + Vite 8 + Tailwind CSS v4, with shadcn/ui-style components (Radix primitives) and TanStack Query.
The API contract is [`../docs/API.md`](../docs/API.md).

## Develop

```bash
npm install
npm run dev            # starts BOTH: backend (api, :8000) + frontend (web, http://localhost:5173)
npm run dev:web        # frontend only (when the backend runs elsewhere)
npm run dev:api        # backend only (uses ../backend/.venv)
```
`npm run dev` needs the backend virtualenv (`backend/.venv`) and a `.env` in the project root. `API_PORT=8001`
changes the backend port (also set `VITE_API_PROXY=http://127.0.0.1:8001`).

To proxy to another backend: `VITE_API_PROXY=http://127.0.0.1:8001 npm run dev`.

## Build

```bash
npm run typecheck      # tsc --noEmit
npm run build          # typecheck + production bundle in ./dist
npm run preview        # serve ./dist locally (same /api proxy)
```

`dist/` is a static SPA. In production, serve it with Nginx on the same origin as the API (`/api` reverse-proxied),
and fall back to `index.html` for client-side routes (`try_files $uri /index.html`).

## Environment

There are no build-time secrets. The SPA only calls the relative path `/api` with the session cookie.
`VITE_API_PROXY` only affects the dev/preview proxy.

## Notes

- **CSP**: no inline scripts. Radix positions popovers with inline `style` attributes, so `style-src` needs `'unsafe-inline'`.
- **PII**: search queries are held in memory only, never in URLs or storage. On logout or session expiry, all
  in-memory customer data and the query cache are cleared. `localStorage` holds only `c360.theme` and `c360.sidebar`.
- **Mock data**: if any response has `data_source: "mock"`, an amber "MOCK DATA" banner stays visible.
- **Adding components**: `components.json` is configured, so `npx shadcn@latest add <component>` drops files into `src/components/ui`.

## Layout

```
src/
  main.tsx, App.tsx          providers + routes (auth and permission guards)
  index.css                  Tailwind v4 theme tokens (light/dark)
  lib/                       api client, types, formatting, validation, queries, prefs
  context/                   auth, theme, in-memory session data (search, mock banner)
  components/ui/             shadcn-style primitives
  components/layout/         app shell, sidebar, global search
  components/customer/       profile header, KPIs, loan selector, overview, section table/timeline
  pages/                     login, search, customer, audit, status
```

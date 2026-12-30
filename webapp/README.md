# F1 StratLab webapp (React SPA)

Local telemetry SPA for the post-race web surface. It replaced the former
Streamlit UI; the FastAPI backend is shared with the parent F1 StratLab repo.

## First visit

On Home, choose **Start** to explore the app or **Skip** to go straight to work.
**Help** reopens the six examples from any page. The tour uses local 2025 data.
It leaves your session and chat draft in place. In the live Chat page, clicking
an example sends it immediately.

To remember a real session, choose **Set up session** on Home. Pick a year,
Grand Prix and session, optionally add drivers, then choose **Apply**. This
browser restores the selection on Home. Shared links keep their own settings.
Strategy accepts 2025 sessions only. In Comparison, choose **Compare** when
you want to load the results.

## Stack

React 19 · Vite · TypeScript (strict) · Vitest · oxlint · Prettier · Bun (package manager).

## Develop

```bash
bun install
npm run dev        # http://localhost:5173, proxies /api -> http://localhost:8000
```

> Bun is the package manager (`bun install` / `bun add`). Run the npm scripts with
> `npm run <script>` (or `bunx <tool>`): on Windows `bun run <script>` does not add
> `node_modules/.bin` to PATH, so `tsc`/`vite`/`prettier` come up "command not found".
> CI (Linux) uses `bun run` fine.

The dev server needs the FastAPI backend on `:8000` (repo-root `docker-compose.yml`,
service `backend`). The `/api` proxy in `vite.config.ts` mirrors the nginx proxy
in `nginx.conf`, so the client is always same-origin (zero CORS).

## Checks

```bash
bun run typecheck  # tsc -b
bun run lint       # oxlint
npm run test       # Vitest on Node
bun run build      # tsc -b && vite build -> dist/
bun run format:check
```

For a local comparison, put Bun 1.5.0 on PATH and run `npm run test:bun` with
the existing dependencies installed. This runs the same Vitest suite on Bun
with four isolated worker threads. Files marked `@vitest-environment node`
run without a DOM. UI tests use jsdom.

## Docker

```bash
docker compose up webapp   # http://127.0.0.1:8501, nginx serves dist/ + proxies /api -> backend:8000
```

The current service directory is `webapp/`, and the legacy Streamlit tree is
not part of the active runtime.

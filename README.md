<div align="center">

# F1 Telemetry Manager

### *FastAPI backend and React web app (post-race UI) for F1 StratLab.*

[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE) [![Python](https://img.shields.io/badge/python-3.11--3.12-blue)](https://www.python.org/) [![FastAPI](https://img.shields.io/badge/FastAPI-0.136-teal)](https://fastapi.tiangolo.com/) [![React](https://img.shields.io/badge/React-19-149eca)](https://react.dev/) [![Vite](https://img.shields.io/badge/Vite-8-646cff)](https://vite.dev/) [![FastMCP](https://img.shields.io/badge/FastMCP-3.x-purple)](https://github.com/jlowin/fastmcp) [![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/VforVitorio/F1_Telemetry_Manager)

[Parent project: F1 StratLab](https://github.com/VforVitorio/F1-StratLab) · [Historical architecture](docs/telemetry-architecture.md) · [Backend API reference](docs/API.md) · [Changelog](docs/CHANGELOG.md)

</div>

---

## What it is

F1 Telemetry Manager is the post-race surface of [F1 StratLab](https://github.com/VforVitorio/F1-StratLab): a FastAPI backend that wraps the strategy agents (N25–N31) and the telemetry / comparison / circuit-domination services, and a React web app (Vite + TypeScript + Tailwind + ECharts) that consumes them. It is vendored into F1 StratLab as a git submodule at [`src/telemetry/`](.) and shares the parent's data root, ML weights, and `.env`.

The backend can be tested standalone, but the chat and strategy endpoints
assume the F1 StratLab source, data, and model files live alongside this
submodule.

## Two surfaces

| Surface | Entry point | What it does |
| --- | --- | --- |
| **FastAPI backend** | `uv run uvicorn backend.main:app --port 8000` | REST endpoints for telemetry, comparison, circuit domination, strategy and chat. It can mount an external FastMCP server at `/mcp/` when `F1_MCP_ENABLED=true`. |
| **React web app** | `docker compose up` (service `webapp`) *or* `cd webapp && npm run dev` | Post-race SPA: telemetry dashboard, 60fps driver comparison, ML model lab, multi-agent strategy, race analysis, and a streaming AI chat that renders tool results (cards + ECharts) inline. Reports, sessions, image attach. |

Chat uses an in-process tool-calling loop with the OpenAI tool contract. With
`F1_MCP_ENABLED=true`, an external MCP client such as Claude Desktop or Cursor
can reach those tools over `/mcp/`.

## How to run

From the F1 StratLab repo root (recommended):

```bash
docker compose up
```

`docker compose up` publishes the backend on `127.0.0.1:8000` and the React web app on `127.0.0.1:8501` by default. The backend remains reachable by the web container over the private Compose network. Set `F1_PUBLISH_HOST=0.0.0.0` and configure `F1_API_KEY` only when direct network access to the API is required. The web app stays on loopback. The legacy Streamlit and voice surfaces are not part of `main`; their last complete submodule tree is preserved in this repository's `legacy_version` branch.

For a ChatGPT subscription, use the parent F1 StratLab checkout and its [native web launcher](https://github.com/VforVitorio/F1-StratLab/blob/main/INSTALL.md#native-web-app-for-the-chatgpt-plan). Run `uv run --locked f1-webapp --provider chatgpt` from the parent after building the web app. Open [Chat](http://127.0.0.1:5188/chat) and choose **ChatGPT plan** to configure the account, models and reasoning shared with Arcade and CLI. Keep account credentials on the host.

On **Home**, **Set up session** saves a year, Grand Prix, session and optional
drivers. **Help** opens six Bahrain 2025 examples. It leaves the saved session
and chat draft in place and makes no model requests.

The submodule Compose file is intended to run from a parent F1 StratLab
checkout. It mounts `../../src` and `../../data` from that checkout and reads
`../../.env` for the LLM provider. From `src/telemetry`, run
`docker compose --env-file ../../.env up` so Compose can read the publish host
and API key without passing the full environment file into the web container.
Both Compose files publish the API and web application on loopback by default.
Set `F1_PUBLISH_HOST=0.0.0.0` and configure `F1_API_KEY` only when direct
network access to the API is required. The web application remains local-only.
The parent `docker-compose.yml` remains the canonical command.

The external MCP endpoint is `http://localhost:8000/mcp/` when enabled. The
slashless `/mcp` path redirects to it. The old `/mcp/mcp` path remains available
for clients that already use it.

Manual install for development:

```bash
uv sync --frozen --extra dev
uv run uvicorn backend.main:app --reload --port 8000   # terminal 1
cd webapp && npm install && npm run dev                # terminal 2 (web app on :5173)
```

Requires Python 3.11 or 3.12.

## What the backend exposes

The REST routers use `/api/v1`. The [`docs/pages/backend-api.md` page](https://github.com/VforVitorio/F1-StratLab/blob/main/docs/pages/backend-api.md) in the parent repository
lists the full contract. `GET /health` checks liveness and `/docs` opens Swagger UI.

- **`/telemetry`**: GPs, sessions, drivers, lap times, per-lap telemetry, aggregated data (FastF1).
- **`/comparison/compare`**, two-driver fastest-lap comparison with synchronised delta.
- **`/circuit-domination`**, microsector-level dominant-driver map.
- **`/strategy`**, pace, tire degradation, situation, pit timing, radio NLP, FIA RAG and the orchestrated `recommend` endpoint that ties them together. Also drives the simulator (`/strategy/simulate`).
- **`POST /strategy/warmup`** accepts a 2025 GP, such as `{"year": 2025, "gp": "Miami_Gardens"}`. It prepares replay data and loads the pace, situation, pit and tire models for this backend process. Check the backend logs for progress and the response for readiness, including the optional cached Race Control feed. The route uses shared API authentication and its own rate limit. Warmup uses local models and skips team-radio audio and transcription.
- **Season-scoped regulation chat**, where `query_regulations` and `POST /api/v1/strategy/rag` accept an optional `year`. Omitting it keeps the historical unscoped lookup; supplying it selects the matching FIA rulebook.
- **`/chat`**, message, stream, tool-message and tool-message-stream. The tool-message endpoints implement the OpenAI tool-calling loop against the strategy MCP tools; `/stream` is the plain chat passthrough.
- **`/mcp/`**: FastMCP Streamable-HTTP transport. External MCP clients connect here to call the strategy tools directly.

> The voice chat surface (STT → LLM → TTS) was retired in v2. It remains available in this repository's `legacy_version` branch. The current `main` surface is text chat plus the team-radio transcript pipeline; radio audio is not interactive voice chat.

The backend and CLI use the parent package's data-root resolver. An explicit
`F1_STRAT_DATA_ROOT` takes precedence. Relative paths resolve from the
process's working directory. Without an override, use `data/` in a checkout
or `~/.f1-strat/data` for an installed package. First-run downloads require a
writable cache. The default read-only Compose data mount can warm an already
populated cache.

## Project layout

- [`backend/`](backend/): FastAPI app
  - [`api/v1/endpoints/`](backend/api/v1/endpoints/): `telemetry`, `comparison`, `circuit_domination`, `strategy`, `chat`
  - [`services/`](backend/services/), chatbot (chat engine, MCP bridge, stage tracker, LLM service), telemetry, simulation
  - [`mcp_tools.py`](backend/mcp_tools.py): FastMCP server wrapping the N25–N31 agents
- [`webapp/`](webapp/): React web app (Vite + TypeScript + Tailwind + ECharts)
- [`docs/`](docs/), architecture, changelog, multimodal and MCP notes
- [`tests/`](tests/), pytest coverage for chat engine, MCP bridge, comparison and telemetry services

## Tech stack

Backend: FastAPI 0.136, Pydantic 2.13, FastF1 3.4, FastMCP 3.4.10.
Frontend (web app): React 19, Vite, TypeScript, Tailwind v4, ECharts, TanStack Router/Query, Zustand.
Inference uses LM Studio on a local server, the separately billed OpenAI API,
or an eligible ChatGPT account through the parent native launcher.

## Frontend migration, done (v2)

The **backend stays FastAPI**, no question, and the **Streamlit frontend has been replaced by a modern React web app** (Vite + TypeScript + Tailwind v4 + ECharts + TanStack Router/Query). It keeps the original structure, menus and flows, but escapes Streamlit's design constraints: instant client-side navigation, a 60fps canvas replay, a redesigned pit-wall aesthetic, and a chat that streams the LLM reply for real over SSE and renders each tool's output (cards + charts) inline. The web app is now the only post-race surface; the legacy Streamlit and voice implementations are preserved on the `legacy_version` branch of this repository.

## Related

This repo is one piece of F1 StratLab:

- [F1 StratLab](https://github.com/VforVitorio/F1-StratLab), strategy engine, agents, CLI and Arcade live UI
- F1 Telemetry Manager *(this repo)*, backend and post-race React web app, vendored as a submodule
- [F1 AI Team Detection](https://github.com/VforVitorio/F1_AI_team_detection): YOLOv12 team identification from race footage
- [F1 Strategy Dataset](https://huggingface.co/datasets/VforVitorio/f1-strategy-dataset), trained weights and processed race data

## About

Originally built as a coursework project (Santiago Souto Ortega and Víctor Vega Sobral, fourth year, *Grado en Ingeniería de Sistemas Inteligentes*) and later refactored into the post-race surface of F1 StratLab. Pull requests and issues are welcome at [VforVitorio/F1_Telemetry_Manager](https://github.com/VforVitorio/F1_Telemetry_Manager).

Licensed under the Apache License 2.0, see [`LICENSE`](LICENSE).

The [historical telemetry index](docs/telemetry-index.md) adapts F1DB data
under the Creative Commons Attribution 4.0 International license.

---

> **Disclaimer, no copyright infringement intended.** Formula 1, F1 and related marks are trademarks of Formula One Licensing B.V. and are used here for reference only. Race data is sourced from public APIs (FastF1) and used strictly for educational and non-commercial purposes. This project is not affiliated with, endorsed by, or in any way officially connected to Formula 1, the FIA, or any F1 team.

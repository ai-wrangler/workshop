# Workshop

A private web app that knows what is in my electronics and DIY workshop, and an MCP connector (also
"Workshop") that lets Claude, ChatGPT or any other AI use that knowledge when planning builds.

- App: https://workshop.viitols.lv
- Connector: https://workshop.viitols.lv/mcp (OAuth 2.1 with dynamic client registration + PKCE, or a personal key)

Stack: Python 3.12, FastAPI, PostgreSQL 17, the official MCP Python SDK (`mcp` 2.4.1, `MCPServer`), one service
running the app, the connector and the photo-analysis queue. Hosted with Docker on my VPS behind Caddy.

| Folder | What |
|---|---|
| `app/stock.py` | items, quantities, free stock, allocations, projects, history + undo, search, build check |
| `app/mcp_server.py` | connector instructions and tools |
| `app/oauth.py` | OAuth authorization server (DB-backed), consent, personal keys |
| `app/vision.py`, `app/counting.py`, `app/intake.py`, `app/worker.py` | photo analysis, second look, OpenCV count, review |
| `app/web.py`, `app/web_intake.py`, `templates/`, `static/` | the web app |
| `deploy/` | install, deploy, secrets, backup, restore test, Caddy block |
| `docs/GUIDE.md` | one-page guide: photos that count well, backup, restore, update |

Tests run against a throwaway PostgreSQL in Docker: `docker compose -f docker-compose.test.yml up --build
--abort-on-container-exit --exit-code-from tests`. `deploy/deploy.ps1` runs them on the server before every deploy.

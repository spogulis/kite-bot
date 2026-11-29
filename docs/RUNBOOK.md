# Runbook

Live install: a clone on the home server, run with Docker Compose by its owner.

| Task | Command (user, on the server) |
|---|---|
| Update | `cd <clone> && git pull && docker compose up -d --build` |
| Logs | `docker compose logs --tail 200 kitebot` |
| Restart | `docker compose restart kitebot` |
| Tests (anywhere) | `.venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest` |
| Mini App tunnel on | `COMPOSE_PROFILES=webapp` and `TUNNEL_TOKEN` in `.env` |
| MCP on | `MCP_TOKEN` in `.env` (24+ chars), restart; give the same token to the chat app (its `mcp.json`) |
| HA sensors on | `HA_URL`, `HA_TOKEN` in `.env` (dedicated long-lived token) |
| Re-read rider history | admin `/backfill [months]` (up to 24, ~2 min per month) |
| Bump cloudflared | change the pinned tag in `compose.yaml`, `docker compose up -d` |

Backup: `data/` and `config.yaml`.

## Order of start

A chat app whose compose uses `kitebot-mcp` as an external network: start kite-bot first after a reboot or a
`docker compose down`, or that app won't start.

## Symptom → cause → fix

| Symptom | Cause | Fix |
|---|---|---|
| Digest late or missing spots | Open-Meteo rate limit | Requests are staggered; MET Norway fallback kicks in after ~10 min retries |
| No morning post | Nothing rideable and nobody rode yesterday | By design (`post_when_no_wind: true` to always post) |
| Mini App won't open | `webapp` profile off or tunnel token wrong | Check `docker compose ps`, cloudflared logs |
| Other public routes on the tunnel down | This compose (cloudflared) stopped | Start it |
| HA sensors vanish after HA restart | `/api/states` isn't persisted by HA | They return on the next push |
| Chat app can't start | `kitebot-mcp` network missing | Start kite-bot |

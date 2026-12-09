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
| LiveTrack on | `LIVETRACK_IMAP_HOST/USER/PASSWORD` in `.env` (dedicated mailbox, app password), restart; that address as a LiveTrack contact in Garmin Connect |
| Follow a LiveTrack by hand | admin `/livetrack <link>`; `/livetrack list` shows live ones, `/livetrack stop` ends them |
| A new rider wants to join | they send `/livetrack` to the bot and follow the steps (Garmin Connect contact + Auto Start); nothing to do on the server unless `livetrack_names` is set |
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
| Post comes minutes after the start | Garmin's invite mail is slow (seen ~3 min, also with Surfr), then the first track points | Normal; the bot checks mail every minute |
| LiveTrack never posts | Mailbox not set, wrong app password, invite from another sender, or it is in Spam (only the configured folder, INBOX, is read) | `docker compose logs kitebot \| grep -i livetrack`; check `LIVETRACK_SENDERS`; test with `/livetrack <link>` |
| Log: "needs an access code" | LiveTrack access code set in Garmin Connect | Remove the code |
| Post appears, map stays empty | Garmin changed its LiveTrack JSON | Logs show `poll failed`; update `livetrack.py` (docs/ASSUMPTIONS.md) |
| Kite session tracked but not posted, log "not within 2 km of a spot" | Spot missing or its pin far from the launch | Add/move the spot (`/addspot`, Mini App editor) or raise `livetrack_spot_km` |
| Non-kite activities posted | `livetrack_activities: []`, or Garmin's type contains the word | Set `livetrack_activities: [kite]`; check types with `docker compose exec kitebot python -m kitebot.livetrack inspect` |
| Kite session not posted, log "still no activity type after 30 rounds" | Garmin's reply has no type field the bot knows | Run the inspect command, add the field to `_TYPE_KEYS` in `livetrack.py`; meanwhile `livetrack_activities: []` |
| Map shows "Kļūda 404" | Telegram kept an old `app.js` (before the id fix), or the session file is missing from `data/livetrack/` | Since 2026-12-09 index.html adds `?v=<hash>` to app.js/app.css, so a deploy reloads them; close and reopen the Mini App |
| `inspect` fails with 403 `1008` | The activity has stopped; Garmin hides ended sessions' points | Run it while an activity is recording |
| Pin stopped moving mid-session | Watch out of Bluetooth range of the phone | Carry the phone; points resume when back in range |

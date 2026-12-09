# Architecture

Feature manual and configuration reference: [README.md](../README.md).

```mermaid
flowchart LR
  TG["Telegram<br/>long polling"]
  OM["Open-Meteo<br/>(MET Norway fallback)"]
  WOO["WOO Sports + Surfr<br/>leaderboards"]
  subgraph server[Home server  - compose, user-owned]
    BOT["bot.py → kitebot/handlers.py<br/>digest job, commands, wizard"]
    WEB["webapp.py<br/>Mini App (webapp_port, compose net only)"]
    MCP["mcp.py :8081<br/>network kitebot-mcp, bearer token"]
    CF["cloudflared<br/>(profile webapp, pinned tag)"]
    DATA[("data/<br/>spots, subscriptions, profiles,<br/>sessions.json, history.json")]
    CFG[("config.yaml (ro)")]
  end
  HA["Home Assistant<br/>POST /api/states"]
  CHAT["AI chat app<br/>(joins kitebot-mcp)"]
  MAIL["Bot's mailbox<br/>IMAP, Garmin invites"]
  GLT["livetrack.garmin.com<br/>undocumented JSON"]
  IPP["other services<br/>(other hostnames on the same tunnel)"]
  INTERNET((Internet / Telegram Mini App))

  TG <--> BOT
  BOT --> OM
  BOT -->|morning recap, backfill| WOO
  BOT <--> DATA
  CFG --> BOT
  BOT -->|every HA_PUSH_MINUTES| HA
  INTERNET --> CF --> WEB
  CF -.dashboard-managed route.-> IPP
  CHAT --> MCP
  BOT -->|every 60 s, livetrack.py| MAIL
  BOT -->|every LIVETRACK_POLL_S| GLT
```

## Code map

| File | Does |
|---|---|
| `kitebot/forecast.py` | Open-Meteo / MET Norway fetch, retries, staggering |
| `kitebot/checker.py`, `analysis.py` | rideable hours → windows, foil-only windows |
| `kitebot/routes.py` | `/marsruts` multi-spot day planner |
| `kitebot/messages.py` | Latvian texts, digest layout |
| `kitebot/handlers.py` | commands, buttons, admin, subscriptions |
| `kitebot/woo.py`, `surfr.py`, `history.py` | rider recap and history backfill |
| `kitebot/webapp.py`, `webapp_static/`, `digestmap.py` | Mini App, map digest |
| `kitebot/mcp.py` | read-only MCP tools |
| `kitebot/livetrack.py` | Garmin LiveTrack: IMAP watcher, Garmin poller, chat post + live pin, `data/livetrack/` |
| `kitebot/hapush.py` | Home Assistant sensors |
| `kitebot/config.py` | config.yaml + data state |

The cloudflared container in this compose is the **shared Cloudflare tunnel** for the home: its routes are managed
in the Cloudflare dashboard, and other services on the host may use it too. Stopping this compose takes
their public routes down too.

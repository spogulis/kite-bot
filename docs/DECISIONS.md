# Decisions

Newest first.

## 2026-11-28 · Read-only MCP server on its own Docker network
The tunnel never reaches it; chat apps join `kitebot-mcp` as external.

## 2026-11-10 · cloudflared image pinned
It is the internet-facing piece; it changes only when the tag is bumped.

## 2026-11-09 · Telegram Mini App served by the bot, reached only through the tunnel
No host port; cloudflared on the compose network.

## 2026-10 · Daily recap from WOO / Surfr leaderboards, ranked by jump height

## 2026-09-02 · Stagger spot requests
Open-Meteo rate-limited the digest.

## 2026-08-21 · Latvian UI, English command names; Open-Meteo, no API key
Model per spot (`gfs` matches Windguru). Treat forecasts as "worth watching", tune `min_wind` per spot.

## 2026-08-21 · Long polling, no open ports

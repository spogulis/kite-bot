# Assumptions

| Assumption | Relied on by | If it breaks |
|---|---|---|
| Open-Meteo stays free for non-commercial use, no key | forecasts | MET Norway fallback |
| WOO Sports and Surfr leaderboards keep their page/API shape | recap, history | Recap empty |
| Telegram Mini App needs a public https URL | Mini App | Tunnel required |
| The Cloudflare tunnel's routes are edited in the dashboard, not here | tunnel | Other services' public routes live there too |
| The chat app joins `kitebot-mcp` and holds `MCP_TOKEN` | MCP | 401 / no kite tools |
| `MCP_PROFILE_USER` (or first admin) has a `/profile` with kites and home | MCP answers | No kite sizes |
| Time zone in config matches the riders' local time | day windows, digest time | Wrong hours |

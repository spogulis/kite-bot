# Assumptions

| Assumption | Relied on by | If it breaks |
|---|---|---|
| Open-Meteo stays free for non-commercial use, no key | forecasts | MET Norway fallback |
| WOO Sports and Surfr leaderboards keep their page/API shape | recap, history | Recap empty |
| Telegram Mini App needs a public https URL | Mini App | Tunnel required |
| The Cloudflare tunnel's routes are edited in the dashboard, not here | tunnel | Other services' public routes live there too |
| The chat app joins `kitebot-mcp` and holds `MCP_TOKEN` | MCP | 401 / no kite tools |
| `MCP_PROFILE_USER` (or first admin) has a `/profile` with kites and home | MCP answers | No kite sizes |
| livetrack.garmin.com keeps `/api/v2/sessions/<id>` and `/api/sessions/<id>/track-points/common` with the share page's `csrf-token` meta | LiveTrack map, pin | Map stays empty; the button still works if the Mini App is off, otherwise post the Garmin link by hand |
| Once the activity stops, Garmin answers track points with 403 `1008 Access to session denied` (the share page says "session has ended") | LiveTrack poller, `inspect` | Treated as the end; `inspect` only works while the activity runs |
| Garmin's track-points call returns nothing without `begin`; the session's `end` is the link's expiry (start + 24 h), not the activity's end | LiveTrack poller | First fetch sends the session start; the session is called over by an `END` event or 3 h without points |
| Garmin names the activity only in each track point's `activityType`; a Fenix 7 Kiteboarding activity arrives as `OTHER` (seen 2026-12-09), so the spot check (`livetrack_spot_km`) is what keeps other "Other"-type activities out |
| Spot coordinates in `data/spots.yaml` are within ~2 km of where people actually launch | LiveTrack spot check | Kite sessions not posted; raise `livetrack_spot_km` or move the spot | `livetrack_activities` filter | Sessions are not posted; `python -m kitebot.livetrack inspect` shows the real fields; `livetrack_activities: []` as a stopgap |
| Telegram appends `tgWebAppData=…` to a Mini App URL's `#` part | map page `#/live/<id>` | The page reads only the id with a regex; other hash pages don't take parameters |
| Garmin sends LiveTrack invites from `noreply@garmin.com` with the share link in the body, sometimes minutes late (also for Connect IQ apps such as Surfr, which arrive as `OTHER`) | LiveTrack mail watcher | Set `LIVETRACK_SENDERS`, or use `/livetrack <link>` |
| A rider's Garmin display name is the same in every session | Live map: one colour and one row per person | Two names = two colours; same name for two people = merged row |
| Sender addresses can be forged | LiveTrack mail watcher | A forged mail can only point at a real Garmin session; `livetrack_names` limits it to known riders |
| Phone stays in Bluetooth range of the watch during a LiveTrack session | LiveTrack | No new points; the session is called over after 3 h without one |
| Time zone in config matches the riders' local time | day windows, digest time | Wrong hours |

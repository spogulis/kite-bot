# Decisions

Newest first.

## 2026-12-13 · Readiness line from life-signals, own DM only, only with wind
Health data is personal, so it goes only to chat ids listed in `readiness_chats`, never to groups, and as its own
message so the shared forecast text stays the same for every chat. Skipped on windless mornings (nothing to
decide). life-signals does the scoring; the bot only translates its reason codes to Latvian.

## 2026-12-09 · Mailbox read-only over the last 2 days instead of "unread, then mark read"
Opening the bot's mailbox by hand marked invites read and the bot skipped them. Now it searches
mail of the last 2 days by sender, fetches with BODY.PEEK, remembers UIDs in memory and relies on
known session ids, so nothing a person does in the mailbox matters.

## 2026-12-09 · Live map: one colour and one label per person
Several test sessions by one rider showed the same name many times. Colour comes from the Garmin
name, only the live session has a labelled marker, and the list has one row per person.

## 2026-12-09 · One shared live map for all riders; Telegram pin off by default
A page per session piled up (every test and every rider got its own). Riders want to see each
other, often at different spots, so the Mini App has one map: everyone live plus today's finished
tracks, with spot and rider buttons to zoom. The Telegram live-location pin duplicated the map and
added a chat message, so `livetrack_pin` defaults to false. Riders join only through Garmin Connect
(the bot's address as a LiveTrack contact); `/livetrack` explains it to anyone.

## 2026-12-09 · LiveTrack also needs the track near a configured spot (2 km)
`OTHER` alone would post yoga, strength or any uncommon sport. The bot already knows the kite
spots, so a session posts only once a track point is within `livetrack_spot_km` of one; the spot
name goes in the message. Supersedes the "near-a-spot check rejected" note below. Rejected: speed
or on-water heuristics (need coastline data or minutes of track), Garmin Connect's activity API
(needs the user's Garmin password).

## 2026-12-09 · Default activity filter is [kite, other]
A real Fenix 7 Kiteboarding session arrived with `activityType: OTHER`; LiveTrack has no kite
type. Accepting OTHER also lets other uncommon sports through, which is better than never posting
kite sessions. Rejected: a near-a-spot check (blocks first tests away from spots; may come later).

## 2026-12-09 · LiveTrack posts only kite activities, and nothing when the type is unknown
Garmin's Auto Start shares every activity. A run posted to the kite group is worse than a
missed kite session (that one still shows in the Mini App), so an unknown type is not posted.
`livetrack_activities: []` restores "post everything".

## 2026-12-09 · Garmin LiveTrack through the bot: invite mail + polling, map in the Mini App
The watch's own LiveTrack, so the native Kiteboarding profile is kept. Its only way out
is the invite mail, so the bot reads a dedicated mailbox over IMAP (stdlib, no webhook,
no new open port). Points come from the undocumented JSON the share page uses. The map
is a Mini App page polling every 10 s; the Garmin token never reaches the browser.
Rejected: a Connect IQ watch app (would replace the native activity profile; a data field
can only send in the background, every 5 min at most); Telegram's own live location from
the phone (not started from the watch); Server-Sent Events (polling is simpler through
the tunnel and Garmin is slower than 10 s anyway).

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

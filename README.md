# KiteBot 🪁

A self-hosted Telegram bot that watches the wind forecast for your kitesurf
spots and tells you when it's worth rigging up.

- **Daily digest** — posted every morning to every subscribed chat (your kite
  group, your own DM, a specific group topic). Each chat can filter which
  spots its digest covers (`/myspots`), so users who only care about some
  spots subscribe in a DM and pick theirs. The post lists only the spots
  with a rideable window today, with no title line. Mornings with nothing rideable
  skip the forecast: if anyone rode yesterday only their recap goes out,
  otherwise nothing does. Set `post_when_no_wind: true` to post the full
  digest anyway.
- **On demand** — anyone can tap the `/menu` buttons or type `/check`, in the
  group or in a DM.
- **Configurable spots** — added by sharing a Telegram location, managed with
  admin buttons (`/manage`: delete, toggle allowed wind directions) or by
  editing a file.
- **Latvian UI** — all chat texts are Latvian; wind directions are written out
  in words (e.g. "ziemeļrietumu vējš"). Command names stay English.
- **Free weather data** — [Open-Meteo](https://open-meteo.com), no API key needed.

## How "rideable" is decided

For each spot the bot scans the hourly forecast for the next `forecast_days`
days. An hour counts as rideable when all of these hold:

1. mean wind (10 m) is between the spot's `min_wind` and `max_wind`
   (in your configured `wind_unit` — m/s, knots, km/h or mph),
2. wind direction falls in one of the spot's `good_directions` sectors
   (empty = any direction),
3. the hour is between `day_start_hour` and `day_end_hour` local time.

At least `min_window_hours` consecutive rideable hours form a **window**, and
windows are what gets reported:

```
🪁 Daily kite digest · next 3 days

Podersdorf
✅ Sat 22.08 · 11:00–17:00 · 7–10 m/s (gusts 13) · NW

Rust
— nothing rideable
```

Wind too light for a spot's `min_wind` but at least `foil_min_wind` (4.5 m/s
by default) still makes a window, marked "tikai ar matraci" — rideable on a
foil kite (Flysurfer and the like), not on an inflatable.

## Setup

Requires Python 3.10+.

1. **Create the bot**: message [@BotFather](https://t.me/BotFather) in
   Telegram → `/newbot` → pick a name and username → copy the token.

2. **Install & configure**:

   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   cp .env.example .env                    # then paste your token into .env
   cp config.example.yaml config.yaml     # local settings, not tracked by git
   ```

3. **Set your spots**: edit `config.yaml` (schedule, thresholds, timezone) —
   it's local to each machine and never touched by `git pull`, so server-side
   edits survive updates. Spots live in `data/spots.yaml`, which is created with two
   example spots (Neusiedler See) on first run — replace them with your own,
   either in the file or later in-chat with `/addspot`.

4. **Try it without Telegram** (prints the digest to stdout):

   ```bash
   .venv/bin/python bot.py --dry-run
   ```

5. **Run the bot**:

   ```bash
   .venv/bin/python bot.py
   ```

6. **Hook up your group**: add the bot to the group, then type `/subscribe`
   there (you must be a group admin). For personal updates, DM the bot
   `/subscribe`. That's it — no chat ids to copy around, no privacy-mode
   changes needed.

## Commands

Work the same in groups and in private chats.

| Command | What it does |
| --- | --- |
| `/prognoze` | Forecast for all spots — a pure planning view |
| `/app` | Opens the Mini App (charts per spot) — needs the [Mini App](#mini-app-optional) setup |
| `/marsruts` | Day-route planner: a button wizard (day → wind preference: stronger/lighter/any → max total driving distance → dry-only or any rain) that keeps editing one message, then becomes the route. In a DM you can also share your location so the plan accounts for the drive from you (and clips today's windows to your arrival); the DM result has a "📤 Nosūtīt grupai" button |
| `/home`, `/quiver 12 9 7`, `/weight 85`, `/profile` | Personal profile: saved home location (offered as a "🏠 No manām mājām" button in the route wizard), kite sizes and weight — with quiver+weight set, routes recommend which kites to take (size ≈ 2.2 × kg / kn) |
| `/menu` (or `/start`) | Buttons: check all spots or a single one with one tap |
| `/check [spot]` | Forecast check as a text command |
| `/spots` | List configured spots and their settings |
| `/addspot Name` | Add a spot the easy way: after sending this, share a location (📎 → Location); the bot then shows direction-toggle buttons |
| `/addspot "Name" lat lon [min=6] [max=20] [dirs=290-20,110-170] [cell=land\|sea\|nearest]` | Full form for power users (min/max in your `wind_unit`) |
| `/manage` | Admin buttons per spot: 🧭 toggle allowed wind directions, 🗑 delete (with confirmation) |
| `/delspot <name>` | Remove a spot as a text command |
| `/testdigest` | Preview today's daily digest in this chat, incl. whether it would actually be sent (admins) |
| `/woorider <name>` | Search WOO Sports for a rider and add them via buttons (admins) |
| `/records` | The crew's jump-record leaderboard (open to everyone) |
| `/riders` | Manage tracked riders: records per rider, 🔗 merge WOO+Surfr, 🗑 delete (admins) |
| `/subscribe` / `/unsubscribe` | Enable/disable the daily digest in the current chat (works inside forum topics too) |
| `/myspots` | Toggle buttons: which spots this chat's daily digest covers (none selected = all) |
| `/livetrack` | Anyone: how to get onto the Live map with a Garmin watch, plus the map button. Admins: `/livetrack <link>` follows a link, `list` shows live sessions, `stop` ends them (see [LiveTrack](#livetrack-optional)) |
| `/id` | Show chat id, user id and subscription status |
| `/help` | Command overview |

**Location-based adding in groups**: Telegram's privacy mode hides non-command
messages (including shared locations) from bots in groups. Either do the
`/addspot Name` + location flow in a DM with the bot, or make the bot a group
admin so it can see the location message.

**Who may do what:**

- Forecast commands (`/check`, `/menu`, `/spots`, `/records`) — everyone.
- Managing a chat's daily digest (`/subscribe`, `/myspots`, `/unsubscribe`) —
  in a **private chat**, always the person themselves (it only affects their
  own DM); in a **group**, only group admins.
- Adding spots and tuning their wind directions — **any member, inside the
  group** (the group is the trust boundary); in private chats only admins
  (see below).
- Deleting spots and managing riders/records — users listed in
  `admin_user_ids` anywhere, and group admins within their group. In private
  chats this is open **only while `admin_user_ids` is empty** (the
  bootstrap default so you can set things up before knowing your user id).

⚠️ **Set `admin_user_ids` before inviting others**: with it empty, *any*
Telegram user who discovers the bot can DM it and edit your spots and riders.
Get your id with `/id`, put it in config.yaml (`admin_user_ids: [12345678]`),
restart — friends keep their personal DM digests, but editing is locked down.

## Configuration reference

`config.yaml` (restart after editing):

| Key | Default | Meaning |
| --- | --- | --- |
| `timezone` | `Europe/Riga` | Timezone for the daily post schedule |
| `wind_unit` | `ms` | Unit for thresholds, messages and forecasts: `kn`, `ms`, `kmh`, `mph` |
| `daily_post_time` | `"07:00"` | When the digest is posted |
| `daily_greeting` | `""` | Optional first line of the daily post, e.g. `"Labrīt, kaiteri!"`; none by default |
| `forecast_days` | `3` | Days ahead to scan (1–7) |
| `digest_map` | `false` | Send the morning digest as a [map picture](#map-digest) with the text in its caption |
| `post_when_no_wind` | `false` | `false` = when nothing is rideable today, send only yesterday's rider recap — or nothing if nobody rode; `true` = post the full digest anyway |
| `min_window_hours` | `2` | Minimum consecutive rideable hours |
| `foil_min_wind` | per unit (4.5 m/s / 9 kn) | Lowest wind a foil kite (Flysurfer and the like) rides. Hours from here up to a spot's `min_wind` (and regular hours too scattered for a window) form extra windows marked "tikai ar matraci"; they count as wind for the digest and the forecast log, but not for `/route`. `0` disables |
| `wind_band` | per unit (3 m/s / 6 kn) | Max wind spread reported as one line; bigger changes split the day into separate lines (different kite sizes). `0` disables |
| `default_model` | `best_match` | Weather model: `best`, `gfs` (Windguru's GFS 13 km table), `icon`, `ecmwf`, `harmonie` (2 km, ~ Windguru's HARM-DK column; northern/central Europe, best for 1–2 days ahead); per-spot override via `model=` |
| `default_cell` | `land` | Forecast grid cell for newly added spots: `sea` reads the wind over the water — set it if your spots are coastal (the example config does); `land` suits small lakes/lagoons |
| `day_start_hour` / `day_end_hour` | `8` / `20` | Daylight window (spot-local time) |
| `admin_user_ids` | `[]` | Who may change spots/subscriptions (see above) |
| `webapp_port` | `0` | Port of the [Mini App](#mini-app-optional) server inside the bot; `0` = off |
| `webapp_host` | `0.0.0.0` | Address it binds to (inside the container) |
| `webapp_url` | `""` | Public `https://` address of the Mini App (the tunnel hostname) |
| `webapp_short_name` | `""` | BotFather `/newapp` short name, for `t.me/<bot>/<name>` buttons in groups |

`data/spots.yaml` — one entry per spot: `name`, `lat`, `lon`, `min_wind`,
`max_wind` (in your `wind_unit`; legacy `min_knots`/`max_knots` fields are
read as knots and converted), `good_directions` (list of `[from, to]` sectors in degrees,
wind-FROM, may wrap through north like `[290, 20]`), `cell_selection`
(`land`/`sea`/`nearest` — try `sea` for coastal spots).

Wind directions are where the wind blows *from*: `0` = N, `90` = E, `180` = S,
`270` = W. A typical safe setup allows onshore/side-shore sectors and excludes
offshore.

**Sectors narrower than an octant survive the buttons.** The `/manage` 🧭
toggles work in 45° octants, but a spot may need a tighter bound — a
north-facing beach that allows west should often stop at `[265, 292.5]`,
because the octant's lower edge of 247.5° is already side-offshore and would
drift a rider away from shore. Hand-edit `good_directions` to that and the
toggles keep it: editing another direction no longer widens it back, and the
button shows `Rietumi 265°–292°` so the narrowing is visible. Switching that
direction off and on again is treated as a deliberate reset and restores the
full octant.

⚠️ `cell_selection: sea` picks the nearest *water* grid cell, which on a coarse
model can be far offshore — with `gfs` it lands 12 km out for some Gulf of Riga
spots, reading ~1 m/s too strong and turning a marginal day into a false
window. Compare against `nearest` when a spot's forecast disagrees with
Windguru.

## Rider recap (WOO Sports & Surfr)

The daily digest can include a "Vakardienas varoņi" section with yesterday's
best jump for tracked riders, plus distance ridden (WOO only) and longest jump
(Surfr only — its leaderboards are all per-jump bests and it publishes no
session totals), pulled from the WOO Sports and Surfr public leaderboards (the
same unofficial APIs their leaderboard
sites use — best-effort: if a provider changes or blocks its API, its riders
silently drop out of the section and the forecast still posts). On a
windless morning the recap goes out on its own — no greeting, no empty
forecast — so a session the forecast missed is never swallowed.

When someone rode at one of your spots where that morning's digest showed no
window, a "🙈 Vakar prognoze kļūdījās" section above the riders lists those
spots. The daily job records each morning's per-spot verdict in
`data/forecast_log.json` (last 7 days) for this. Only a session the app places
at one of your spots counts: riders abroad, or whose app names no spot, never
count, and the first morning after an upgrade has nothing recorded yet.
App spot names are matched by whole words, so WOO's "Engures Mols" is your
"Engure" but a short name abroad like "Sal" is not "Salacgrīva".

Each rider gets their own line, with an empty line between riders. Each metric
is marked with an icon instead of a word, always in this order:

```
🏄 Alfa — ⬆️ 11,7 m · ↔️ 30,0 m · 🛣️ 22,1 km · 🪁 12m Duotone Rebel SLS · 📍 Engures Mols

🏄 Beta — ⬆️ 3,4 m · ↔️ 35,0 m · 📍 Ria de Alvor (PT)
```

⬆️ jump height · ↔️ jump distance · 🛣️ distance ridden · 🪁 kite · 📍 spot. A
rider shows only what their app reports, so Surfr-only riders have no 🛣️ and
WOO-only riders have no ↔️.

🪁 and 📍 describe the day's best jump, spelled the way the app has them (so
the spot may read "Engures Mols" where your list says "Engure"). The kite
comes from WOO only — Surfr's public API names the board type but not the
kite — and a rider who logged no jump on WOO has neither.

A spot that is **not** one of your configured ones also shows its country — a
rider on holiday. Without it a line like the second one above looks like a
broken forecast: someone logged a session on a morning the digest said no
spot had wind. Only Surfr reports countries. Riders are ranked by jump
height, highest first; anyone whose app logged no jump is listed last.

Admins add riders with `/woorider <name>` (WOO, searches the last 30 days) or
`/surfrider <name>` (Surfr, searches this week then this month) and pick from
button choices; `/riders` lists and removes them, and its 🔗 button merges two
entries that are the same person on both apps — merged riders get one recap
line with the best value per metric (both jump readings shown when the apps
disagree by ≥0.3 m) and a single record. The bot stores each rider's
best jump in `data/riders.json` (seeded from the search window's best at add
time — correct it with `/setrecord <name> <m>`) and celebrates new records in
the digest with the delta. Riders appear only if their sessions are publicly
visible on the respective leaderboards.

## Running 24/7

The bot must run on some always-on machine (home server, Raspberry Pi, small
VPS). With Docker:

```bash
docker compose up -d --build
```

Config stays in `./config.yaml`, mutable state (spots, subscriptions) in
`./data/`. Without Docker, any process manager works (`systemd`, `launchd`,
`tmux` for testing) — the bot is a single long-running process, no open ports
needed (it uses Telegram long-polling).

## Home Assistant (optional)

With `HA_URL` and `HA_TOKEN` in `.env` the bot runs the `/check` forecast every
`HA_PUSH_MINUTES` (default 30, minimum 5) and writes it to Home Assistant:

| Entity | State | Main attributes |
|---|---|---|
| `sensor.kite_<spot>` | wind now, in `wind_unit` | `gusts`, `direction`, `direction_deg`, `verdict` (`now` / `today` / `foil` / `later` / `none`), `rideable_now`, `next_window`, `windows_today`, `windows` |
| `sensor.kite_spots` | spots rideable today | `rideable_today`, `verdicts`, `entities` |

`<spot>` is the spot name folded to ASCII (`Mērsrags (ezers)` → `mersrags_ezers`).
States go through `POST /api/states`, which HA does not keep across its own
restarts; they come back on the next push. A failed push is logged and never
stops the bot. Make a dedicated token in HA (profile → Security → Long-lived
access tokens) rather than reusing another service's.

## Mini App (optional)

A Telegram Mini App — a web page that opens inside Telegram — puts the bot's
planning features on three tabs:

- **Prognoze**: every spot for a day with its rideable hours as a strip, and
  per spot an hour-by-hour chart (wind, gusts, the spot's minimum, the
  rideable window shaded, wind direction against the spot's sectors) with the
  rider's kite pick. Day tabs and a "Bez lietus" filter.
- **Maršruts**: the `/marsruts` planner on one screen — day, wind preference,
  drive limit, dry-only and "from home" as controls, the route recomputed on
  every change, and "📤 Nosūtīt grupai" posting it to the subscribed groups
  you are in (once a minute at most).
- **Braucēji**: the record table, a progress chart of every rider's best jump
  per session (riders can be switched on and off to compare), and the latest
  logged sessions. The chart reads `data/sessions.json`, which the morning job
  fills from the first run of this version, and `data/history.json`: each
  rider's best jump per month for the year before, read back from the WOO and
  Surfr leaderboards. That backfill runs once by itself a minute after the
  first start (it takes ~2 minutes per month, in the background); admins can
  rerun it with `/backfill [months]` (up to 24).
- **Profils**: kites, weight and home location (from the phone, Telegram 8.0+)
  as a form, plus the wind range each of your kites gets picked for.
- **Spot editor** (from a spot's "🧭 Virzieni kartē"): the spot on an
  OpenStreetMap map with its allowed wind sectors drawn as a compass on top.
  Users in `admin_user_ids` tap a direction to switch it, drag the orange
  handles to narrow a sector to any 5° step, set the wind range and forecast
  cell, move or delete the spot, and add new spots by tapping the map
  ("➕ Jauns spots" on the overview). Everyone else sees it read-only. The map
  library (Leaflet) loads from unpkg with a pinned integrity hash; the tiles
  come from openstreetmap.org.

The daily digest, the rider recap and records stay chat messages.

### Map digest

With `digest_map: true` the 07:00 post becomes a picture: the spots on a map
of the coast — only those with wind today — each with one row per rideable
period (its hours and wind range; a day whose wind changes gets several rows),
coloured by wind strength from green (<6 m/s) to violet (14+ m/s) with the
ranges in a legend. The usual text rides along in the photo's
caption as a collapsed quote, so nothing is lost; when it is longer than a
caption allows, it follows as a normal message. Windless mornings stay text.
`/testdigest` sends the map too, so you can check it any time.

The coastline is bundled (`kitebot/assets/baltic_land.json`: Natural Earth
1:10m land, public domain, cut to the eastern Baltic). Spots outside it get no
map and the digest goes out as text, exactly as before. Docker images include
the DejaVu font for the labels.

It runs inside the bot process — no second service writes `data/` — and is
published through a **Cloudflare Tunnel**, so nothing is opened on the router
or the host: `cloudflared` dials out to Cloudflare, and the compose file maps
no ports.

Setup:

1. **Cloudflare**: add a domain you own to Cloudflare (free plan). In Zero
   Trust → Networks → Tunnels, create a tunnel (type *cloudflared*), copy its
   token, then add a *public hostname* — e.g. `kite.example.com` — pointing to
   service `HTTP` · `kitebot:8080`.
2. **`.env`**: `TUNNEL_TOKEN=<that token>` and `COMPOSE_PROFILES=webapp`
   (the profile starts the `cloudflared` service; without it nothing changes).
3. **BotFather**: `/newapp` → pick the bot → title, description, photo → web
   app URL `https://kite.example.com` → a short name such as `prognoze`. The
   short name gives the link `t.me/<bot>/prognoze`, which is how a Mini App
   opens from a group (Telegram allows web-app buttons in private chats only).
4. **`config.yaml`**:

   ```yaml
   webapp_port: 8080
   webapp_url: "https://kite.example.com"
   webapp_short_name: "prognoze"
   ```

5. `docker compose up -d --build`, then `https://kite.example.com/healthz`
   should answer `ok`.

Then the daily digest carries a "📊 Atvērt prognozi" button, `/app` replies
with one, and in private chats the menu button next to the message box opens
the app.

**Who can open it**: users in `admin_user_ids`, anyone whose private chat is
subscribed, and members of subscribed groups (asked of Telegram and cached for
an hour). Every API call carries Telegram's signed `initData`, checked against
the bot token (HMAC-SHA256) and refused when older than 24 h, so the address
alone gives nothing away. Forecasts are fetched at most once per 10 minutes
however many people look.

## LiveTrack (optional)

Shows a rider's Garmin LiveTrack in the chat and on a live map in the Mini App.

How it works:

1. The watch (Fenix, Forerunner, …) starts LiveTrack with the activity. Turn on
   **Auto Start** in Garmin Connect → LiveTrack. Garmin Connect on the phone
   sends the invite mail, with a link like
   `https://livetrack.garmin.com/session/<id>/token/<token>`.
2. The bot reads that mailbox over IMAP every minute (`LIVETRACK_IMAP_*` in
   `.env`): mail of the last 2 days from `LIVETRACK_SENDERS`
   (`noreply@garmin.com` by default), read or unread, without marking or moving
   anything, so opening the mailbox yourself changes nothing. Sessions it already
   knows are skipped. Garmin's mail can arrive a few minutes after the start.
   An admin can also send `/livetrack <link>` to the bot.
3. Every `LIVETRACK_POLL_S` seconds (20) the bot asks Garmin for new track
   points and stores them in `data/livetrack/<id>.json`.
4. Once the session passes the activity and spot checks (below) it posts
   "📍 <name> ir uz ūdens · <spot>" with a **🗺 Dzīvā karte** button to
   `livetrack_chats` (default: every subscribed group chat).
   `livetrack_pin: true` also adds a moving Telegram live-location pin (off by
   default: the map has it).
5. When Garmin ends the session (end time passed, `END` event, or no point for
   3 h) the pin stops and the message becomes a summary: distance, time, top
   speed. The map stays in the Mini App (Braucēji → LiveTrack braucieni).

**Live karte** (Mini App, Braucēji → Live karte, or `/livetrack`): one map
with every rider live now and today's finished tracks. Each person keeps one
colour (from their Garmin name); only a live session has a marker with the
first name, finished ones are thin dashed lines in the same colour. Below it,
spot buttons (when riders are at more than one spot) and one row per person
(speed, distance, last update) that zoom to them. A rider's chat button opens the same map
zoomed to that rider (`#/live/<id>`, from groups `?startapp=live_<id>`). The
page asks for new points every 10 s. Sessions the filters dropped never appear.
Without the Mini App the button opens Garmin's own LiveTrack page.

**Riders join by themselves**: `/livetrack` (anyone) shows the steps and the
bot's address. Each rider adds that address as a LiveTrack contact in Garmin
Connect and turns on Auto Start; nothing changes on the server. Only set
`livetrack_names` if you want to limit it to named riders.

Setup:

- Make a mailbox only for the bot (e.g. a new Gmail account with an app
  password). Put it in `.env` and restart.
- In Garmin Connect → LiveTrack, add that address as a contact and turn on Auto
  Start for the activity. **Don't** set a LiveTrack access code: the bot cannot
  open protected links.
- Optional: `livetrack_names: ["Your Garmin name"]` in `config.yaml`, so only
  your sessions are posted even if someone else's invite reaches the mailbox.
- Auto Start sends LiveTrack for **every** activity. Only sessions whose Garmin
  activity type contains a word from `livetrack_activities` (default
  `[kite, other]`) are posted; others are dropped. LiveTrack has no kite type:
  a Fenix Kiteboarding activity arrives as `OTHER`, running as `RUNNING` and so on.
  Because `OTHER` covers many sports, a session is also posted only once its track
  comes within `livetrack_spot_km` (2 km) of a spot in `data/spots.yaml`; the post
  names that spot. Until then it is tracked quietly. `livetrack_spot_km: 0` posts
  anywhere (use it to test at home). If Garmin names no type
  for a session, it is not posted either (log warning). `livetrack_activities: []`
  posts everything.
- To try it privately first: `livetrack_chats: [<your user id from /id>]`, then
  restart. Everything then goes only to your private chat with the bot.
- `docker compose exec kitebot python -m kitebot.livetrack inspect` prints
  Garmin's raw reply for the newest session (which fields it really sends).

Limits:

- Points arrive only as often as Garmin uploads them, about every 30–60 s.
- The watch must be in Bluetooth range of the phone. A phone left on the beach
  means no points.
- The LiveTrack API is undocumented (docs/ASSUMPTIONS.md). If it changes, the
  map stays empty, but the button still opens Garmin's own page.

## Readiness (optional, needs life-signals)

On mornings with wind, the chats in `readiness_chats` (meant for your own DM with the bot) get one more short
message after the forecast: 🟢 go / 🟡 easier / 🔴 rest, with the reason (HRV, resting HR, sleep, yesterday's hard
training, signs of illness), from the life-signals app on the same server (`GET /api/readiness`).

- `.env`: `LIFE_SIGNALS_URL=http://life-signals:8110` and `LIFE_SIGNALS_TOKEN` (made by life-signals'
  `deploy/connect-kitebot.sh`).
- `config.yaml`: `readiness_chats: [<your id from /id>]`.
- `compose.yaml` joins the `life-signals_default` network; without life-signals, remove `signals` there.
- `/testdigest` in that chat shows the line it would send. Group chats never get it. If life-signals is down or
  has no data from last night, nothing is sent and the forecast goes out as usual.

## MCP (optional)

An [MCP](https://modelcontextprotocol.io) server lets an AI chat app answer
kitesurfing questions from the bot's own forecast and rules. Read-only tools:

| Tool | Gives |
|---|---|
| `kite_forecast` | one day's rideable windows per spot (wind, gusts, direction, rain, kite size) and the hourly wind; `spot` narrows it |
| `kite_route` | where to ride that day, as `/marsruts` plans it (`prefer`, `max_km`, `dry`, `from_home`) |
| `kite_spots` | spots and their settings, forecast range, the rider's kites and the wind each is for |
| `kite_riders` | jump records and the last week of logged sessions |

Set `MCP_TOKEN` in `.env` (24+ random characters, e.g. `openssl rand -hex 24`)
and restart. It listens on `:8081` (`MCP_PORT`), separate from the Mini App, on
the `kitebot-mcp` Docker network only — the tunnel never reaches it. A chat app
in another compose project joins that network as `external` and uses
`http://kitebot:8081/mcp` with `Authorization: Bearer <MCP_TOKEN>` (Streamable
HTTP, stateless JSON). Kite sizes and home come from the `/profile` of
`MCP_PROFILE_USER` (a Telegram user id), default the first `admin_user_ids`
entry.

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

## Accuracy notes

Open-Meteo serves model forecasts for the 10 m mean wind of a grid cell. The
model is configurable: `default_model` in config.yaml, or per spot via
`/addspot Name model=gfs` — `gfs` is the model Windguru's primary forecast
runs on, so use it if you calibrate against Windguru; `best` is Open-Meteo's
regional blend; `icon` and `ecmwf` are also available. Local effects —
thermal winds, lake/sea breezes, venturi — are not fully captured, so treat
the digest as a "worth watching" signal rather than gospel, and tune
`min_wind` per spot against what you actually experience.

Fetching is resilient: quick retries for interactive commands, up to ~10
minutes of retries for the scheduled morning digest, and
[MET Norway](https://api.met.no/) as an independent fallback provider if
Open-Meteo stays down. Weather data by
[Open-Meteo.com](https://open-meteo.com/) (free for non-commercial use,
CC BY 4.0) and MET Norway (NLOD/CC BY 4.0).

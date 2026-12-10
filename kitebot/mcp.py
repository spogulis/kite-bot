"""MCP server: the forecast, route planner, spots and riders as read-only
tools for an AI chat app (Bonsai Chat, Claude Code, anything that speaks MCP
over Streamable HTTP).

Off unless MCP_TOKEN is set in .env. It listens on its own port (MCP_PORT,
default 8081), apart from the Mini App, so the Cloudflare Tunnel that serves
the Mini App never reaches it; compose puts it on the `kitebot-mcp` network
only. Every request needs `Authorization: Bearer <MCP_TOKEN>`.

Stateless JSON: each POST is one JSON-RPC message (or a batch) answered with
plain JSON, no sessions and no event stream. Nothing here writes data/.
Personal numbers (kite quiver, weight, home for routes) come from the
profile of MCP_PROFILE_USER, default the first admin_user_ids entry.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiohttp import web

from . import config, webapp
from .config import UNIT_LABELS

log = logging.getLogger(__name__)

RUNNER_KEY = "mcp_runner"
DEFAULT_PORT = 8081
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
DIR_ABBR = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

INSTRUCTIONS = (
    "Kitesurfing forecast for the user's own spots, with the same rules the user's kite bot uses: "
    "an hour is rideable when the mean wind is within the spot's range, from one of its good "
    "directions and in daylight riding hours; 'foil only' means too light for a tube kite but "
    "enough for a foil kite. Directions are where the wind blows FROM. Days are 0 = today. "
    "Kite sizes are picked from the user's quiver and weight.")

DAY_PROP = {"type": "integer", "minimum": 0, "description": "0 = today, 1 = tomorrow, ..."}
TOOLS = [
    {"name": "kite_forecast",
     "description": "Wind forecast for the kite spots on one day: rideable windows (time, wind, "
                    "gusts, direction, rain, kite size) and the hourly wind.",
     "inputSchema": {"type": "object", "properties": {
         "day": DAY_PROP,
         "spot": {"type": "string", "description": "Part of a spot name; empty = all spots"}}}},
    {"name": "kite_route",
     "description": "Where to ride on a day: the best spot, or a route through several spots "
                    "when moving pays off, with driving distances.",
     "inputSchema": {"type": "object", "properties": {
         "day": DAY_PROP,
         "prefer": {"type": "string", "enum": ["any", "strong", "light"],
                    "description": "Prefer stronger or lighter wind"},
         "max_km": {"type": "integer", "enum": [50, 100, 200, 0],
                    "description": "Max total driving, 0 = no limit (default 100)"},
         "dry": {"type": "boolean", "description": "Only windows without rain"},
         "from_home": {"type": "boolean", "description": "Count the drive from the user's home"}}}},
    {"name": "kite_spots",
     "description": "The kite spots and their settings (wind range, good directions, location), "
                    "the forecast range, and the user's kites with the wind each one is for.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "kite_riders",
     "description": "The crew's jump records (WOO / Surfr) and their sessions of the last week.",
     "inputSchema": {"type": "object", "properties": {}}},
]
ANNOTATIONS = {"readOnlyHint": True, "openWorldHint": False}


class ToolError(Exception):
    pass


# --- text ------------------------------------------------------------------------

def _d(deg: float) -> str:
    return f"{DIR_ABBR[int(deg / 45 + 0.5) % 8]} {round(deg) % 360}°"


def _n(value) -> str:
    return f"{round(float(value), 1):g}"


def merge_sectors(sectors: list) -> list:
    """Touching sectors as one (the bot stores them as toggled 45° slices)."""
    merged: list = []
    for lo, hi in sorted([float(lo) % 360, float(hi) % 360] for lo, hi in sectors):
        if merged and merged[-1][1] == lo:
            merged[-1][1] = hi
        else:
            merged.append([lo, hi])
    if len(merged) > 1 and merged[-1][1] == merged[0][0]:  # joins across north
        merged[0][0] = merged.pop()[0]
    return merged


def _sectors(sectors: list) -> str:
    merged = merge_sectors(sectors)
    if len(merged) == 1 and merged[0][0] == merged[0][1]:
        return "any direction"
    return ", ".join(f"{_n(lo)}–{_n(hi)}°" for lo, hi in merged) or "any direction"


def _day_name(offset: int, now: datetime) -> str:
    day = (now + timedelta(days=offset)).date()
    rel = {0: "today", 1: "tomorrow"}.get(offset)
    return f"{WEEKDAYS[day.weekday()]} {day.isoformat()}" + (f" ({rel})" if rel else "")


def _window_line(w: dict, unit: str) -> str:
    parts = [f"{w['start']}–{w['end']}", f"{_n(w['min'])}–{_n(w['max'])} {unit}",
             f"gusts {_n(w['gust'])}", f"from {_d(w['dir'])}"]
    parts.append(f"rain {_n(w['rain'])} mm" if w["rain"] else "dry")
    if w["foil"]:
        parts.append("FOIL KITE ONLY")
    elif w.get("kite") is not None:
        parts.append(f"kite {w['kite']:g} m²")
    return "- " + ", ".join(parts)


def forecast_text(payload: dict, now: datetime, last_day: int, spot_filter: str = "") -> str:
    unit = payload["unit"]
    head = (f"Kite forecast for {_day_name(payload['day'], now)}; days 0–{last_day} available. "
            f"Wind in {unit}, riding hours {payload['day_start']:02d}–{payload['day_end']:02d}, "
            f"forecast fetched {payload['updated']}.")
    if payload["now_h"] is not None:
        head += f" Now {now:%H:%M}; hours marked 'past' are over."
    out = [head]
    for s in payload["spots"]:
        if spot_filter and spot_filter not in s["name"].lower():
            continue
        line = (f"\n## {s['name']} — rideable {_n(s['min_wind'])}–{_n(s['max_wind'])} {unit}"
                + (f" (foil kite from {_n(s['foil_min'])})" if s["foil_min"] else "")
                + f", good directions {_sectors(s['sectors'])}, model {s['model']}")
        out.append(line)
        if s["error"]:
            out.append("Forecast could not be fetched for this spot.")
            continue
        out.extend(_window_line(w, unit) for w in s["windows"])
        if not s["windows"]:
            out.append("No rideable window.")
        for note in s["notes"]:
            why = "the wind turns off-sector" if note["kind"] == "sector" else "it gets too strong"
            out.append(f"(window ends at {note['h']:02d}:00 because {why}: {_d(note['dir'])})")
        hours = []
        for h in s["hours"]:
            cell = f"{h['h']:02d} {_n(h['speed'])}/{_n(h['gust'])} {DIR_ABBR[int(h['dir'] / 45 + 0.5) % 8]}"
            if not h["in_sector"]:
                cell += " off-sector"
            if h["rain"]:
                cell += f" rain {_n(h['rain'])}"
            if h["past"]:
                cell += " past"
            hours.append(cell)
        if hours:
            out.append("Hourly (h mean/gust dir): " + " · ".join(hours))
    if len(out) == 1:
        raise ToolError("No spot matches that name.")
    return "\n".join(out)


def route_text(payload: dict, unit: str, day_name: str, from_home: bool, has_home: bool) -> str:
    note = " (home not set, so without the drive from home)" if from_home and not has_home else ""
    kind = payload["kind"]
    if kind == "none":
        return f"{day_name}: no rideable wind at any spot{note}."
    if kind == "route":
        lines = [f"{day_name}: route through {len(payload['legs'])} spots, about "
                 f"{_n(payload['total_h'])} h on the water, {payload['drive_km']} km driving{note}."]
        for leg in payload["legs"]:
            drive = (f" after {leg['travel_km']} km / {leg['travel_min']} min drive"
                     if leg["travel_km"] else "")
            kite = f", kite {leg['kite']:g} m²" if leg["kite"] is not None else ""
            rain = f", rain {_n(leg['rain'])} mm" if leg["rain"] else ""
            lines.append(f"- {leg['spot']}{drive}: {leg['start']}–{leg['end']}, "
                         f"{_n(leg['min'])}–{_n(leg['max'])} {unit}, gusts {_n(leg['gust'])}, "
                         f"from {DIR_ABBR[webapp.DIR_ABBR_LV.index(leg['dir_lv'])]}{kite}{rain}")
        if payload["kites"]:
            lines.append("Kites to take: " + ", ".join(f"{k:g} m²" for k in payload["kites"]))
        return "\n".join(lines)
    drive = f", {payload['drive_km']} km from home" if payload["drive_km"] is not None else ""
    if payload["within"]:
        head = (f"{day_name}: moving around doesn't pay off; best is to stay at "
                f"{payload['spot']} (~{_n(payload['hours'])} h on the water{drive}){note}.")
    else:
        head = (f"{day_name}: no rideable wind within {payload['km']} km; nearest spot with "
                f"wind is {payload['spot']} (~{_n(payload['hours'])} h{drive}).")
    return "\n".join([head] + [_window_line(w, unit) for w in payload["windows"]])


def spots_text(spots: list, settings, profile: dict) -> str:
    unit = UNIT_LABELS.get(settings.wind_unit, settings.wind_unit)
    foil = config.effective_foil_min(settings)
    out = [f"Wind unit {unit}. Forecast covers today + {settings.forecast_days - 1} days, riding "
           f"hours {settings.day_start_hour:02d}–{settings.day_end_hour:02d}, a window needs "
           f"{settings.min_window_hours}+ rideable hours in a row."
           + (f" Foil kites ride from {_n(foil)} {unit}." if foil else "")]
    for s in spots:
        out.append(f"- {s.name}: {_n(s.min_wind)}–{_n(s.max_wind)} {unit}, good directions "
                   f"{_sectors(s.good_directions)}, at {s.lat:.4f}, {s.lon:.4f}")
    table = webapp.kite_table(profile, settings.wind_unit)
    if table:
        out.append(f"User's kites (weight {_n(profile['weight_kg'])} kg):")
        for k in table:
            lo, hi = k["lo"], k["hi"]
            span = (f"{_n(lo)}–{_n(hi)}" if lo is not None and hi is not None
                    else f"from {_n(lo)}" if lo is not None
                    else f"up to {_n(hi)}" if hi is not None else "any wind")
            out.append(f"- {k['size']:g} m²: {span} {unit}")
    else:
        out.append("The user's kites and weight are not set (/quiver, /weight in the kite bot).")
    out.append("Home location for routes: " + ("set" if webapp._home(profile) else "not set"))
    return "\n".join(out)


def riders_text(payload: dict, sessions: dict, days: int = 7) -> str:
    if not payload["riders"]:
        return "No riders are tracked."
    out = ["Jump records:"]
    for r in payload["riders"]:
        out.append(f"- {r['name']}: {_n(r['record'])} m, {r['sessions']} logged sessions"
                   + (" (record set on the latest day)" if r["new_record"] else ""))
    recent = sorted(sessions)[-days:]
    if recent:
        out.append(f"Sessions on the last {len(recent)} logged days:")
    for day in recent:
        for e in sorted(sessions[day], key=lambda e: -(e.get("height_m") or 0)):
            bits = [f"jump {_n(e['height_m'])} m" if e.get("height_m") else "",
                    f"jump distance {_n(e['jump_distance_m'])} m" if e.get("jump_distance_m") else "",
                    f"{_n(e['distance_km'])} km" if e.get("distance_km") else "",
                    f"top speed {e['speed_kmh']:.0f} km/h" if e.get("speed_kmh") else "",
                    f"kite {e['kite']}" if e.get("kite") else "",
                    f"at {e['spot']}" if e.get("spot") else ""]
            out.append(f"- {day} {e.get('name')}: " + ", ".join(b for b in bits if b))
    return "\n".join(out)


# --- tools -----------------------------------------------------------------------

def _profile(settings) -> dict:
    raw = os.environ.get("MCP_PROFILE_USER", "").strip()
    try:
        user = int(raw) if raw else (settings.admin_user_ids[0] if settings.admin_user_ids else None)
    except ValueError:
        user = None
    return config.get_profile(user) if user is not None else {}


def _day(args: dict, settings) -> int:
    try:
        day = int(args.get("day", 0) or 0)
    except (TypeError, ValueError):
        raise ToolError("day must be a whole number") from None
    if not 0 <= day < settings.forecast_days:
        raise ToolError(f"day must be 0–{settings.forecast_days - 1} (the forecast range)")
    return day


async def call_tool(name: str, args: dict, cache, settings_loader=None, spots_loader=None) -> str:
    settings = (settings_loader or config.load_settings)()
    spots = (spots_loader or config.load_spots)(settings)
    profile = _profile(settings)
    now = datetime.now(ZoneInfo(settings.timezone))
    if name == "kite_spots":
        return spots_text(spots, settings, profile)
    if name == "kite_riders":
        sessions = config.load_sessions()
        return riders_text(webapp.riders_payload(config.load_riders(), sessions,
                                                 config.load_history()), sessions)
    if not spots:
        raise ToolError("No kite spots are configured.")
    if name == "kite_forecast":
        day = _day(args, settings)
        results, fetched_at = await cache.get(spots, settings)
        payload = webapp.forecast_payload(results, settings, day, now, profile, fetched_at)
        return forecast_text(payload, now, settings.forecast_days - 1,
                             str(args.get("spot") or "").strip().lower())
    if name == "kite_route":
        day = _day(args, settings)
        km = args.get("max_km", 100)
        query = {"day": day, "prefer": args.get("prefer") or "any",
                 "km": 100 if km is None else km,
                 "dry": bool(args.get("dry")), "home": bool(args.get("from_home"))}
        route = webapp.route_args(query, settings)
        if route is None:
            raise ToolError("prefer must be any/strong/light and max_km one of 50, 100, 200, 0")
        results, _ = await cache.get(spots, settings)
        plan = webapp._plan(results, settings, route, now, profile)
        payload = webapp.route_payload(plan, settings, profile, route["km"])
        unit = UNIT_LABELS.get(settings.wind_unit, settings.wind_unit)
        day_name = _day_name(day, now) + (", dry windows only" if route["dry"] else "")
        return route_text(payload, unit, day_name, route["home"], webapp._home(profile) is not None)
    raise KeyError(name)


# --- JSON-RPC --------------------------------------------------------------------

def _ok(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


async def handle(msg, cache, **loaders) -> "dict | None":
    """One JSON-RPC message; None for a notification (no answer)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _err(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
    if "id" not in msg:
        return None
    mid, method = msg["id"], msg["method"]
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return _ok(mid, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                         "capabilities": {"tools": {"listChanged": False}},
                         "serverInfo": {"name": "kite", "title": "Kite forecast", "version": "1.0"},
                         "instructions": INSTRUCTIONS})
    if method == "ping":
        return _ok(mid, {})
    if method == "tools/list":
        return _ok(mid, {"tools": [dict(t, annotations=ANNOTATIONS) for t in TOOLS]})
    if method == "tools/call":
        name = params.get("name")
        if name not in {t["name"] for t in TOOLS}:
            return _err(mid, -32602, f"Unknown tool: {name}")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            text, is_error = await call_tool(name, args, cache, **loaders), False
        except ToolError as exc:
            text, is_error = str(exc), True
        except Exception:  # noqa: BLE001 — the chat gets a short error, the log the details
            log.exception("MCP tool %s failed", name)
            text, is_error = "The kite bot hit an internal error; try again later.", True
        return _ok(mid, {"content": [{"type": "text", "text": text}], "isError": is_error})
    return _err(mid, -32601, f"Method not found: {method}")


TOKEN = web.AppKey("mcp_token", str)
CACHE = web.AppKey("mcp_cache", object)
LOADERS = web.AppKey("mcp_loaders", dict)


def _json(payload, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"},
                             dumps=lambda obj: json.dumps(obj, ensure_ascii=False))


async def handle_post(request: web.Request) -> web.Response:
    given = request.headers.get("Authorization", "")
    expected = "Bearer " + request.app[TOKEN]
    if not hmac.compare_digest(given.encode(), expected.encode()):
        return web.json_response({"error": "A valid bearer token is needed."}, status=401,
                                 headers={"WWW-Authenticate": 'Bearer realm="kitebot"'})
    try:
        msg = await request.json()
    except ValueError:
        return _json(_err(None, -32700, "Parse error"), status=400)
    cache, loaders = request.app[CACHE], request.app[LOADERS]
    if isinstance(msg, list):
        out = [r for m in msg if (r := await handle(m, cache, **loaders)) is not None]
        return _json(out) if out else web.Response(status=202)
    r = await handle(msg, cache, **loaders)
    return web.Response(status=202) if r is None else _json(r)


async def handle_other(request: web.Request) -> web.Response:
    return web.Response(status=405, headers={"Allow": "POST"})


def build_app(token: str, cache, *, settings_loader=None, spots_loader=None) -> web.Application:
    app = web.Application(client_max_size=64 * 1024)
    app[TOKEN] = token
    app[CACHE] = cache
    app[LOADERS] = {k: v for k, v in (("settings_loader", settings_loader),
                                      ("spots_loader", spots_loader)) if v is not None}
    app.router.add_post("/mcp", handle_post)
    app.router.add_route("GET", "/mcp", handle_other)
    app.router.add_route("DELETE", "/mcp", handle_other)
    return app


async def start(application) -> None:
    """Start the MCP server in the bot's event loop (post_init), after the
    Mini App so both share one forecast cache."""
    token = os.environ.get("MCP_TOKEN", "").strip()
    if not token:
        return
    if len(token) < 24:
        log.error("MCP_TOKEN is shorter than 24 characters — MCP server stays off")
        return
    try:
        port = int(os.environ.get("MCP_PORT") or DEFAULT_PORT)
    except ValueError:
        log.error("MCP_PORT must be a number — MCP server stays off")
        return
    web_runner = application.bot_data.get(webapp.RUNNER_KEY)
    cache = web_runner.app[webapp.CACHE] if web_runner is not None else webapp.ForecastCache()
    runner = web.AppRunner(build_app(token, cache), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except OSError as exc:
        await runner.cleanup()
        log.error("MCP server could not listen on port %d: %s — bot continues without it", port, exc)
        return
    application.bot_data[RUNNER_KEY] = runner
    log.info("MCP server listening on port %d", port)


async def stop(application) -> None:
    runner = application.bot_data.pop(RUNNER_KEY, None)
    if runner is not None:
        await runner.cleanup()

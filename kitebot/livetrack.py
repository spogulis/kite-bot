"""Garmin LiveTrack: a rider's live position in the chat and on the Mini App map.

How a session gets here:
  * the watch starts LiveTrack, Garmin Connect on the phone mails the share
    link (https://livetrack.garmin.com/session/<id>/token/<token>) to a
    mailbox the bot reads over IMAP (LIVETRACK_IMAP_* in .env), or
  * an admin sends `/livetrack <link>` to the bot.

Then livetrack_job (every LIVETRACK_POLL_S seconds) polls Garmin for new
track points, stores them in data/livetrack/<id>.json, posts one message per
target chat with a map button, keeps a Telegram live-location pin moving and,
when the session ends, stops the pin and writes a summary.

Garmin's LiveTrack JSON is undocumented (see docs/ASSUMPTIONS.md): every
field read here has a fallback, and a failure only stops the live part,
never the bot.
"""
from __future__ import annotations

import asyncio
import email
import html
import imaplib
import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr

from . import config

log = logging.getLogger(__name__)

BASE_URL = "https://livetrack.garmin.com"
LIVETRACK_DIR = config.DATA_DIR / "livetrack"
LINK_RE = re.compile(
    r"https://livetrack\.garmin\.com/session/([0-9a-fA-F-]{8,64})/token/([0-9A-Za-z_-]{4,128})")
SESSION_ID_RE = re.compile(r"[0-9a-fA-F-]{8,64}")
CSRF_RE = re.compile(r'<meta[^>]*name="csrf-token"[^>]*content="([^"]+)"')
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")

DEFAULT_POLL_S = 20
MAIL_EVERY_S = 60
MAX_POINTS = 20000          # ~28 h at one point per 5 s
STALE_END_S = 3 * 3600      # no new point for this long and Garmin says nothing: call it over
GONE_AFTER_FAILS = 10       # this many polls in a row with 404/410 or no session: over
LIVE_FOREVER = 0x7FFFFFFF   # Telegram live_period: until stopped
UNKNOWN_TYPE_WARN_ROUNDS = 30  # ~10 min at 20 s: only then a warning
UNKNOWN_TYPE_ROUNDS = 3     # rounds to wait for Garmin to name the activity before giving up on posting
KEEP_SESSIONS = 50          # newest session files kept; older ones are deleted

MAP_BUTTON_LV = "🗺 Dzīvā karte"
MAP_BUTTON_DONE_LV = "🗺 Brauciena karte"
DEFAULT_NAME_LV = "Kaiteris"


class Protected(Exception):
    """The share link needs an access code; the bot cannot follow it."""


class Ended(Exception):
    """Garmin's 1008 "Access to session denied": the activity has stopped and
    Garmin no longer hands out its points."""


class Gone(Exception):
    """Garmin no longer knows this session (404/410)."""


# --- parsing ---------------------------------------------------------------------

def find_links(text: str) -> list:
    """(session_id, token) pairs in a mail body, in order, without repeats."""
    out, seen = [], set()
    for sid, token in LINK_RE.findall(html.unescape(text or "")):
        key = (sid.lower(), token)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


_FRACTION_RE = re.compile(r"(\.\d{6})\d+")


def parse_time_ms(value) -> "int | None":
    """Epoch milliseconds from Garmin's ISO strings (any fraction length, Z)
    or from numbers already in ms."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return int(v if v > 1e11 else v * 1000)
    if not isinstance(value, str):
        return None
    text = _FRACTION_RE.sub(r"\1", value.strip()).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _num(value) -> "float | None":
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def parse_point(raw) -> "list | None":
    """[t_ms, lat, lon, speed_m_s or None] from one Garmin track point."""
    if not isinstance(raw, dict):
        return None
    t = parse_time_ms(raw.get("dateTime") or raw.get("timestamp") or raw.get("time"))
    pos = raw.get("position") if isinstance(raw.get("position"), dict) else raw
    lat = _num(pos.get("lat", pos.get("latitude")))
    lon = _num(pos.get("lon", pos.get("lng", pos.get("longitude"))))
    if t is None or lat is None or lon is None:
        return None
    if (lat == 0 and lon == 0) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    fit = raw.get("fitnessPointData") if isinstance(raw.get("fitnessPointData"), dict) else {}
    speed = _num(fit.get("speedMetersPerSec", raw.get("speedMetersPerSec", raw.get("speed"))))
    if speed is not None and not 0 <= speed < 100:
        speed = None
    return [t, round(lat, 6), round(lon, 6), None if speed is None else round(speed, 2)]


def _events(raw: dict) -> list:
    fit = raw.get("fitnessPointData") if isinstance(raw.get("fitnessPointData"), dict) else {}
    ev = fit.get("eventTypes") or raw.get("eventTypes") or raw.get("events") or []
    return [str(e).upper() for e in ev] if isinstance(ev, list) else []


def parse_points(payload) -> tuple:
    """(points sorted by time, saw an END event) from a track-points reply."""
    raw = payload.get("trackPoints") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        return [], False
    points, ended = [], False
    for item in raw:
        point = parse_point(item)
        if point is not None:
            points.append(point)
        if isinstance(item, dict) and "END" in _events(item):
            ended = True
    points.sort(key=lambda p: p[0])
    return points, ended


_TYPE_KEYS = {"activitytype", "activitytypekey", "typekey", "sporttype", "sport", "activity"}


def activity_types(obj, depth: int = 0) -> set:
    """Every activity-type string in a Garmin reply, lowercased. The field
    name differs between replies (activityType, typeKey, …), so look for all
    of them a few levels deep."""
    found: set = set()
    if depth > 4:
        return found
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).lower() in _TYPE_KEYS and isinstance(value, str) and value.strip():
                found.add(value.strip().lower())
            elif isinstance(value, (dict, list)):
                found |= activity_types(value, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:50]:
            found |= activity_types(item, depth + 1)
    return found


def activity_ok(types, wanted) -> "bool | None":
    """True when one of the session's activity types contains one of the
    wanted words, False when types are known and none does, None when Garmin
    said nothing about the type (yet)."""
    if not wanted:
        return True
    if not types:
        return None
    return any(w.lower() in t for t in types for w in wanted)


def session_info(payload) -> dict:
    """The few session fields used: name, start/end in ms, viewable."""
    if not isinstance(payload, dict):
        return {}
    return {
        "name": str(payload.get("userDisplayName") or payload.get("sessionName") or "").strip(),
        "start": parse_time_ms(payload.get("startTime") or payload.get("start")),
        "end": parse_time_ms(payload.get("endTime") or payload.get("end")),
        "viewable": payload.get("viewable", True) is not False,
        "types": sorted(activity_types(payload)),
    }


def merge_points(have: list, new: list) -> list:
    """`have` plus the points of `new` that are later than its last one."""
    last = have[-1][0] if have else -1
    out = list(have)
    for p in new:
        if p[0] > last:
            out.append(p)
            last = p[0]
    return out[-MAX_POINTS:]


def haversine_m(a: list, b: list) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[1], a[2], b[1], b[2]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371000 * math.asin(min(1.0, math.sqrt(h)))


def stats(points: list) -> dict:
    """Distance (m), duration (s) and top speed (m/s) of a track. Top speed
    comes from the watch's own speed field; without it, from point-to-point
    moves at least 20 s apart, so GPS jitter doesn't make records."""
    if len(points) < 2:
        return {"distance_m": 0.0, "duration_s": 0, "max_speed": None}
    dist = sum(haversine_m(a, b) for a, b in zip(points, points[1:]))
    speeds = [p[3] for p in points if p[3] is not None]
    if speeds:
        top = max(speeds)
    else:
        top, anchor = 0.0, points[0]
        for p in points[1:]:
            dt = (p[0] - anchor[0]) / 1000
            if dt >= 20:
                top = max(top, haversine_m(anchor, p) / dt)
                anchor = p
    return {"distance_m": dist, "duration_s": int((points[-1][0] - points[0][0]) / 1000),
            "max_speed": top}


def summary_lv(points: list) -> str:
    s = stats(points)
    hours, rest = divmod(s["duration_s"], 3600)
    parts = [f"{s['distance_m'] / 1000:.1f} km".replace(".", ","),
             f"{hours}h{rest // 60:02d}" if hours else f"{rest // 60} min"]
    if s["max_speed"]:
        parts.append(f"max {s['max_speed'] * 3.6:.0f} km/h")
    return " · ".join(parts)


# --- storage ---------------------------------------------------------------------

def _path(sid: str):
    return LIVETRACK_DIR / f"{sid.lower()}.json"


def load(sid: str) -> "dict | None":
    if not SESSION_ID_RE.fullmatch(sid or ""):
        return None
    path = _path(sid)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("unreadable LiveTrack file %s", path)
        return None
    return data if isinstance(data, dict) else None


def save(rec: dict) -> None:
    LIVETRACK_DIR.mkdir(parents=True, exist_ok=True)
    path = _path(rec["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def all_sessions() -> list:
    """Every stored session, newest first."""
    if not LIVETRACK_DIR.exists():
        return []
    out = []
    for path in LIVETRACK_DIR.glob("*.json"):
        rec = load(path.stem)
        if rec is not None:
            out.append(rec)
    out.sort(key=lambda r: r.get("added", 0), reverse=True)
    return out


def prune(keep: int = KEEP_SESSIONS) -> None:
    for rec in [r for r in all_sessions() if r.get("ended")][keep:]:
        try:
            _path(rec["id"]).unlink()
        except OSError:
            pass


def add_session(sid: str, token: str, source: str, now: "float | None" = None) -> "dict | None":
    """A new session record, or None when this id is already tracked."""
    sid = sid.lower()
    if load(sid) is not None:
        return None
    rec = {"id": sid, "token": token, "source": source, "added": int(now or time.time()),
           "name": "", "start": None, "end": None, "ended": False, "fails": 0,
           "points": [], "posts": []}
    save(rec)
    prune()
    return rec


def public_view(rec: dict, since: int = 0) -> dict:
    """What the Mini App may see: never the Garmin token."""
    points = rec.get("points") or []
    s = stats(points)
    return {
        "id": rec["id"], "name": rec.get("name") or DEFAULT_NAME_LV,
        "start": rec.get("start") or (points[0][0] if points else None),
        "ended": bool(rec.get("ended")),
        "points": [p for p in points if p[0] > since],
        "count": len(points),
        "distance_m": round(s["distance_m"]), "duration_s": s["duration_s"],
        "max_speed": s["max_speed"],
    }


def parse_since(text: str) -> dict:
    """"<id>:<ms>,<id>:<ms>" from the map page: what it already has per rider."""
    out = {}
    for part in (text or "").split(",")[:200]:
        sid, _, t = part.partition(":")
        if SESSION_ID_RE.fullmatch(sid) and t.isdigit():
            out[sid.lower()] = int(t)
    return out


def map_view(since: "dict | None" = None, tz: str = "Europe/Riga",
             now: "datetime | None" = None) -> dict:
    """Everyone on one map: sessions that were posted (passed the activity and
    spot checks) and are live, or ended today. `since` maps session id to the
    last point the page has; those riders get only newer points, new riders
    their whole track."""
    since = since or {}
    from zoneinfo import ZoneInfo
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(tz))
    day_start = int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    riders = []
    for rec in all_sessions():
        points = rec.get("points") or []
        if not rec.get("posted") or not points:
            continue
        if rec.get("ended") and points[-1][0] < day_start:
            continue
        view = public_view(rec, since.get(rec["id"], 0))
        view["spot"] = rec.get("spot") or ""
        view["last"] = points[-1]
        riders.append(view)
    riders.sort(key=lambda r: (r["ended"], -r["last"][0]))
    return {"riders": riders, "now": int(now.timestamp() * 1000)}


def summary_row(rec: dict) -> dict:
    points = rec.get("points") or []
    return {"id": rec["id"], "name": rec.get("name") or DEFAULT_NAME_LV,
            "start": rec.get("start") or (points[0][0] if points else rec.get("added", 0) * 1000),
            "ended": bool(rec.get("ended")), "count": len(points)}


# --- Garmin client ---------------------------------------------------------------

def _iso_ms(t_ms: int) -> str:
    dt = datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t_ms % 1000:03d}Z"


class LiveTrackClient:
    """The two calls the share page itself makes. The API wants the CSRF
    token from the share page's <meta name="csrf-token"> plus its cookie."""

    def __init__(self, http=None):
        import httpx
        self._http = http or httpx.AsyncClient(
            timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT})
        self._csrf: "str | None" = None
        self._csrf_at = 0.0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _refresh_csrf(self, sid: str, token: str) -> None:
        res = await self._http.get(f"{BASE_URL}/session/{sid}/token/{token}")
        if res.status_code in (404, 410):
            raise Gone(sid)
        res.raise_for_status()
        match = CSRF_RE.search(res.text)
        self._csrf = match[1] if match else None
        self._csrf_at = time.monotonic()

    async def _get(self, path: str, params: dict, sid: str, token: str):
        if self._csrf is None or time.monotonic() - self._csrf_at > 600:
            await self._refresh_csrf(sid, token)
        for attempt in (1, 2):
            headers = {"Accept": "application/json"}
            if self._csrf:
                headers["livetrack-csrf-token"] = self._csrf
            res = await self._http.get(f"{BASE_URL}{path}", params=params, headers=headers)
            if res.status_code == 403:
                body = res.text.replace(" ", "")
                if '"errorCode":1009' in body:
                    raise Protected(sid)
                if '"errorCode":1008' in body:
                    raise Ended(sid)
                if attempt == 1:
                    await self._refresh_csrf(sid, token)
                    continue
            if res.status_code in (404, 410):
                raise Gone(sid)
            res.raise_for_status()
            return res.json()
        return None

    async def session(self, sid: str, token: str) -> dict:
        return session_info(await self._get(f"/api/v2/sessions/{sid}", {"token": token},
                                            sid, token))

    async def points(self, sid: str, token: str, after_ms: "int | None",
                     start_ms: "int | None" = None) -> tuple:
        """New points after `after_ms`; the first call starts at the session
        start. Garmin answers an empty list when `begin` is missing."""
        params = {"token": token}
        if after_ms is not None:
            params["begin"] = _iso_ms(after_ms + 1)
        elif start_ms is not None:
            params["begin"] = _iso_ms(start_ms)
        payload = await self._get(f"/api/sessions/{sid}/track-points/common", params, sid, token)
        points, ended = parse_points(payload)
        return points, ended, sorted(activity_types(payload))

    async def raw(self, sid: str, token: str) -> dict:
        """Garmin's replies as they are, for `python -m kitebot.livetrack inspect`."""
        session = await self._get(f"/api/v2/sessions/{sid}", {"token": token}, sid, token)
        params = {"token": token}
        start = session_info(session).get("start")
        if start is not None:
            params["begin"] = _iso_ms(start)
        points = await self._get(f"/api/sessions/{sid}/track-points/common", params, sid, token)
        raw_points = points.get("trackPoints") if isinstance(points, dict) else points
        if isinstance(raw_points, list) and len(raw_points) > 2:
            raw_points = [raw_points[0], raw_points[-1]]
        return {"session": session, "points_first_last": raw_points,
                "points_reply_keys": sorted(points) if isinstance(points, dict) else "list"}


# --- the mailbox -----------------------------------------------------------------

@dataclass
class MailSettings:
    host: str
    user: str
    password: str
    port: int = 993
    folder: str = "INBOX"
    senders: tuple = ("noreply@garmin.com",)


def mail_settings() -> "MailSettings | None":
    host = os.environ.get("LIVETRACK_IMAP_HOST", "").strip()
    user = os.environ.get("LIVETRACK_IMAP_USER", "").strip()
    password = os.environ.get("LIVETRACK_IMAP_PASSWORD", "")
    if not (host and user and password):
        return None
    try:
        port = int(os.environ.get("LIVETRACK_IMAP_PORT") or 993)
    except ValueError:
        port = 993
    senders = tuple(s.strip().lower() for s in
                    (os.environ.get("LIVETRACK_SENDERS") or "noreply@garmin.com").split(",")
                    if s.strip())
    return MailSettings(host, user, password, port,
                        os.environ.get("LIVETRACK_IMAP_FOLDER", "").strip() or "INBOX", senders)


def _bodies(msg) -> str:
    parts = []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_type() in ("text/plain", "text/html"):
            payload = part.get_payload(decode=True) or b""
            parts.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
    return "\n".join(parts)


def links_in_message(raw: bytes, senders: tuple) -> list:
    """LiveTrack links in one raw mail, if it comes from an allowed sender."""
    msg = email.message_from_bytes(raw)
    sender = parseaddr(str(make_header(decode_header(msg.get("From", "")))))[1].lower()
    if sender not in senders:
        return []
    return find_links(_bodies(msg))


MAIL_DAYS = 2   # how far back the mailbox is searched each time


def fetch_mail_links(ms: MailSettings, done_uids: "set | None" = None,
                     imap_class=imaplib.IMAP4_SSL) -> list:
    """Blocking: (sid, token) from the allowed senders' mail of the last
    MAIL_DAYS days, read or not, read-only (nothing is marked or moved, so a
    person opening the mailbox changes nothing). Mail whose UID is in
    `done_uids` is skipped and new UIDs are added to it; sessions already
    known are skipped later by add_session(). Run in a thread."""
    from datetime import timedelta
    done = done_uids if done_uids is not None else set()
    since = (datetime.now(timezone.utc) - timedelta(days=MAIL_DAYS)).strftime("%d-%b-%Y")
    found = []
    with imap_class(ms.host, ms.port, timeout=30) as imap:
        imap.login(ms.user, ms.password)
        imap.select(ms.folder, readonly=True)
        uids = set()
        for sender in ms.senders:
            typ, data = imap.uid("search", None, "SINCE", since, "FROM", f'"{sender}"')
            if typ == "OK" and data and data[0]:
                uids.update(u for u in data[0].split() if u not in done)
        for uid in sorted(uids, key=int):
            typ, data = imap.uid("fetch", uid, "(BODY.PEEK[])")
            if typ != "OK":
                continue
            for item in data:
                if isinstance(item, tuple):
                    found.extend(links_in_message(item[1], ms.senders))
            done.add(uid)
    return found


# --- Telegram side ---------------------------------------------------------------

def targets(settings) -> list:
    """(chat_id, thread_id) to post to: config livetrack_chats, else every
    subscribed group chat (in the topic it subscribed from)."""
    if settings.livetrack_chats:
        return [(int(c), None) for c in settings.livetrack_chats]
    seen, out = set(), []
    for sub in config.load_subscriptions():
        key = (sub.chat_id, sub.thread_id)
        if sub.chat_id < 0 and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def map_markup(settings, chat_id: int, bot_username: "str | None", rec: dict, done: bool):
    """Button to the session's map in the Mini App; without a Mini App, to
    Garmin's own share page."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    text = MAP_BUTTON_DONE_LV if done else MAP_BUTTON_LV
    if chat_id > 0 and settings.webapp_url:
        url = f"{settings.webapp_url}/#/live/{rec['id']}"
        return InlineKeyboardMarkup([[InlineKeyboardButton(text, web_app=WebAppInfo(url=url))]])
    if settings.webapp_short_name and bot_username:
        url = f"https://t.me/{bot_username}/{settings.webapp_short_name}?startapp=live_{rec['id']}"
        return InlineKeyboardMarkup([[InlineKeyboardButton(text, url=url)]])
    url = f"{BASE_URL}/session/{rec['id']}/token/{rec['token']}"
    return InlineKeyboardMarkup([[InlineKeyboardButton(text, url=url)]])


def start_text(rec: dict) -> str:
    where = f" · {html.escape(rec['spot'])}" if rec.get("spot") else ""
    return (f"📍 <b>{html.escape(rec.get('name') or DEFAULT_NAME_LV)}</b> ir uz ūdens{where}"
            " — dzīvā atrašanās vieta")


def end_text(rec: dict) -> str:
    name = html.escape(rec.get("name") or DEFAULT_NAME_LV)
    points = rec.get("points") or []
    if len(points) < 2:
        return f"🏁 <b>{name}</b> beidza LiveTrack"
    where = f" ({html.escape(rec['spot'])})" if rec.get("spot") else ""
    return f"🏁 <b>{name}</b> pabeidza{where}: {summary_lv(points)}"


async def _post(bot, settings, rec: dict) -> None:
    from telegram.constants import ParseMode
    from telegram.error import TelegramError
    for chat_id, thread_id in targets(settings):
        post = {"chat_id": chat_id, "thread_id": thread_id, "text_msg": None, "pin_msg": None,
                "pin_at": None}
        try:
            msg = await bot.send_message(
                chat_id=chat_id, text=start_text(rec), parse_mode=ParseMode.HTML,
                message_thread_id=thread_id,
                reply_markup=map_markup(settings, chat_id, bot.username, rec, False))
            post["text_msg"] = msg.message_id
        except TelegramError as exc:
            log.warning("LiveTrack post to %s failed: %s", chat_id, exc)
            continue
        rec["posts"].append(post)


async def _move_pins(bot, settings, rec: dict) -> None:
    from telegram.error import BadRequest, TelegramError
    if not settings.livetrack_pin or not rec["points"]:
        return
    last = rec["points"][-1]
    for post in rec["posts"]:
        if post.get("pin_at") == last[0]:
            continue
        try:
            if post.get("pin_msg") is None:
                msg = await bot.send_location(
                    chat_id=post["chat_id"], latitude=last[1], longitude=last[2],
                    live_period=LIVE_FOREVER, message_thread_id=post.get("thread_id"),
                    reply_to_message_id=post.get("text_msg"))
                post["pin_msg"] = msg.message_id
            else:
                await bot.edit_message_live_location(
                    chat_id=post["chat_id"], message_id=post["pin_msg"],
                    latitude=last[1], longitude=last[2])
            post["pin_at"] = last[0]
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                post["pin_at"] = last[0]
            else:
                log.warning("LiveTrack pin in %s failed: %s", post["chat_id"], exc)
        except TelegramError as exc:
            log.warning("LiveTrack pin in %s failed: %s", post["chat_id"], exc)


async def _finish(bot, settings, rec: dict) -> None:
    from telegram.constants import ParseMode
    from telegram.error import TelegramError
    rec["ended"] = True
    for post in rec["posts"]:
        if post.get("pin_msg") is not None:
            try:
                await bot.stop_message_live_location(chat_id=post["chat_id"],
                                                     message_id=post["pin_msg"])
            except TelegramError as exc:
                log.debug("stopping LiveTrack pin in %s: %s", post["chat_id"], exc)
        if post.get("text_msg") is not None:
            try:
                await bot.edit_message_text(
                    chat_id=post["chat_id"], message_id=post["text_msg"], text=end_text(rec),
                    parse_mode=ParseMode.HTML,
                    reply_markup=map_markup(settings, post["chat_id"], bot.username, rec, True))
            except TelegramError as exc:
                log.warning("LiveTrack summary in %s failed: %s", post["chat_id"], exc)
    log.info("LiveTrack %s ended: %s", rec["id"], summary_lv(rec["points"]))


def _is_over(rec: dict, info: dict, saw_end: bool, now_ms: int) -> bool:
    if saw_end or not info.get("viewable", True):
        return True
    if info.get("end") and info["end"] <= now_ms:
        return True
    last = rec["points"][-1][0] if rec["points"] else rec.get("added", 0) * 1000
    return now_ms - last > STALE_END_S * 1000


def nearest_spot(points: list, spots: list) -> "tuple | None":
    """(spot name, km) of the configured spot closest to any point of the track."""
    best = None
    for p in points[-500:]:
        for spot in spots:
            km = haversine_m(p, [0, spot.lat, spot.lon]) / 1000
            if best is None or km < best[1]:
                best = (spot.name, km)
    return best


def name_allowed(settings, name: str) -> bool:
    allowed = [n.casefold() for n in settings.livetrack_names]
    return not allowed or name.casefold() in allowed


async def poll_session(bot, settings, client: LiveTrackClient, rec: dict,
                       now_ms: "int | None" = None, spots: "list | None" = None) -> None:
    """One round for one live session: new points, first post, pins, end."""
    now_ms = now_ms or int(time.time() * 1000)
    sid, token = rec["id"], rec["token"]
    try:
        info = await client.session(sid, token)
        after = rec["points"][-1][0] if rec["points"] else None
        new, saw_end, point_types = await client.points(
            sid, token, after, info.get("start") or rec.get("start"))
        rec["fails"] = 0
    except Protected:
        log.warning("LiveTrack %s needs an access code: turn it off in Garmin Connect", sid)
        rec["ended"] = True
        rec["error"] = "protected"
        return
    except Ended:
        log.info("LiveTrack %s: Garmin says the activity has stopped", sid)
        await _finish(bot, settings, rec)
        return
    except Gone:
        rec["fails"] = rec.get("fails", 0) + 1
        if rec["fails"] >= GONE_AFTER_FAILS:
            await _finish(bot, settings, rec)
        return
    except Exception as exc:  # noqa: BLE001 — Garmin being odd must not stop the job
        rec["fails"] = rec.get("fails", 0) + 1
        log.warning("LiveTrack %s poll failed (%d in a row): %s", sid, rec["fails"], exc)
        if now_ms - rec.get("added", 0) * 1000 > 24 * 3600 * 1000:
            await _finish(bot, settings, rec)
        return
    if info.get("name"):
        rec["name"] = info["name"]
    if not name_allowed(settings, rec.get("name", "")):
        log.warning("LiveTrack %s from %r is not in livetrack_names: ignored", sid, rec["name"])
        rec["ended"] = True
        rec["error"] = "name"
        return
    rec["start"] = info.get("start") or rec.get("start")
    rec["end"] = info.get("end")
    rec["points"] = merge_points(rec["points"], new)
    rec["types"] = sorted(set(rec.get("types") or []) | set(info.get("types") or [])
                          | set(point_types))
    if not rec["posts"] and not rec.get("posted"):
        ok = activity_ok(rec["types"], settings.livetrack_activities)
        if ok is False:
            log.info("LiveTrack %s is %s, not %s: not posted", sid, "/".join(rec["types"]),
                     "/".join(settings.livetrack_activities))
            rec["ended"] = True
            rec["error"] = "activity"
            return
        if ok is None:
            rec["unknown_rounds"] = rec.get("unknown_rounds", 0) + 1
            if rec["unknown_rounds"] == UNKNOWN_TYPE_ROUNDS:
                log.info("LiveTrack %s: no track points (so no activity type) yet; waiting", sid)
            elif rec["unknown_rounds"] == UNKNOWN_TYPE_WARN_ROUNDS:
                log.warning("LiveTrack %s: still no activity type after %d rounds, not posted. "
                            "`python -m kitebot.livetrack inspect` shows Garmin's reply "
                            "(points empty = watch not sending yet).", sid, rec["unknown_rounds"])
            if not _is_over(rec, info, saw_end, now_ms):
                return
            rec["ended"] = True
            rec["error"] = "activity unknown"
            return
        if settings.livetrack_spot_km > 0:
            near = nearest_spot(rec["points"], config.load_spots(settings) if spots is None else spots)
            if near is None or near[1] > settings.livetrack_spot_km:
                if not rec.get("far_logged"):
                    rec["far_logged"] = True
                    log.info("LiveTrack %s: not within %g km of a spot (nearest: %s), waiting",
                             sid, settings.livetrack_spot_km,
                             f"{near[0]} {near[1]:.1f} km" if near else "none")
                if _is_over(rec, info, saw_end, now_ms):
                    rec["ended"] = True
                    rec["error"] = "not at a spot"
                return
            rec["spot"] = near[0]
        log.info("LiveTrack %s is %s at %s: posted", sid, "/".join(rec["types"]) or "any activity",
                 rec.get("spot") or "any place")
        rec["posted"] = True
        await _post(bot, settings, rec)
    await _move_pins(bot, settings, rec)
    if _is_over(rec, info, saw_end, now_ms):
        await _finish(bot, settings, rec)


_state = {"client": None, "mail_at": 0.0, "busy": False, "mail_uids": set()}


async def check_mail(now: float) -> int:
    ms = mail_settings()
    if ms is None or now - _state["mail_at"] < MAIL_EVERY_S:
        return 0
    _state["mail_at"] = now
    try:
        links = await asyncio.to_thread(fetch_mail_links, ms, _state["mail_uids"])
    except Exception as exc:  # noqa: BLE001 — a mailbox outage must not stop the job
        log.warning("LiveTrack mailbox check failed: %s", exc)
        return 0
    added = 0
    for sid, token in links:
        if add_session(sid, token, "mail") is not None:
            log.info("LiveTrack %s found in mail", sid)
            added += 1
    return added


async def livetrack_job(context) -> None:
    """JobQueue callback: mailbox, then every live session."""
    if _state["busy"]:   # a slow Garmin round must not overlap the next one
        return
    _state["busy"] = True
    try:
        await check_mail(time.monotonic())
        live = [r for r in all_sessions() if not r.get("ended")]
        if not live:
            return
        if _state["client"] is None:
            _state["client"] = LiveTrackClient()
        settings = config.load_settings()
        for rec in live:
            await poll_session(context.bot, settings, _state["client"], rec)
            save(rec)
    finally:
        _state["busy"] = False


async def close() -> None:
    client = _state.pop("client", None)
    _state["client"] = None
    if client is not None:
        await client.aclose()


def poll_interval() -> int:
    try:
        return max(5, int(os.environ.get("LIVETRACK_POLL_S") or DEFAULT_POLL_S))
    except ValueError:
        return DEFAULT_POLL_S


def _inspect(sid: "str | None") -> None:
    """Print Garmin's raw replies for a stored session (newest by default),
    to see which fields it really sends."""
    recs = [load(sid)] if sid else all_sessions()[:1]
    if not recs or recs[0] is None:
        print("No stored LiveTrack session.")
        return
    rec = recs[0]

    async def go() -> dict:
        client = LiveTrackClient()
        try:
            return await client.raw(rec["id"], rec["token"])
        finally:
            await client.aclose()

    print(json.dumps({"id": rec["id"], "stored_types": rec.get("types"), **asyncio.run(go())},
                     indent=1, ensure_ascii=False))


if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 2 and sys.argv[1] == "inspect":
        _inspect(sys.argv[2] if len(sys.argv) > 2 else None)
    else:
        print("usage: python -m kitebot.livetrack inspect [session id]")

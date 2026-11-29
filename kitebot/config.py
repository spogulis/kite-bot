"""Configuration and persistence.

- config.yaml (repo root): hand-edited settings, read fresh on every use;
  schedule changes need a restart.
- data/spots.yaml: the spot list, editable via /addspot & /delspot or by hand.
- data/subscriptions.json: chats that receive the daily digest.
- data/forecast_log.json: which spots each morning's digest found wind at.
- data/snow_spots.yaml: snowkite spots, a separate list from the water spots.

Wind speeds (spot thresholds, messages, forecast requests) all use the unit
configured as `wind_unit`.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

ROOT = Path(os.environ.get("KITEBOT_HOME", Path(__file__).resolve().parent.parent))
CONFIG_FILE = ROOT / "config.yaml"
DATA_DIR = ROOT / "data"
SPOTS_FILE = DATA_DIR / "spots.yaml"
SUBSCRIPTIONS_FILE = DATA_DIR / "subscriptions.json"
RIDERS_FILE = DATA_DIR / "riders.json"
USERS_FILE = DATA_DIR / "users.json"
FORECAST_LOG_FILE = DATA_DIR / "forecast_log.json"
FORECAST_LOG_DAYS = 7
SESSIONS_FILE = DATA_DIR / "sessions.json"
HISTORY_FILE = DATA_DIR / "history.json"
SNOW_SPOTS_FILE = DATA_DIR / "snow_spots.yaml"

# Wind units supported by Open-Meteo's wind_speed_unit parameter.
UNIT_LABELS = {"kn": "kn", "ms": "m/s", "kmh": "km/h", "mph": "mph"}
UNIT_DEFAULT_RANGE = {
    "kn": (12.0, 38.0),
    "ms": (6.0, 20.0),
    "kmh": (22.0, 70.0),
    "mph": (14.0, 44.0),
}
_KNOTS_TO = {"kn": 1.0, "ms": 0.514444, "kmh": 1.852, "mph": 1.150779}
# Default max wind spread reported as a single window line, per unit — a
# bigger change within the day means a different kite and gets its own line.
UNIT_BAND = {"kn": 6.0, "ms": 3.0, "kmh": 11.0, "mph": 7.0}
# Default lowest mean wind a foil kite (Flysurfer and the like) still rides,
# per unit — wind between this and a spot's min_wind is "tikai ar matraci".
UNIT_FOIL_MIN = {"kn": 9.0, "ms": 4.5, "kmh": 16.0, "mph": 10.0}
_UNIT_ALIASES = {
    "kn": "kn", "knots": "kn", "kt": "kn", "kts": "kn",
    "ms": "ms", "m/s": "ms",
    "kmh": "kmh", "km/h": "kmh", "kph": "kmh",
    "mph": "mph",
}

# Open-Meteo weather models; "gfs" is the model Windguru's GFS 13 km table uses,
# "harmonie" the 2 km HARMONIE (Windguru's HARM-DK column) — high resolution,
# northern/central Europe only, ~2 days ahead at full detail.
WEATHER_MODELS = {
    "best": "best_match", "best_match": "best_match",
    "gfs": "gfs_seamless", "gfs_seamless": "gfs_seamless",
    "icon": "icon_seamless", "icon_seamless": "icon_seamless",
    "ecmwf": "ecmwf_ifs025", "ecmwf_ifs025": "ecmwf_ifs025",
    "harmonie": "dmi_seamless", "harm": "dmi_seamless", "dmi_seamless": "dmi_seamless",
    "knmi": "knmi_seamless", "knmi_seamless": "knmi_seamless",
}


def normalize_model(value) -> str:
    model = WEATHER_MODELS.get(str(value).strip().lower())
    if model is None:
        raise ValueError("modelim jābūt vienam no: best, gfs, icon, ecmwf, harmonie — "
                         f"saņēmu {value!r}")
    return model


SPOTS_HEADER = """\
# Kite spots checked by the bot.
# The bot rewrites this file on /addspot and /delspot, so hand-edit it only
# while the bot is stopped. Fields:
#   min_wind / max_wind: rideable wind range (10 m mean wind), in the unit set
#     as wind_unit in config.yaml. (Legacy min_knots/max_knots fields are read
#     as knots and converted automatically.)
#   good_directions: [from, to] sectors in degrees (direction the wind blows FROM).
#     A sector may wrap through north, e.g. [290, 20]. Empty list = any direction.
#   cell_selection: which Open-Meteo grid cell to use — "land" (default),
#     "sea" or "nearest". "sea" can represent coastal spots better.
"""


def normalize_wind_unit(value) -> str:
    unit = _UNIT_ALIASES.get(str(value).strip().lower())
    if unit is None:
        raise SystemExit(f"wind_unit must be one of kn, ms, kmh, mph — got {value!r}")
    return unit


@dataclass
class Spot:
    name: str
    lat: float
    lon: float
    min_wind: float = 6.0     # in the configured wind unit
    max_wind: float = 20.0
    good_directions: list = field(default_factory=list)
    cell_selection: str = "land"
    model: str = ""  # per-spot weather model override; empty = settings.default_model

    @classmethod
    def from_dict(cls, raw: dict, unit: str = "ms") -> "Spot":
        lo_default, hi_default = UNIT_DEFAULT_RANGE[unit]
        to_unit = _KNOTS_TO[unit]
        if "min_wind" in raw:
            min_wind = float(raw["min_wind"])
        elif "min_knots" in raw:  # legacy field, always knots
            min_wind = float(raw["min_knots"]) * to_unit
        else:
            min_wind = lo_default
        if "max_wind" in raw:
            max_wind = float(raw["max_wind"])
        elif "max_knots" in raw:
            max_wind = float(raw["max_knots"]) * to_unit
        else:
            max_wind = hi_default
        return cls(
            name=str(raw["name"]),
            lat=float(raw["lat"]),
            lon=float(raw["lon"]),
            min_wind=min_wind,
            max_wind=max_wind,
            good_directions=[[float(lo), float(hi)] for lo, hi in raw.get("good_directions") or []],
            cell_selection=str(raw.get("cell_selection", "land")),
            model=_safe_model(raw.get("model")),
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "lat": self.lat,
            "lon": self.lon,
            "min_wind": round(self.min_wind, 2),
            "max_wind": round(self.max_wind, 2),
            "good_directions": self.good_directions,
            "cell_selection": self.cell_selection,
            "model": self.model,
        }


def _safe_model(value) -> str:
    if not value:
        return ""
    try:
        return normalize_model(value)
    except ValueError:
        log.warning("unknown weather model %r in spots file, using the default", value)
        return ""


SNOW_SPOTS_HEADER = """\
# Snowkite spots — a separate list from spots.yaml; the bot rewrites this file
# on /addsnowspot, /delsnowspot and /ledus. Same wind fields as spots.yaml, plus:
#   lake: true for a frozen lake — then ice is required as well as snow.
#   min_snow_cm / min_ice_cm: per-spot overrides of the config.yaml defaults.
#   ice_cm + ice_date: last measured ice thickness (/ledus); the estimate
#     continues from it instead of starting from open water.
"""


@dataclass
class SnowSpot(Spot):
    """A snowkite spot. Rideable only on a thick enough snow cover, and on a
    frozen lake only once the ice holds as well."""
    lake: bool = False
    min_snow_cm: "float | None" = None  # None = settings.snow_min_depth_cm
    min_ice_cm: "float | None" = None   # None = settings.snow_min_ice_cm
    ice_cm: "float | None" = None       # last measured thickness
    ice_date: str = ""                  # ISO date of that measurement

    @classmethod
    def from_dict(cls, raw: dict, unit: str = "ms") -> "SnowSpot":
        base = Spot.from_dict(raw, unit)

        def opt(key):
            value = raw.get(key)
            return None if value is None or value == "" else float(value)

        return cls(**base.__dict__, lake=bool(raw.get("lake", False)),
                   min_snow_cm=opt("min_snow_cm"), min_ice_cm=opt("min_ice_cm"),
                   ice_cm=opt("ice_cm"), ice_date=str(raw.get("ice_date") or ""))

    def to_dict(self) -> dict:
        out = super().to_dict()
        out["lake"] = self.lake
        for key in ("min_snow_cm", "min_ice_cm", "ice_cm"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        if self.ice_date:
            out["ice_date"] = self.ice_date
        return out


def load_snow_spots(settings: "Settings | None" = None) -> list:
    """No file = no snowkite spots (unlike spots.yaml, no examples are created)."""
    if not SNOW_SPOTS_FILE.exists():
        return []
    settings = settings or load_settings()
    raw = yaml.safe_load(SNOW_SPOTS_FILE.read_text(encoding="utf-8")) or []
    if not isinstance(raw, list):
        raise SystemExit(f"{SNOW_SPOTS_FILE} must contain a list of spots")
    return [SnowSpot.from_dict(item, settings.wind_unit) for item in raw]


def save_snow_spots(spots: list) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump([s.to_dict() for s in spots], sort_keys=False, allow_unicode=True)
    SNOW_SPOTS_FILE.write_text(SNOW_SPOTS_HEADER + body, encoding="utf-8")


def default_spots(unit: str) -> list:
    lo, hi = UNIT_DEFAULT_RANGE[unit]
    return [
        Spot(name="Podersdorf", lat=47.854, lon=16.835,
             min_wind=lo, max_wind=hi, good_directions=[[290, 20], [110, 170]]),
        Spot(name="Rust", lat=47.796, lon=16.685,
             min_wind=lo, max_wind=hi, good_directions=[[290, 20], [110, 170]]),
    ]


@dataclass
class Settings:
    timezone: str = "Europe/Riga"
    wind_unit: str = "ms"
    daily_post_time: str = "07:00"
    daily_greeting: str = ""  # optional first line of the morning post
    forecast_days: int = 3
    post_when_no_wind: bool = False  # windless morning: only yesterday's riders, if anyone rode
    min_window_hours: int = 2
    day_start_hour: int = 8
    day_end_hour: int = 20
    wind_band: float = 0.0  # 0 = per-unit default from UNIT_BAND
    foil_min_wind: "float | None" = None  # None = per-unit UNIT_FOIL_MIN; 0 = off
    admin_user_ids: list = field(default_factory=list)
    woo_token: str = ""  # empty = use the built-in anonymous leaderboard token
    surfr_token: str = ""  # empty = use the built-in public leaderboard token
    default_model: str = "best_match"  # weather model unless a spot overrides it
    default_cell: str = "land"  # forecast grid cell for newly added spots: land|sea|nearest
    digest_map: bool = False  # morning digest as a map picture (text kept in its caption)
    # the daily (water) kite post skips windows this cold or colder, °C; None = off
    daily_min_temp: "float | None" = -1.0
    snow_min_depth_cm: float = 20.0  # snow cover a snowkite spot needs
    snow_min_ice_cm: float = 15.0    # ice a frozen-lake snowkite spot needs
    # Telegram Mini App (see README "Mini App"). Port 0 keeps the web server off.
    webapp_port: int = 0
    webapp_host: str = "0.0.0.0"
    webapp_url: str = ""         # public https:// address, e.g. the Cloudflare Tunnel hostname
    webapp_short_name: str = ""  # BotFather /newapp short name, for t.me/<bot>/<name> links


_SHORT_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _parse_webapp(raw: dict, s: "Settings") -> None:
    try:
        s.webapp_port = int(raw.get("webapp_port") or 0)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"config.yaml webapp_port must be a number, got {raw.get('webapp_port')!r}") from exc
    if not 0 <= s.webapp_port <= 65535:
        raise SystemExit(f"config.yaml webapp_port out of range: {s.webapp_port}")
    s.webapp_host = str(raw.get("webapp_host") or s.webapp_host).strip()
    s.webapp_url = str(raw.get("webapp_url") or "").strip().rstrip("/")
    if s.webapp_url and not s.webapp_url.startswith("https://"):
        raise SystemExit("config.yaml webapp_url must start with https:// — Telegram opens "
                         f"Mini Apps over HTTPS only, got {s.webapp_url!r}")
    s.webapp_short_name = str(raw.get("webapp_short_name") or "").strip()
    name = s.webapp_short_name
    if name and not (3 <= len(name) <= 30 and set(name) <= _SHORT_NAME_CHARS):
        raise SystemExit("config.yaml webapp_short_name must be the 3–30 letter/digit/_ "
                         f"name given to BotFather /newapp, got {name!r}")


def load_settings() -> Settings:
    raw: dict = {}
    if CONFIG_FILE.exists():
        try:
            raw = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise SystemExit(f"Could not parse {CONFIG_FILE}: {exc}") from exc
    if not isinstance(raw, dict):
        raise SystemExit(f"{CONFIG_FILE} must contain a mapping of settings")
    s = Settings()
    s.timezone = str(raw.get("timezone", s.timezone))
    s.wind_unit = normalize_wind_unit(raw.get("wind_unit", s.wind_unit))
    s.daily_post_time = str(raw.get("daily_post_time", s.daily_post_time))
    s.daily_greeting = str(raw.get("daily_greeting", s.daily_greeting)).strip()
    s.forecast_days = min(7, max(1, int(raw.get("forecast_days", s.forecast_days))))
    s.post_when_no_wind = bool(raw.get("post_when_no_wind", s.post_when_no_wind))
    s.min_window_hours = max(1, int(raw.get("min_window_hours", s.min_window_hours)))
    s.wind_band = max(0.0, float(raw.get("wind_band", 0) or 0))
    if raw.get("foil_min_wind") is not None:
        s.foil_min_wind = max(0.0, float(raw["foil_min_wind"]))
    s.day_start_hour = min(23, max(0, int(raw.get("day_start_hour", s.day_start_hour))))
    s.day_end_hour = min(24, max(s.day_start_hour + 1, int(raw.get("day_end_hour", s.day_end_hour))))
    s.admin_user_ids = [int(x) for x in raw.get("admin_user_ids") or []]
    s.woo_token = str(raw.get("woo_token", s.woo_token)).strip()
    s.surfr_token = str(raw.get("surfr_token", s.surfr_token)).strip()
    try:
        s.default_model = normalize_model(raw.get("default_model", s.default_model))
    except ValueError as exc:
        raise SystemExit(f"config.yaml default_model: {exc}") from exc
    s.default_cell = str(raw.get("default_cell", s.default_cell)).strip().lower()
    if s.default_cell not in ("land", "sea", "nearest"):
        raise SystemExit(f"config.yaml default_cell must be land, sea or nearest, "
                         f"got {s.default_cell!r}")
    s.digest_map = bool(raw.get("digest_map", s.digest_map))
    if "daily_min_temp" in raw:
        value = raw["daily_min_temp"]
        s.daily_min_temp = None if value in (None, "", False, "off") else float(value)
    s.snow_min_depth_cm = max(0.0, float(raw.get("snow_min_depth_cm", s.snow_min_depth_cm)))
    s.snow_min_ice_cm = max(0.0, float(raw.get("snow_min_ice_cm", s.snow_min_ice_cm)))
    _parse_webapp(raw, s)
    return s


def effective_band(settings: "Settings") -> float:
    return settings.wind_band or UNIT_BAND.get(settings.wind_unit, 3.0)


def effective_foil_min(settings: "Settings") -> float:
    if settings.foil_min_wind is None:
        return UNIT_FOIL_MIN.get(settings.wind_unit, 0.0)
    return settings.foil_min_wind


def load_spots(settings: "Settings | None" = None) -> list:
    settings = settings or load_settings()
    if not SPOTS_FILE.exists():
        spots = default_spots(settings.wind_unit)
        save_spots(spots)
        log.info("created %s with example spots", SPOTS_FILE)
        return spots
    raw = yaml.safe_load(SPOTS_FILE.read_text(encoding="utf-8")) or []
    if not isinstance(raw, list):
        raise SystemExit(f"{SPOTS_FILE} must contain a list of spots")
    return [Spot.from_dict(item, settings.wind_unit) for item in raw]


def save_spots(spots: list) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump([s.to_dict() for s in spots], sort_keys=False, allow_unicode=True)
    SPOTS_FILE.write_text(SPOTS_HEADER + body, encoding="utf-8")


@dataclass(frozen=True)
class Subscription:
    chat_id: int
    thread_id: "int | None" = None  # set when subscribed inside a forum topic
    spots: tuple = ()               # spot names this chat's digest covers; empty = all


def _sub_key(sub: Subscription) -> tuple:
    return (sub.chat_id, sub.thread_id)


def load_subscriptions() -> list:
    if not SUBSCRIPTIONS_FILE.exists():
        return []
    try:
        raw = json.loads(SUBSCRIPTIONS_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.warning("could not parse %s, treating as empty", SUBSCRIPTIONS_FILE)
        return []
    subs = []
    for item in raw.get("subscriptions", []):
        thread_id = item.get("thread_id")
        subs.append(Subscription(
            chat_id=int(item["chat_id"]),
            thread_id=int(thread_id) if thread_id is not None else None,
            spots=tuple(str(n) for n in item.get("spots") or []),
        ))
    return subs


def _save_subscriptions(subs: list) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seen: set = set()
    unique = []
    for s in subs:
        if _sub_key(s) in seen:
            continue
        seen.add(_sub_key(s))
        unique.append(s)
    payload = {"subscriptions": [
        {"chat_id": s.chat_id, "thread_id": s.thread_id, "spots": list(s.spots)} for s in unique
    ]}
    SUBSCRIPTIONS_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def find_subscription(chat_id: int, thread_id) -> "Subscription | None":
    for s in load_subscriptions():
        if _sub_key(s) == (chat_id, thread_id):
            return s
    return None


def add_subscription(sub: Subscription) -> bool:
    subs = load_subscriptions()
    if any(_sub_key(s) == _sub_key(sub) for s in subs):
        return False
    subs.append(sub)
    _save_subscriptions(subs)
    return True


def remove_subscription(sub: Subscription) -> bool:
    subs = load_subscriptions()
    kept = [s for s in subs if _sub_key(s) != _sub_key(sub)]
    if len(kept) == len(subs):
        return False
    _save_subscriptions(kept)
    return True


def set_subscription_spots(chat_id: int, thread_id, names: tuple) -> "Subscription | None":
    subs = load_subscriptions()
    updated = None
    result = []
    for s in subs:
        if _sub_key(s) == (chat_id, thread_id):
            updated = Subscription(chat_id=s.chat_id, thread_id=s.thread_id, spots=tuple(names))
            result.append(updated)
        else:
            result.append(s)
    if updated is not None:
        _save_subscriptions(result)
    return updated


def drop_chat(chat_id: int) -> None:
    _save_subscriptions([s for s in load_subscriptions() if s.chat_id != chat_id])


def migrate_chat(old_chat_id: int, new_chat_id: int) -> None:
    _save_subscriptions([
        Subscription(chat_id=new_chat_id, thread_id=s.thread_id, spots=s.spots)
        if s.chat_id == old_chat_id else s
        for s in load_subscriptions()
    ])


def load_riders() -> list:
    """[{"name", "record_height_m", "ids": {"woo": id, "surfr": id}}] — one
    entry per person; a merged person carries an id per app. Legacy formats
    (flat provider/rider_id, or woo_id) migrate on load."""
    if not RIDERS_FILE.exists():
        return []
    try:
        raw = json.loads(RIDERS_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.warning("could not parse %s, treating as empty", RIDERS_FILE)
        return []
    riders = []
    for item in raw.get("riders", []):
        ids = {str(k): str(v) for k, v in (item.get("ids") or {}).items() if v}
        if not ids:
            rider_id = str(item.get("rider_id") or item.get("woo_id") or "")
            if rider_id:
                ids = {str(item.get("provider") or "woo"): rider_id}
        riders.append({
            "name": str(item.get("name") or "?"),
            "record_height_m": float(item.get("record_height_m") or 0),
            "ids": ids,
        })
    return [r for r in riders if r["ids"]]


def save_riders(riders: list) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seen: set = set()
    unique = []
    for r in riders:
        keys = set(r["ids"].items())
        if keys and keys <= seen:
            continue
        seen |= keys
        unique.append(r)
    RIDERS_FILE.write_text(json.dumps({"riders": unique}, indent=2, ensure_ascii=False), encoding="utf-8")


def add_rider(provider: str, rider_id: str, name: str, record_height_m: float) -> bool:
    """Add a person, or refresh an existing one that already has this app id
    (keeping their possibly-merged identity). Returns True if newly added."""
    riders = load_riders()
    for r in riders:
        if r["ids"].get(provider) == rider_id:
            r["record_height_m"] = max(r["record_height_m"], float(record_height_m))
            save_riders(riders)
            return False
    riders.append({"name": name, "record_height_m": float(record_height_m),
                   "ids": {provider: rider_id}})
    save_riders(riders)
    return True


def remove_rider(rider_id: str) -> bool:
    riders = load_riders()
    kept = [r for r in riders if rider_id not in r["ids"].values()]
    if len(kept) == len(riders):
        return False
    save_riders(kept)
    return True


def find_rider_by_prefix(riders: list, prefix: str) -> "dict | None":
    """Resolve a rider by an id prefix (used in callback buttons, which are
    too small for two full WOO UUIDs). None unless exactly one rider matches."""
    matches = [r for r in riders
               if any(v.startswith(prefix) for v in r["ids"].values())]
    return matches[0] if len(matches) == 1 else None


def merge_riders(prefix_a: str, prefix_b: str) -> "dict | None":
    """Merge rider B into rider A (ids united, record = max). The merged entry
    keeps A's name. Returns the merged rider, or None if unresolvable."""
    riders = load_riders()
    a = find_rider_by_prefix(riders, prefix_a)
    b = find_rider_by_prefix(riders, prefix_b)
    if a is None or b is None or a is b:
        return None
    for provider, rider_id in b["ids"].items():
        a["ids"].setdefault(provider, rider_id)
    a["record_height_m"] = max(a["record_height_m"], b["record_height_m"])
    riders.remove(b)
    save_riders(riders)
    return a


def load_forecast_log() -> dict:
    """{iso_date: {spot_name: had_window}} — what each morning's digest said,
    so the next morning can tell who rode where it promised no wind."""
    if not FORECAST_LOG_FILE.exists():
        return {}
    try:
        raw = json.loads(FORECAST_LOG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.warning("could not parse %s, treating as empty", FORECAST_LOG_FILE)
        return {}
    return raw if isinstance(raw, dict) else {}


def record_forecast(date_iso: str, had_window: dict) -> None:
    """Remember one morning's per-spot verdict; only the last week is kept."""
    days = load_forecast_log()
    days[date_iso] = {str(name): bool(value) for name, value in had_window.items()}
    kept = dict(sorted(days.items())[-FORECAST_LOG_DAYS:])
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    FORECAST_LOG_FILE.write_text(json.dumps(kept, indent=2), encoding="utf-8")


def load_sessions() -> dict:
    """{iso_date: [session entry, …]} — every morning's rider recap, kept for
    the Mini App's progress chart (riders.json only holds each best jump)."""
    if not SESSIONS_FILE.exists():
        return {}
    try:
        raw = json.loads(SESSIONS_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.warning("could not parse %s, treating as empty", SESSIONS_FILE)
        return {}
    return raw if isinstance(raw, dict) else {}


def record_sessions(date_iso: str, entries: list) -> None:
    days = load_sessions()
    days[date_iso] = entries
    SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SESSIONS_FILE.write_text(json.dumps(dict(sorted(days.items())), indent=1, ensure_ascii=False),
                             encoding="utf-8")


def load_history() -> dict:
    """{"YYYY-MM": {"date": iso, "entries": [...]}} — each rider's best jump per
    month from before the session log existed, filled by the backfill."""
    if not HISTORY_FILE.exists():
        return {}
    try:
        raw = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.warning("could not parse %s, treating as empty", HISTORY_FILE)
        return {}
    return raw if isinstance(raw, dict) else {}


def save_history(months: dict) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(dict(sorted(months.items())), indent=1, ensure_ascii=False),
                            encoding="utf-8")


def to_knots(value: float, unit: str) -> float:
    """Convert a wind speed in the configured unit to knots."""
    return value / _KNOTS_TO.get(unit, 1.0)


def _load_profiles() -> dict:
    if not USERS_FILE.exists():
        return {}
    try:
        return json.loads(USERS_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.warning("could not parse %s, treating as empty", USERS_FILE)
        return {}


def get_profile(user_id: int) -> dict:
    """Personal profile: {"home": {"lat","lon"}, "quiver": [m2...], "weight_kg": float}."""
    return _load_profiles().get(str(user_id), {})


def update_profile(user_id: int, **fields) -> dict:
    profiles = _load_profiles()
    profile = profiles.setdefault(str(user_id), {})
    profile.update(fields)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(json.dumps(profiles, indent=2, ensure_ascii=False), encoding="utf-8")
    return profile


def get_token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather, then put the "
            "token in a .env file (see .env.example) or export it in the environment."
        )
    return token

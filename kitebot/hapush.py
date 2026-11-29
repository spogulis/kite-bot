"""Publish each spot's forecast to Home Assistant as sensors.

Optional: on only when HA_URL and HA_TOKEN are set in .env. Every
HA_PUSH_MINUTES (default 30) the bot runs the same check as /check and sets

    sensor.kite_<spot>   state = wind now (configured unit); attributes carry
                         gusts, direction, verdict and the windows ahead
    sensor.kite_spots    state = spots with a rideable window today

through HA's REST API (POST /api/states). HA does not persist such states, so
after an HA restart they reappear on the next push.
"""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import config
from .analysis import clip_past, clip_to_day, compass
from .checker import gather_results

log = logging.getLogger(__name__)

DEFAULT_MINUTES = 30
MAX_WINDOWS = 6  # windows listed per spot; three forecast days rarely hold more


def ha_settings() -> "tuple[str, str, int] | None":
    url = os.environ.get("HA_URL", "").strip().rstrip("/")
    token = os.environ.get("HA_TOKEN", "").strip()
    if not url or not token:
        return None
    try:
        minutes = max(5, int(os.environ.get("HA_PUSH_MINUTES", DEFAULT_MINUTES)))
    except ValueError:
        minutes = DEFAULT_MINUTES
    return url, token, minutes


def slug(name: str) -> str:
    """'Mērsrags (ezers)' -> 'mersrags_ezers'; HA object ids are [a-z0-9_]."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_") or "spot"


def _point_now(points: list, now: datetime):
    """The forecast hour containing `now`, else the nearest one."""
    for p in points:
        if p.time <= now < p.time + timedelta(hours=1):
            return p
    return min(points, key=lambda p: abs(p.time - now)) if points else None


def _window(w) -> dict:
    return {
        "start": w.start.isoformat(timespec="minutes"),
        "end": w.end.isoformat(timespec="minutes"),
        "min": round(w.min_speed, 1),
        "max": round(w.max_speed, 1),
        "gust": round(w.max_gust, 1),
        "direction": compass(w.direction),
        "direction_deg": round(w.direction),
        "rain_mm": round(w.rain_mm, 1),
        "foil_only": w.foil_only,
    }


def spot_state(result, now: datetime, unit: str) -> dict:
    spot = result.spot
    label = config.UNIT_LABELS.get(unit, unit)
    attrs = {
        "friendly_name": f"Kite {spot.name}",
        "icon": "mdi:kitesurfing",
        "spot": spot.name,
        "latitude": spot.lat,
        "longitude": spot.lon,
        "min_wind": spot.min_wind,
        "max_wind": spot.max_wind,
        "updated_at": now.isoformat(timespec="seconds"),
    }
    if result.error:
        attrs["error"] = result.error
        return {"state": "unavailable", "attributes": attrs}

    ahead = clip_past(result.windows, now)
    today = clip_to_day(ahead, now)
    rideable_now = any(w.start <= now < w.end and not w.foil_only for w in ahead)
    foil_now = any(w.start <= now < w.end and w.foil_only for w in ahead)
    if rideable_now:
        verdict = "now"
    elif any(not w.foil_only for w in today):
        verdict = "today"
    elif today:
        verdict = "foil"
    elif ahead:
        verdict = "later"
    else:
        verdict = "none"

    point = _point_now(result.points, now)
    attrs.update({
        "unit_of_measurement": label,
        "device_class": "wind_speed",
        "state_class": "measurement",
        "verdict": verdict,           # now | today | foil | later | none
        "rideable_now": rideable_now,
        "foil_now": foil_now,
        "gusts": round(point.gusts, 1) if point else None,
        "direction": compass(point.direction) if point else None,
        "direction_deg": round(point.direction) if point else None,
        "next_window": _window(ahead[0]) if ahead else None,
        "windows_today": [_window(w) for w in today],
        "windows": [_window(w) for w in ahead[:MAX_WINDOWS]],
    })
    return {"state": round(point.speed, 1) if point else "unknown", "attributes": attrs}


def summary_state(results: list, now: datetime) -> dict:
    states = {r.spot.name: spot_state(r, now, "")["attributes"].get("verdict") for r in results}
    good = [name for name, v in states.items() if v in ("now", "today")]
    return {
        "state": len(good),
        "attributes": {
            "friendly_name": "Kite spots rideable today",
            "icon": "mdi:kitesurfing",
            "unit_of_measurement": "spots",
            "rideable_today": good,
            "verdicts": states,
            "entities": [f"sensor.kite_{slug(r.spot.name)}" for r in results],
            "updated_at": now.isoformat(timespec="seconds"),
        },
    }


async def push(settings=None) -> int:
    """One check + push. Returns the number of sensors written."""
    ha = ha_settings()
    if ha is None:
        return 0
    url, token, _ = ha
    settings = settings or config.load_settings()
    spots = config.load_spots(settings)
    results = await gather_results(spots, settings)
    now = datetime.now(ZoneInfo(settings.timezone))

    bodies = {f"sensor.kite_{slug(r.spot.name)}": spot_state(r, now, settings.wind_unit)
              for r in results}
    bodies["sensor.kite_spots"] = summary_state(results, now)

    written = 0
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=10) as client:
        for entity_id, body in bodies.items():
            try:
                resp = await client.post(f"{url}/api/states/{entity_id}", json=body, headers=headers)
                resp.raise_for_status()
                written += 1
            except httpx.HTTPError as exc:
                log.warning("HA push of %s failed: %s", entity_id, exc)
    return written


async def ha_job(context) -> None:
    try:
        n = await push()
        log.info("HA push: %d sensor(s) updated", n)
    except Exception:  # a failed push must never take the bot down
        log.exception("HA push failed")

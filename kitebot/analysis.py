"""Pure logic: deciding which forecast hours are rideable and grouping them
into contiguous kiteable windows. Wind speeds are unit-agnostic — thresholds
and forecast values just need to share the same unit."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import atan2, cos, degrees, radians, sin

COMPASS = [
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
]

# 45°-wide sectors centred on the 8 main compass points; index 0 = N, 1 = NE, …
# Used by the direction-toggle buttons in the Telegram UI.
DIRECTION_SECTORS = [
    [337.5, 22.5], [22.5, 67.5], [67.5, 112.5], [112.5, 157.5],
    [157.5, 202.5], [202.5, 247.5], [247.5, 292.5], [292.5, 337.5],
]


@dataclass
class HourPoint:
    time: datetime          # timezone-aware, local time at the spot
    speed: float            # mean wind speed at 10 m, in the configured unit
    gusts: float            # gust speed at 10 m
    direction: float        # meteorological: degrees the wind blows FROM
    rain: float = 0.0       # precipitation for the hour, mm
    temp: "float | None" = None        # air temperature at 2 m, °C
    snow_depth: "float | None" = None  # snow on the ground, cm


@dataclass
class Window:
    start: datetime
    end: datetime           # exclusive: last rideable hour + 1 h
    min_speed: float
    max_speed: float
    max_gust: float
    direction: float        # circular mean over the window
    rain_mm: float = 0.0    # total precipitation over the window
    foil_only: bool = False  # too light for the spot, enough for a foil kite
    temp: "float | None" = None     # mean air temperature over the window, °C
    snow_cm: "float | None" = None  # thinnest snow cover during the window, cm
    ice_cm: "float | None" = None   # lake ice that day (snowkite spots on a lake)

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600


def clip_past(windows: list, now: datetime) -> list:
    """Drop windows that already ended; trim a running window to start now
    (rain prorated to the remaining share). `now` must be timezone-aware."""
    out = []
    for w in windows:
        if w.end <= now:
            continue
        if w.start < now:
            local_now = now.astimezone(w.start.tzinfo).replace(second=0, microsecond=0)
            fraction = (w.end - local_now) / (w.end - w.start)
            w = replace(w, start=local_now, rain_mm=w.rain_mm * fraction)
        out.append(w)
    return out


def clip_to_day(windows: list, day_ref: datetime) -> list:
    """Windows whose start falls on the same calendar day as `day_ref`,
    compared in `day_ref`'s timezone. Powers the today-only daily digest."""
    tz = day_ref.tzinfo
    today = day_ref.date()
    return [w for w in windows if w.start.astimezone(tz).date() == today]


DRY_MM_PER_HOUR = 0.5  # up to this average intensity still counts as "dry"


def dry_windows(windows: list, mm_per_hour: float = DRY_MM_PER_HOUR) -> list:
    """Windows without meaningful rain; a light drizzle does not count."""
    return [w for w in windows if w.rain_mm <= mm_per_hour * w.hours]


def warm_windows(windows: list, min_temp: "float | None") -> list:
    """Drop windows whose mean temperature is `min_temp` °C or colder — no
    water kiting in a frost. Windows without temperature data stay."""
    if min_temp is None:
        return windows
    return [w for w in windows if w.temp is None or w.temp > min_temp]


def compass(deg: float) -> str:
    return COMPASS[int(deg / 22.5 + 0.5) % 16]


def in_sectors(deg: float, sectors: list) -> bool:
    """True if `deg` falls in any [lo, hi] sector. A sector with lo > hi wraps
    through north (e.g. [290, 20]). An empty sector list means any direction."""
    if not sectors:
        return True
    deg = deg % 360
    for lo, hi in sectors:
        if lo <= hi:
            if lo <= deg <= hi:
                return True
        elif deg >= lo or deg <= hi:
            return True
    return False


def toggles_from_sectors(sectors: list) -> list:
    """Which of the 8 main directions are allowed by `sectors` (by centre degree)."""
    return [in_sectors(i * 45, sectors) for i in range(8)]


def _covered_octants(sector: list) -> list:
    """Indices of the 8 main directions whose centre falls inside `sector`."""
    return [i for i in range(8) if in_sectors(i * 45, [sector])]


def sector_span(lo: float, hi: float) -> float:
    """Width of a [lo, hi] sector in degrees, wrapping through north."""
    return (hi - lo) % 360 or 360.0


def narrowed_bounds(index: int, sectors: list) -> "tuple | None":
    """(lo, hi) when direction `index` is allowed by a sector strictly narrower
    than its full 45° octant, else None.

    Lets the UI say that "west" here means 265°–293°, so a hand-tuned spot does
    not look identical to one using the plain octant.
    """
    octant = list(DIRECTION_SECTORS[index])
    width = sector_span(*octant)
    for sector in sectors:
        sector = list(sector)
        if index not in _covered_octants(sector) or sector == octant:
            continue
        offset = (sector[0] - octant[0]) % 360
        if offset + sector_span(*sector) <= width + 1e-9:
            return sector[0], sector[1]
    return None


def _keep_sector(index: int, current: list, toggles: list) -> "list | None":
    """The existing sector that owns direction `index`, if it can be kept as is.

    A sector owns a direction when it covers that direction's centre — the same
    test `toggles_from_sectors` uses, so what the buttons show and what gets
    preserved never disagree. It can only be kept when every direction it
    covers is still on; otherwise keeping it would silently re-allow a
    direction the user just switched off.
    """
    for sector in current:
        covered = _covered_octants(sector)
        if index in covered and all(toggles[i] for i in covered):
            return list(sector)
    return None


def sectors_from_toggles(toggles: list, current: "list | None" = None) -> list:
    """Rebuild the sector list from the 8 direction toggles.

    Pass the spot's existing sectors as `current` to preserve hand-tuned
    bounds. A spot may narrow a direction below its 45° octant — e.g. a
    north-facing beach allowing [265, 292.5] instead of the full west octant
    [247.5, 292.5], so that side-offshore wind never counts as rideable — and
    that narrowing must survive toggling an unrelated direction. Only newly
    enabled directions get the full octant.
    """
    out: list = []
    for i, on in enumerate(toggles):
        if not on:
            continue
        sector = _keep_sector(i, current or [], toggles) or list(DIRECTION_SECTORS[i])
        if sector not in out:
            out.append(sector)
    return out


def circular_mean(degs: list) -> float:
    x = sum(cos(radians(d)) for d in degs)
    y = sum(sin(radians(d)) for d in degs)
    mean = degrees(atan2(y, x)) % 360
    # a tiny negative atan2 result rounds to exactly 360.0 under % 360
    return mean if mean < 360 else 0.0


def _rideable(point: HourPoint, spot, day_start: int, day_end: int,
              min_wind: "float | None" = None) -> bool:
    """min_wind overrides the spot's lower limit (the foil threshold)."""
    low = spot.min_wind if min_wind is None else min_wind
    return (
        day_start <= point.time.hour < day_end
        and low <= point.speed <= spot.max_wind
        and in_sectors(point.direction, spot.good_directions)
    )


def _window_from(segment: list) -> Window:
    temps = [p.temp for p in segment if p.temp is not None]
    snow = [p.snow_depth for p in segment if p.snow_depth is not None]
    return Window(
        start=segment[0].time,
        end=segment[-1].time + timedelta(hours=1),
        min_speed=min(p.speed for p in segment),
        max_speed=max(p.speed for p in segment),
        max_gust=max(p.gusts for p in segment),
        direction=circular_mean([p.direction for p in segment]),
        rain_mm=sum(p.rain for p in segment),
        temp=sum(temps) / len(temps) if temps else None,
        # a gap in the snow data counts as no snow: never promise what we can't see
        snow_cm=min(snow) if len(snow) == len(segment) else None,
    )


def _close_run(run: list, min_hours: int, band: float) -> list:
    """Turn a contiguous rideable run into report windows, splitting whenever
    the wind spread within one window would exceed `band` — different wind
    strengths mean different kite sizes, so they deserve separate lines."""
    if len(run) < max(1, min_hours):
        return []
    segments: list = []
    segment = [run[0]]
    lo = hi = run[0].speed
    for point in run[1:]:
        new_lo, new_hi = min(lo, point.speed), max(hi, point.speed)
        if band > 0 and new_hi - new_lo > band:
            segments.append(segment)
            segment = [point]
            lo = hi = point.speed
        else:
            segment.append(point)
            lo, hi = new_lo, new_hi
    segments.append(segment)
    return [_window_from(s) for s in segments]


def _windows_in(good: list, min_hours: int, band: float) -> list:
    windows: list = []
    run: list = []
    for point in good:
        if run and point.time - run[-1].time != timedelta(hours=1):
            windows.extend(_close_run(run, min_hours, band))
            run = []
        run.append(point)
    windows.extend(_close_run(run, min_hours, band))
    return windows


def find_windows(points: list, spot, *, min_hours: int, day_start: int, day_end: int,
                 band: float = 3.0, foil_min: float = 0.0) -> list:
    """Group consecutive rideable hours into windows of at least `min_hours`.

    Windows never span days because the day_start/day_end filter breaks the
    hourly sequence overnight. `band` caps the wind spread reported as one
    window (0 disables splitting).

    `foil_min` above 0 (and below the spot's min_wind) adds foil-only windows:
    hours outside the regular windows that a foil kite (Flysurfer and the like)
    still rides from `foil_min` up — mostly wind just under the spot's limit,
    plus regular hours too scattered to form a window of their own. Same
    direction, daylight and `min_hours` rules; never split by `band`.
    """
    good = [p for p in points if _rideable(p, spot, day_start, day_end)]
    windows = _windows_in(good, min_hours, band)
    if not 0 < foil_min < spot.min_wind:
        return windows
    covered = {p.time for p in good for w in windows if w.start <= p.time < w.end}
    light = [p for p in points if p.time not in covered
             and _rideable(p, spot, day_start, day_end, min_wind=foil_min)]
    foil = [replace(w, foil_only=True) for w in _windows_in(light, min_hours, 0)]
    return sorted(windows + foil, key=lambda w: w.start)

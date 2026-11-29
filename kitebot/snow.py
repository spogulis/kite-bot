"""Snowkite forecast: the snowkite spots (data/snow_spots.yaml), kept apart
from the water spots.

A snowkite window is a normal wind window (same wind/direction/daylight rules)
that also has a thick enough snow cover the whole time, and — on a frozen-lake
spot — enough ice that day. Spots without that show nothing at all in the
morning post.

Snow depth comes straight from the forecast model (Open-Meteo `snow_depth`).
No weather API forecasts lake ice, so it is estimated from the daily mean air
temperatures of the last three months with Stefan's law (thickness grows with
the square root of accumulated frost degree-days), deliberately on the thin
side, and melted away on thaw days. A measured thickness (/ledus) replaces the
estimate from its day on.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import date

import httpx

from .analysis import find_windows
from .checker import REQUEST_STAGGER_S
from .config import Settings, effective_band, effective_foil_min
from .forecast import ForecastError, INTERACTIVE_DELAYS, ROBUST_DELAYS, fetch_daily_temps, fetch_hours
from .messages import SpotResult

log = logging.getLogger(__name__)

# Stefan's law, h[cm] = K * sqrt(frost degree-days). K ≈ 2.7 for bare ice
# under wind; a snow blanket insulates it — and snowkite spots are snowy by
# definition — so the low end of the snow-covered range keeps the estimate on
# the safe side.
ICE_GROWTH_K = 1.7
# Thaw: cm of ice lost per positive degree-day (a generous melt rate, also on
# the safe side).
ICE_MELT_CM_PER_DEGREE_DAY = 1.0
# A lake first has to cool down before it freezes: this many frost
# degree-days in a row are spent on that before ice starts to grow.
FREEZE_UP_DEGREE_DAYS = 10.0


def min_snow(spot, settings: Settings) -> float:
    return settings.snow_min_depth_cm if spot.min_snow_cm is None else spot.min_snow_cm


def min_ice(spot, settings: Settings) -> float:
    return settings.snow_min_ice_cm if spot.min_ice_cm is None else spot.min_ice_cm


def estimate_ice(daily: list, measured_cm: "float | None" = None,
                 measured_on: "date | None" = None) -> dict:
    """{date: ice thickness in cm at the START of that day} from
    [(date, mean °C)] in date order. A measurement resets the thickness to
    the measured value on its day; days before it keep the plain estimate."""
    out: dict = {}
    ice = 0.0
    chill = 0.0  # frost degree-days spent cooling open water
    for day, mean in daily:
        if measured_on is not None and measured_cm is not None and day == measured_on:
            ice = max(0.0, measured_cm)
            chill = FREEZE_UP_DEGREE_DAYS
        out[day] = round(ice, 1)
        if mean < 0:
            frost = -mean
            if ice <= 0 and chill < FREEZE_UP_DEGREE_DAYS:
                used = min(frost, FREEZE_UP_DEGREE_DAYS - chill)
                chill += used
                frost -= used
            if frost > 0:
                ice = (ice ** 2 + ICE_GROWTH_K ** 2 * frost) ** 0.5
        else:
            ice = max(0.0, ice - ICE_MELT_CM_PER_DEGREE_DAY * mean)
            if ice <= 0:
                chill = max(0.0, chill - mean)  # the water warms up again
    return out


def _measured(spot) -> tuple:
    if spot.ice_cm is None or not spot.ice_date:
        return None, None
    try:
        return spot.ice_cm, date.fromisoformat(spot.ice_date)
    except ValueError:
        return None, None


def snow_windows(windows: list, spot, settings: Settings, ice_by_day: "dict | None") -> list:
    """Keep the windows with enough snow (and ice on a lake), annotated."""
    out = []
    for w in windows:
        if w.snow_cm is None or w.snow_cm < min_snow(spot, settings):
            continue
        if spot.lake:
            ice = (ice_by_day or {}).get(w.start.date())
            if ice is None or ice < min_ice(spot, settings):
                continue
            w = replace(w, ice_cm=ice)
        out.append(w)
    return out


async def gather_snow_results(spots: list, settings: Settings, robust: bool = False,
                              stagger: float = REQUEST_STAGGER_S) -> list:
    """SpotResults with only the snowkite-ready windows. `points` keeps the
    hourly forecast, so callers can say why a spot stays empty."""
    delays = ROBUST_DELAYS if robust else INTERACTIVE_DELAYS
    async with httpx.AsyncClient() as client:

        async def check(index: int, spot) -> SpotResult:
            if stagger:
                await asyncio.sleep(index * stagger)
            # snow depth is a land quantity, so a snow spot always reads the land cell
            # (on a frozen lake the water cell would report no snow at all)
            model = spot.model or settings.default_model
            try:
                points = await fetch_hours(client, replace(spot, cell_selection="land"),
                                           settings.forecast_days, settings.wind_unit,
                                           model=model, delays=delays)
                ice = None
                if spot.lake:
                    daily = await fetch_daily_temps(client, spot, settings.forecast_days)
                    ice = estimate_ice(daily, *_measured(spot))
            except ForecastError as exc:
                log.warning("snow forecast for %s failed: %s", spot.name, exc)
                return SpotResult(spot=spot, error=str(exc))
            windows = find_windows(
                points, spot,
                min_hours=settings.min_window_hours,
                day_start=settings.day_start_hour,
                day_end=settings.day_end_hour,
                band=effective_band(settings),
                foil_min=effective_foil_min(settings),
            )
            return SpotResult(spot=spot, windows=snow_windows(windows, spot, settings, ice),
                              points=points, ice=ice)

        return list(await asyncio.gather(*(check(i, s) for i, s in enumerate(spots))))

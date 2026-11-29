"""Building the Telegram messages (HTML parse mode).

All user-facing text is Latvian; wind directions are written out in words.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from .analysis import DIRECTION_SECTORS, Window, clip_to_day, warm_windows
from .config import UNIT_LABELS, Settings, Spot

TELEGRAM_LIMIT = 4000  # hard limit is 4096; keep headroom

WEEKDAYS_LV = ["Pr", "Ot", "Tr", "Ce", "Pk", "Se", "Sv"]

# genitive, for "… vējš" in forecast lines; index 0 = N, 1 = NE, …
DIRECTION_WORDS_LV = [
    "ziemeļu", "ziemeļaustrumu", "austrumu", "dienvidaustrumu",
    "dienvidu", "dienvidrietumu", "rietumu", "ziemeļrietumu",
]
# nominative, for buttons and spot descriptions
DIRECTION_LABELS_LV = [
    "Ziemeļi", "Ziemeļaustrumi", "Austrumi", "Dienvidaustrumi",
    "Dienvidi", "Dienvidrietumi", "Rietumi", "Ziemeļrietumi",
]


@dataclass
class SpotResult:
    spot: Spot
    windows: list = field(default_factory=list)
    error: "str | None" = None
    points: list = field(default_factory=list)  # the hourly forecast the windows came from
    ice: "dict | None" = None  # snowkite lake spots: {date: estimated ice cm}


def any_windows(results: list) -> bool:
    return any(r.windows for r in results)


def today_windows(results: list, settings: Settings) -> list:
    """Same results with only today's windows kept (spot-local calendar day,
    in the digest timezone). The daily digest is deliberately today-only, and
    skips windows at or below daily_min_temp (no water kiting in a frost)."""
    now = datetime.now(ZoneInfo(settings.timezone))
    return [SpotResult(spot=r.spot, error=r.error,
                       windows=warm_windows(clip_to_day(r.windows, now), settings.daily_min_temp))
            for r in results]


def unit_label(unit: str) -> str:
    return UNIT_LABELS.get(unit, unit)


def direction_word(deg: float) -> str:
    return DIRECTION_WORDS_LV[int(deg / 45 + 0.5) % 8] + " vējš"


def _fmt(value: float) -> str:
    return str(round(value))


def _day_lv(dt) -> str:
    return f"{WEEKDAYS_LV[dt.weekday()]} {dt:%d.%m}"


def rain_note(rain_mm: float) -> str:
    """' · 🌧 2,4 mm' when meaningful rain falls inside the window, else ''."""
    if rain_mm < 0.2:
        return ""
    return " · 🌧 " + f"{rain_mm:.1f}".replace(".", ",") + " mm"


FOIL_NOTE_LV = "tikai ar matraci"


def format_window(w: Window, label: str) -> str:
    if round(w.min_speed) == round(w.max_speed):
        speed = f"{_fmt(w.min_speed)} {label}"
    else:
        speed = f"{_fmt(w.min_speed)}–{_fmt(w.max_speed)} {label}"
    return (
        f"✅ {_day_lv(w.start)} · {w.start:%H:%M}–{w.end:%H:%M} · "
        f"{speed} (brāzmas {_fmt(w.max_gust)}) · {direction_word(w.direction)}"
        f"{rain_note(w.rain_mm)}"
        f"{' · ' + FOIL_NOTE_LV if w.foil_only else ''}"
    )


def describe_directions(sectors: list) -> str:
    """Name each sector that is a plain octant, spell out the rest in degrees.

    Mixing the two matters for hand-tuned spots: a spot allowing north, east and
    a narrowed 265°–293° west reads as "Ziemeļi, Austrumi, 265°–293°" rather
    than dropping every name the moment one sector is custom.
    """
    if not sectors:
        return "jebkurš virziens"
    blocks = [list(b) for b in DIRECTION_SECTORS]
    parts = []
    for sector in sectors:
        sector = list(sector)
        if sector in blocks:
            parts.append(DIRECTION_LABELS_LV[blocks.index(sector)])
        else:
            parts.append(f"{round(sector[0])}°–{round(sector[1])}°")
    return ", ".join(parts)


def describe_spot(spot: Spot, label: str) -> str:
    extra = "" if spot.cell_selection == "land" else f" · {spot.cell_selection}"
    if spot.model:
        extra += f" · {spot.model.split('_')[0]}"
    return (
        f"<b>{html.escape(spot.name)}</b> · {spot.lat:.4f}, {spot.lon:.4f} · "
        f"{_fmt(spot.min_wind)}–{_fmt(spot.max_wind)} {label} · "
        f"{describe_directions(spot.good_directions)}{extra}"
    )


def _days_lv(days: int) -> str:
    return "šodienai" if days == 1 else f"nākamās {days} dienas"


NO_WIND_LV = "Nevienā spotā nav braucama vēja."


def build_digest(results: list, settings: Settings, title: str = "Kaita prognoze",
                 day_span: "int | None" = None, header: bool = True,
                 windy_only: bool = False) -> str:
    """header=False drops the title line; windy_only leaves out spots with
    nothing rideable (spots whose forecast failed still show)."""
    label = unit_label(settings.wind_unit)
    span = settings.forecast_days if day_span is None else day_span
    head = [f"🪁 <b>{html.escape(title)}</b> · {_days_lv(span)}"] if header else []
    if results and not any(r.windows or r.error for r in results):
        return "\n\n".join(head + [NO_WIND_LV])
    if windy_only:
        results = [r for r in results if r.windows or r.error]
    blocks = head
    for r in results:
        lines = [f"<b>{html.escape(r.spot.name)}</b>"]
        if r.error:
            lines.append("⚠️ prognozi šobrīd neizdevās iegūt")
        elif r.windows:
            lines.extend(format_window(w, label) for w in r.windows)
        else:
            lines.append("— braucama vēja nav")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


SNOW_TITLE_LV = "Sniega kaita prognoze"
SNOW_SECTION_LV = "❄️ <b>Sniega kaits</b>"
NO_SNOW_LV = "Nevienā sniega kaita spotā šobrīd nav braucamu apstākļu."
ICE_WARNING_LV = ("🧊 Ledus biezums ir aprēķins no gaisa temperatūrām, ja nav mērīts — "
                  "pirms iziešanas uz ezera pārbaudi ledu pats!")


def _cm(value: float) -> str:
    return f"{round(value)} cm"


def format_snow_window(w: Window, label: str, spot) -> str:
    line = format_window(w, label)
    if w.snow_cm is not None:
        line += f" · ❄️ {_cm(w.snow_cm)}"
    if w.ice_cm is not None:
        measured = bool(getattr(spot, "ice_date", "")) and w.start.date().isoformat() == spot.ice_date
        line += f" · 🧊 {'' if measured else '~'}{_cm(w.ice_cm)}"
    return line


def snow_reason(result: SpotResult, settings: Settings) -> str:
    """Why a snowkite spot has no window: snow first, then ice, then wind."""
    from .snow import min_ice, min_snow  # snow imports messages; keep it lazy

    spot = result.spot
    depths = [p.snow_depth for p in result.points if p.snow_depth is not None]
    need_snow = min_snow(spot, settings)
    if not depths:
        return "— prognozē nav sniega datu"
    if max(depths) < need_snow:
        return f"— par maz sniega ({_cm(max(depths))}, vajag {_cm(need_snow)})"
    if spot.lake:
        days = {p.time.date() for p in result.points}
        ice = [v for d, v in (result.ice or {}).items() if d in days]
        need_ice = min_ice(spot, settings)
        if not ice or max(ice) < need_ice:
            have = f"~{_cm(max(ice))}, " if ice else ""
            return f"— ledus par plānu ({have}vajag {_cm(need_ice)})"
    return "— braucama vēja nav"


def build_snow_digest(results: list, settings: Settings, day_span: "int | None" = None,
                      header: bool = True, windy_only: bool = False) -> str:
    """The snowkite counterpart of build_digest. With windy_only (the morning
    post) spots without a window are left out and an empty result is ''."""
    label = unit_label(settings.wind_unit)
    span = settings.forecast_days if day_span is None else day_span
    if windy_only:
        results = [r for r in results if r.windows]
        if not results:
            return ""
    blocks = ([f"❄️🪁 <b>{SNOW_TITLE_LV}</b> · {_days_lv(span)}"] if header
              else [SNOW_SECTION_LV])
    if not any(r.windows for r in results):
        blocks.append(NO_SNOW_LV)
    for r in results:
        lines = [f"<b>{html.escape(r.spot.name)}</b>" + (" · 🧊 ezers" if r.spot.lake else "")]
        if r.error:
            lines.append("⚠️ prognozi šobrīd neizdevās iegūt")
        elif r.windows:
            lines.extend(format_snow_window(w, label, r.spot) for w in r.windows)
        else:
            lines.append(snow_reason(r, settings))
        blocks.append("\n".join(lines))
    if any(w.ice_cm is not None for r in results for w in r.windows):
        blocks.append(ICE_WARNING_LV)
    return "\n\n".join(blocks)


def describe_snow_spot(spot, label: str, settings: Settings) -> str:
    from .snow import min_ice, min_snow

    text = describe_spot(spot, label) + f" · ❄️ ≥{_cm(min_snow(spot, settings))}"
    if spot.lake:
        text += f" · 🧊 ezers, ledus ≥{_cm(min_ice(spot, settings))}"
        if spot.ice_cm is not None and spot.ice_date:
            day = datetime.fromisoformat(spot.ice_date)
            text += f" (mērīts {_cm(spot.ice_cm)} {day:%d.%m})"
    return text


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list:
    """Split on blank lines so each Telegram message stays under the length cap."""
    if len(text) <= limit:
        return [text]
    parts: list = []
    current = ""
    for block in text.split("\n\n"):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) > limit and current:
            parts.append(current)
            current = block
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def to_plain(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))

"""Optional: the owner's own readiness for today, from life-signals (go / easy / rest and why).

Only to the chats in config.yaml `readiness_chats` (your own DM with the bot), only on mornings with wind,
as one short extra message after the forecast. Off unless LIFE_SIGNALS_URL and LIFE_SIGNALS_TOKEN are set in .env.
Any failure means no message: the forecast never waits on it.
"""

from __future__ import annotations

import html
import logging
import os

import httpx

log = logging.getLogger(__name__)

HEAD = {"go": "🟢 Tu esi gatavs: var braukt pilnu sesiju.",
        "easy": "🟡 Šodien mierīgāk",
        "rest": "🔴 Šodien labāk atpūties"}
REASON = {
    "illness_likely": "skaitļi rāda, ka, iespējams, sāc slimot",
    "illness_watch": "pirmās slimības pazīmes",
    "hrv_low": "HRV zem tava parastā",
    "rhr_high": "miera pulss virs tava parastā",
    "short_sleep": "gulēts mazāk par 6 h",
    "hard_yesterday": "vakar smags treniņš",
    "low_water": "vakar izdzerta mazāk nekā puse no ūdens mērķa",
}


def configured() -> bool:
    return bool(os.environ.get("LIFE_SIGNALS_URL") and os.environ.get("LIFE_SIGNALS_TOKEN"))


async def fetch(client: "httpx.AsyncClient | None" = None) -> "dict | None":
    if not configured():
        return None
    url = os.environ["LIFE_SIGNALS_URL"].rstrip("/") + "/api/readiness"
    headers = {"Authorization": f"Bearer {os.environ['LIFE_SIGNALS_TOKEN']}"}
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.get(url, headers=headers)
        else:
            r = await client.get(url, headers=headers, timeout=8)
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("readiness: life-signals not reachable: %s", exc)
        return None
    # life-signals answers {"data": {...}, "computed_at": ...}
    body = data.get("data") if isinstance(data, dict) else None
    return body if isinstance(body, dict) else None


def to_html(data: "dict | None", today: str) -> "str | None":
    """One line (or two), or None when there is nothing fresh for today."""
    if not data or data.get("date") != today or not data.get("fresh") or data.get("level") not in HEAD:
        return None
    level = data["level"]
    reasons = [REASON[r] for r in data.get("reasons") or [] if r in REASON]
    line = HEAD[level] if level == "go" or not reasons else f"{HEAD[level]}: {', '.join(reasons)}."
    notes = [REASON[n] for n in data.get("notes") or [] if n in REASON]
    if notes:
        line += "\nArī: " + ", ".join(notes) + "."
    return html.escape(line, quote=False)

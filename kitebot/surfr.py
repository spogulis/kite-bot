"""Surfr (thesurfr.app) client — unofficial.

Uses the same backend the community leaderboard site
(https://surfr-leaderboard.vercel.app) calls, with its public access token.
Entries are per-session, sorted by value, with user id/name/country, spot and
local timestamp. All four categories are per-session bests, not totals:
height (m), airtime (s), distance (m — the longest jump, not the distance
ridden), speed (km/h). A session with no jumps is on the speed board only. Undocumented API — treat every call as best-effort.
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx

from .woo import get_json, normalize

API_URL = "https://kiter-271715.appspot.com/leaderboards/list/{category}/{period}/{page}"

# Public token shipped with the community leaderboard site; override with
# `surfr_token` in config.yaml if Surfr requests start failing.
DEFAULT_TOKEN = "e16a0f15-67c5-4306-81a5-0c554a55a222"

PAGE_SIZE = 30
# Day scans have no page cap: boards are sorted by value, so any cap drops the
# lowest sessions first. 2026-10-09 had 3732 sessions and the old 100-page cap
# lost a tracked rider's 2.8 m jump on page 112.
MAX_SEARCH_PAGES = 700   # a week is ~5-8k sessions, a month ~20k+

log = logging.getLogger(__name__)


class SurfrError(Exception):
    pass


async def _page(client: httpx.AsyncClient, token: str, category: str, period: str,
                page: int, date_from: "str | None" = None, date_to: "str | None" = None) -> list:
    params = {"accesstoken": token}
    if date_from and date_to:
        params.update({"from": date_from, "to": date_to})
    try:
        data = await get_json(
            client, API_URL.format(category=category, period=period, page=page),
            params=params, timeout=30)
    except (httpx.HTTPError, ValueError) as exc:
        raise SurfrError(f"Surfr request failed: {exc}") from exc
    if isinstance(data, dict):  # {"error": ...}
        raise SurfrError(f"Surfr returned an error: {str(data)[:200]}")
    return data


async def _scan(client, token, category, period, on_item, max_pages=None,
                date_from=None, date_to=None) -> None:
    """Walk leaderboard pages (batches of 10) until an empty page, or the cap
    when one is given.

    A page repeating one already seen also ends the walk, with a warning: the
    API is undocumented, and if it ever ignored the page number an uncapped
    walk would otherwise never finish and hang the morning job.
    """
    seen: set = set()
    start = 0
    while max_pages is None or start < max_pages:
        stop = start + 10 if max_pages is None else min(start + 10, max_pages)
        pages = await asyncio.gather(*(
            _page(client, token, category, period, p, date_from, date_to)
            for p in range(start, stop)))
        for number, page in enumerate(pages, start):
            if not page:
                return
            key = json.dumps(page, sort_keys=True)
            if key in seen:
                log.warning("Surfr %s/%s page %d repeats an earlier page; stopping",
                            category, period, number)
                return
            seen.add(key)
            for item in page:
                on_item(item)
        start = stop
    log.warning("Surfr %s/%s scan truncated at %d pages", category, period, max_pages)


def _item_user(item: dict) -> tuple:
    user = item.get("user") or {}
    return str(user.get("id") or ""), str(user.get("name") or "?")


async def day_stats(token: str, date_str: str, rider_ids: set) -> dict:
    """{rider_id: {"height_m", "jump_distance_m", "speed_kmh", "spot_name",
    "spot_country"}} for one local date.

    Entries are per-session; a rider's best session value wins. Every entry
    names its spot and the spot's country. Pages come sorted by value and the
    height board is scanned first, so the spot kept is where the rider's
    highest jump happened. Note there is no ridden distance here: Surfr's
    "distance" leaderboard is the longest single jump in metres, and its API
    exposes no session totals. Nor is there a kite — entries carry only the
    board type, and session details need a signed-in user's token.
    The speed board is read last: a session without a single jump (cruising,
    foiling) appears on no other board, and was missed until 2026-12 (a
    rider's Sunday at Zvejniekciems never reached the recap).
    """
    stats: dict = {}

    def collect(field):
        def on_item(item):
            rider_id, _ = _item_user(item)
            if rider_id in rider_ids:
                value = float(item.get("value") or 0)
                entry = stats.setdefault(rider_id, {})
                entry[field] = max(entry.get(field, 0), value)
                spot = str(item.get("spotName") or "").strip()
                if spot and not entry.get("spot_name"):
                    entry["spot_name"] = spot
                    entry["spot_country"] = str(item.get("spotCountry") or "").strip()
        return on_item

    async with httpx.AsyncClient() as client:
        await _scan(client, token, "height", "custom", collect("height_m"),
                    date_from=date_str, date_to=date_str)
        await _scan(client, token, "distance", "custom", collect("jump_distance_m"),
                    date_from=date_str, date_to=date_str)
        await _scan(client, token, "speed", "custom", collect("speed_kmh"),
                    date_from=date_str, date_to=date_str)
    return stats


async def find_riders(token: str, query: str, limit: int = 6) -> list:
    """Search riders by name, first in this week's sessions, then this month's.

    Returns [{"rider_id", "name", "country", "best_height_m"}]; entries are
    sorted by value, so a rider's first appearance is their window best.
    """
    needle = normalize(query)
    if not needle:
        return []
    found: dict = {}

    def on_item(item):
        rider_id, name = _item_user(item)
        if not rider_id or rider_id in found or len(found) >= limit:
            return
        if needle in normalize(name):
            user = item.get("user") or {}
            found[rider_id] = {
                "rider_id": rider_id,
                "name": name,
                "country": str(user.get("country") or ""),
                "best_height_m": float(item.get("value") or 0),
            }

    async with httpx.AsyncClient() as client:
        for period in ("weekly", "monthly"):
            await _scan(client, token, "height", period, on_item, MAX_SEARCH_PAGES)
            if found:
                break
    return list(found.values())


class _AllFound(Exception):
    """Ends a board scan early once every tracked rider has turned up."""


async def range_best(token: str, date_from: str, date_to: str, rider_ids: set) -> dict:
    """{rider_id: {"height_m", "spot_name", "spot_country"}}: each rider's best
    jump between two local dates (inclusive), for the history backfill. The
    board is sorted by height, so a rider's first entry is their best, and the
    scan stops as soon as every rider has one."""
    stats: dict = {}

    def on_item(item):
        rider_id, _ = _item_user(item)
        if rider_id in rider_ids and rider_id not in stats:
            stats[rider_id] = {
                "height_m": float(item.get("value") or 0),
                "spot_name": str(item.get("spotName") or "").strip(),
                "spot_country": str(item.get("spotCountry") or "").strip(),
            }
            if len(stats) == len(rider_ids):
                raise _AllFound

    if rider_ids:
        async with httpx.AsyncClient() as client:
            try:
                await _scan(client, token, "height", "custom", on_item,
                            date_from=date_from, date_to=date_to)
            except _AllFound:
                pass
    return stats

"""MCP server: bearer token, JSON-RPC surface and the tools' text."""
from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

pytest.importorskip("aiohttp")

from kitebot import config, mcp, webapp  # noqa: E402
from kitebot.config import Settings  # noqa: E402

from test_webapp import ENGURE, RIGA, engure_day  # noqa: E402

TOKEN = "t" * 32
PROFILE = {"weight_kg": 85, "quiver": [12, 9, 7]}


def make_app(monkeypatch, profile=PROFILE):
    monkeypatch.setattr(config, "get_profile", lambda uid: profile)
    monkeypatch.setenv("MCP_PROFILE_USER", "1")
    today = datetime.now(RIGA).date()

    async def fetch(spots, settings):
        return [engure_day(today)]

    return mcp.build_app(TOKEN, webapp.ForecastCache(fetch=fetch), settings_loader=Settings,
                         spots_loader=lambda s: [ENGURE])


def rpc(method, params=None, mid=1):
    msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if mid is not None:
        msg["id"] = mid
    return msg


def run_client(app, steps):
    from aiohttp.test_utils import TestClient, TestServer

    async def go():
        async with TestClient(TestServer(app)) as client:
            return await steps(client)
    return asyncio.run(go())


AUTH = {"Authorization": "Bearer " + TOKEN}


def test_needs_the_token(monkeypatch):
    app = make_app(monkeypatch)

    async def steps(client):
        assert (await client.post("/mcp", json=rpc("ping"))).status == 401
        bad = {"Authorization": "Bearer " + "x" * 32}
        assert (await client.post("/mcp", json=rpc("ping"), headers=bad)).status == 401
        assert (await client.get("/mcp", headers=AUTH)).status == 405
        r = await client.post("/mcp", json=rpc("ping"), headers=AUTH)
        assert r.status == 200 and (await r.json())["result"] == {}
    run_client(app, steps)


def test_initialize_list_and_notification(monkeypatch):
    app = make_app(monkeypatch)

    async def steps(client):
        r = await client.post("/mcp", headers=AUTH,
                              json=rpc("initialize", {"protocolVersion": "2025-03-26"}))
        body = (await r.json())["result"]
        assert body["protocolVersion"] == "2025-03-26"
        assert body["capabilities"] == {"tools": {"listChanged": False}}
        r = await client.post("/mcp", headers=AUTH, json=rpc("notifications/initialized", mid=None))
        assert r.status == 202
        r = await client.post("/mcp", headers=AUTH, json=rpc("tools/list"))
        tools = (await r.json())["result"]["tools"]
        assert [t["name"] for t in tools] == ["kite_forecast", "kite_route", "kite_spots", "kite_riders"]
        assert all(t["annotations"]["readOnlyHint"] for t in tools)
        r = await client.post("/mcp", headers=AUTH, json=rpc("tools/call", {"name": "nope"}))
        assert (await r.json())["error"]["code"] == -32602
    run_client(app, steps)


def call(monkeypatch, name, args=None, profile=PROFILE):
    app = make_app(monkeypatch, profile)

    async def steps(client):
        r = await client.post("/mcp", headers=AUTH,
                              json=rpc("tools/call", {"name": name, "arguments": args or {}}))
        return (await r.json())["result"]
    result = run_client(app, steps)
    return result["content"][0]["text"], result["isError"]


def test_forecast_text(monkeypatch):
    text, err = call(monkeypatch, "kite_forecast", {"day": 0})
    assert not err
    assert "(today)" in text and "Wind in m/s" in text
    assert "## Engure — rideable 6–20 m/s" in text
    assert "10:00–14:00, 6–8 m/s, gusts 11, from NW 315°, dry, kite 12 m²" in text
    assert "because the wind turns off-sector: N 0°" in text
    assert "14 9/12 N off-sector" in text


def test_forecast_spot_filter_and_bad_day(monkeypatch):
    text, err = call(monkeypatch, "kite_forecast", {"spot": "zzz"})
    assert err and "No spot matches" in text
    text, err = call(monkeypatch, "kite_forecast", {"day": 5})
    assert err and "day must be 0–2" in text
    text, err = call(monkeypatch, "kite_forecast", {"spot": "engu"})
    assert not err and "Engure" in text


def test_route_text(monkeypatch):
    text, err = call(monkeypatch, "kite_route", {"day": 0, "from_home": True})
    assert not err
    assert "home not set" in text
    assert "Engure" in text or "no rideable wind" in text
    text, err = call(monkeypatch, "kite_route", {"max_km": 70})
    assert err and "max_km" in text


def test_spots_text_with_kites(monkeypatch):
    text, err = call(monkeypatch, "kite_spots")
    assert not err
    assert "- Engure: 6–20 m/s, good directions 247.5–337.5°" in text
    assert "User's kites (weight 85 kg):" in text and "- 12 m²:" in text
    text, _ = call(monkeypatch, "kite_spots", profile={})
    assert "not set" in text


def test_riders_text(monkeypatch):
    monkeypatch.setattr(config, "load_riders", lambda: [
        {"name": "A", "record_height_m": 9.0}, {"name": "B", "record_height_m": 12.0}])
    monkeypatch.setattr(config, "load_sessions", lambda: {"2026-11-20": [
        {"name": "A", "height_m": 9.0, "distance_km": 20.5, "kite": "9m X", "spot": "Here"}]})
    monkeypatch.setattr(config, "load_history", lambda: {})
    text, err = call(monkeypatch, "kite_riders")
    assert not err
    assert text.index("- B: 12 m") < text.index("- A: 9 m")
    assert "- 2026-11-20 A: jump 9 m, 20.5 km, kite 9m X, at Here" in text


def test_merge_sectors():
    slices = [[337.5, 22.5], [22.5, 67.5], [265, 292.5], [292.5, 337.5]]
    assert mcp.merge_sectors(slices) == [[265, 67.5]]
    assert mcp.merge_sectors([[337.5, 350], [175, 202.5], [202.5, 247.5]]) == [[175, 247.5], [337.5, 350]]
    assert mcp._sectors([[0, 180]]) == "0–180°"
    assert mcp._sectors([]) == "any direction"
    full = [[i * 45 - 22.5, i * 45 + 22.5] for i in range(8)]
    assert mcp._sectors(full) == "any direction"

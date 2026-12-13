from __future__ import annotations

import asyncio

import httpx

from kitebot import readiness

TODAY = "2026-07-01"


def data(**kw):
    return {"date": TODAY, "fresh": True, "level": "easy", "reasons": ["hrv_low", "short_sleep"], "notes": [], **kw}


def test_easy_with_reasons_in_latvian():
    s = readiness.to_html(data(), TODAY)
    assert s.startswith("🟡 Šodien mierīgāk: HRV zem tava parastā, gulēts mazāk par 6 h")


def test_go_and_note():
    s = readiness.to_html(data(level="go", reasons=[], notes=["low_water"]), TODAY)
    assert s.startswith("🟢") and "\nArī: vakar izdzerta" in s


def test_nothing_when_stale_or_missing():
    assert readiness.to_html(None, TODAY) is None
    assert readiness.to_html(data(date="2026-06-30"), TODAY) is None
    assert readiness.to_html(data(fresh=False), TODAY) is None
    assert readiness.to_html(data(level=None), TODAY) is None


def test_unknown_reason_codes_skipped():
    s = readiness.to_html(data(level="rest", reasons=["new_code"]), TODAY)
    assert s == "🔴 Šodien labāk atpūties"


def test_fetch_off_without_env(monkeypatch):
    monkeypatch.delenv("LIFE_SIGNALS_URL", raising=False)
    monkeypatch.delenv("LIFE_SIGNALS_TOKEN", raising=False)
    assert asyncio.run(readiness.fetch()) is None


def run_fetch(monkeypatch, handler):
    monkeypatch.setenv("LIFE_SIGNALS_URL", "http://ls:8110/")
    monkeypatch.setenv("LIFE_SIGNALS_TOKEN", "t")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await readiness.fetch(c)
    return asyncio.run(go())


def test_fetch_sends_token_and_path(monkeypatch):
    seen = {}

    def handler(req):
        seen["url"], seen["auth"] = str(req.url), req.headers["authorization"]
        return httpx.Response(200, json={"data": data(), "computed_at": "2026-07-01T05:00:00+00:00"})
    assert run_fetch(monkeypatch, handler)["level"] == "easy"
    assert seen == {"url": "http://ls:8110/api/readiness", "auth": "Bearer t"}


def test_fetch_failure_is_none(monkeypatch):
    assert run_fetch(monkeypatch, lambda req: httpx.Response(401)) is None
    assert run_fetch(monkeypatch, lambda req: httpx.Response(200, text="not json")) is None
    assert run_fetch(monkeypatch, lambda req: httpx.Response(200, json={"data": None})) is None


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None):
        self.sent.append((chat_id, text))


class Ctx:
    def __init__(self):
        self.bot = FakeBot()


class Res:
    def __init__(self, windows):
        self.windows = windows


def test_send_only_with_wind_and_chats(monkeypatch):
    from kitebot import handlers
    from kitebot.config import Settings

    async def fake_fetch():
        return data()
    monkeypatch.setattr(readiness, "fetch", fake_fetch)
    monkeypatch.setattr(readiness, "configured", lambda: True)
    monkeypatch.setattr(handlers, "_today", lambda s: __import__("datetime").date.fromisoformat(TODAY))
    s = Settings()
    s.readiness_chats = [42]
    ctx = Ctx()
    asyncio.run(handlers._send_readiness(ctx, s, [Res([])]))       # no wind: nothing
    assert ctx.bot.sent == []
    asyncio.run(handlers._send_readiness(ctx, s, [Res([1])]))
    assert ctx.bot.sent and ctx.bot.sent[0][0] == 42
    s.readiness_chats = []
    ctx = Ctx()
    asyncio.run(handlers._send_readiness(ctx, s, [Res([1])]))
    assert ctx.bot.sent == []

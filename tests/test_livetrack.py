"""Garmin LiveTrack: link and point parsing, mail filtering, the poll round
(post, pin, end) with a fake Garmin and a fake bot, and the Mini App API."""
from __future__ import annotations

import asyncio
import json
from email.message import EmailMessage
from types import SimpleNamespace

import pytest

from kitebot import config, livetrack
from kitebot.config import Settings, Spot, Subscription

SID = "0b6f3a2c-1d2e-4f50-8a9b-0c1d2e3f4a5b"
TOKEN = "AbC123xyz"
LINK = f"https://livetrack.garmin.com/session/{SID}/token/{TOKEN}"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SUBSCRIPTIONS_FILE", tmp_path / "subscriptions.json")
    monkeypatch.setattr(livetrack, "LIVETRACK_DIR", tmp_path / "livetrack")
    # one spot where the fake tracks ride, so the near-a-spot check passes by default
    monkeypatch.setattr(config, "load_spots", lambda settings=None: [Spot("Pludmale", 57.0, 24.0)])
    return tmp_path


def point(t_iso: str, lat: float, lon: float, speed=None, events=None) -> dict:
    fit = {"speedMetersPerSec": speed} if speed is not None else {}
    if events:
        fit["eventTypes"] = events
    return {"dateTime": t_iso, "position": {"lat": lat, "lon": lon}, "fitnessPointData": fit}


# --- parsing ----------------------------------------------------------------------

def test_find_links_html_escaped_and_deduplicated():
    body = (f'<a href="{LINK}?utm=1&amp;x=2">Skatīt</a> and again {LINK}\n'
            "https://livetrack.garmin.com/session/zzz/token/abc is not one")
    assert livetrack.find_links(body) == [(SID, TOKEN)]


def test_find_links_ignores_other_hosts():
    assert livetrack.find_links(f"https://evil.example/session/{SID}/token/{TOKEN}") == []


def test_parse_time_ms_handles_nanoseconds_and_numbers():
    assert livetrack.parse_time_ms("2026-06-01T10:00:00.123456789Z") == 1780308000123
    assert livetrack.parse_time_ms("2026-06-01T10:00:00Z") == 1780308000000
    assert livetrack.parse_time_ms(1780308000) == 1780308000000
    assert livetrack.parse_time_ms(1780308000123) == 1780308000123
    assert livetrack.parse_time_ms("not a time") is None


def test_parse_points_skips_bad_points_and_sees_end():
    payload = {"trackPoints": [
        point("2026-06-01T10:00:10Z", 57.1, 24.1, 5.5),
        point("2026-06-01T10:00:00Z", 57.0, 24.0),
        {"dateTime": "2026-06-01T10:00:20Z", "position": {"lat": 0, "lon": 0}},
        {"position": {"lat": 57.2, "lon": 24.2}},
        point("2026-06-01T10:00:30Z", 57.3, 24.3, events=["END"]),
    ]}
    points, ended = livetrack.parse_points(payload)
    assert [p[1] for p in points] == [57.0, 57.1, 57.3]
    assert points[1][3] == 5.5 and points[0][3] is None
    assert ended


def test_parse_points_accepts_plain_list_and_top_level_fields():
    points, ended = livetrack.parse_points(
        [{"timestamp": 1780308000000, "latitude": 57.0, "longitude": 24.0, "speed": 3}])
    assert points == [[1780308000000, 57.0, 24.0, 3.0]] and not ended


def test_merge_points_keeps_only_newer():
    have = [[1, 57, 24, None], [2, 57, 24, None]]
    assert livetrack.merge_points(have, [[2, 0, 0, None], [3, 1, 1, None]])[-1][0] == 3
    assert len(livetrack.merge_points(have, [[1, 0, 0, None]])) == 2


def test_stats_and_summary():
    # ~1.11 km due north in 5 minutes, watch speed peaks at 10 m/s
    pts = [[0, 57.0, 24.0, 2.0], [300_000, 57.01, 24.0, 10.0]]
    s = livetrack.stats(pts)
    assert 1100 < s["distance_m"] < 1120 and s["duration_s"] == 300 and s["max_speed"] == 10.0
    assert livetrack.summary_lv(pts) == "1,1 km · 5 min · max 36 km/h"


def test_stats_without_watch_speed_ignores_jitter():
    pts = [[0, 57.0, 24.0, None], [1000, 57.001, 24.0, None], [30_000, 57.002, 24.0, None]]
    assert livetrack.stats(pts)["max_speed"] == pytest.approx(222.4 / 30, rel=0.02)


def test_session_info_fallbacks():
    info = livetrack.session_info({"userDisplayName": "Rūdis", "start": "2026-06-01T10:00:00Z",
                                   "viewable": False})
    assert info == {"name": "Rūdis", "start": 1780308000000, "end": None, "viewable": False,
                    "types": []}


# --- mail -------------------------------------------------------------------------

def mail(sender: str, body: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = "LiveTrack"
    msg.set_content("plain part")
    msg.add_alternative(f"<html><body>{body}</body></html>", subtype="html")
    return msg.as_bytes()


def test_links_in_message_only_from_allowed_senders():
    senders = ("noreply@garmin.com",)
    good = mail("Garmin <noreply@garmin.com>", f'<a href="{LINK}">open</a>')
    assert livetrack.links_in_message(good, senders) == [(SID, TOKEN)]
    assert livetrack.links_in_message(mail("x@example.com", LINK), senders) == []


def test_mail_settings_need_all_three(monkeypatch):
    for k in ("LIVETRACK_IMAP_HOST", "LIVETRACK_IMAP_USER", "LIVETRACK_IMAP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    assert livetrack.mail_settings() is None
    monkeypatch.setenv("LIVETRACK_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("LIVETRACK_IMAP_USER", "bot@example.com")
    monkeypatch.setenv("LIVETRACK_IMAP_PASSWORD", "app-password")
    monkeypatch.setenv("LIVETRACK_SENDERS", "noreply@garmin.com, Other@Garmin.com")
    ms = livetrack.mail_settings()
    assert ms.port == 993 and ms.senders == ("noreply@garmin.com", "other@garmin.com")


# --- storage ----------------------------------------------------------------------

def test_add_session_once_and_public_view_hides_token():
    rec = livetrack.add_session(SID.upper(), TOKEN, "chat")
    assert rec["id"] == SID
    assert livetrack.add_session(SID, TOKEN, "mail") is None
    rec["points"] = [[1000, 57.0, 24.0, None], [2000, 57.1, 24.1, 4.0]]
    view = livetrack.public_view(rec, since=1000)
    assert "token" not in json.dumps(view) and TOKEN not in json.dumps(view)
    assert view["points"] == [[2000, 57.1, 24.1, 4.0]] and view["count"] == 2


def test_load_refuses_odd_ids():
    assert livetrack.load("../../etc/passwd") is None


def test_prune_keeps_live_sessions(monkeypatch):
    for i in range(4):
        rec = livetrack.add_session(f"{i:08x}-aaaa", TOKEN, "chat", now=1000 + i)
        rec["ended"] = i < 3
        livetrack.save(rec)
    livetrack.prune(keep=1)
    left = {r["id"] for r in livetrack.all_sessions()}
    assert left == {"00000003-aaaa", "00000002-aaaa"}


def test_targets_default_to_subscribed_groups():
    config._save_subscriptions([Subscription(-100, 7), Subscription(-100, 7), Subscription(55)])
    assert livetrack.targets(Settings()) == [(-100, 7)]
    assert livetrack.targets(Settings(livetrack_chats=[-5])) == [(-5, None)]


def test_map_markup_group_private_and_fallback():
    rec = {"id": SID, "token": TOKEN}
    s = Settings(webapp_url="https://kite.example.com", webapp_short_name="prognoze")
    group = livetrack.map_markup(s, -100, "KiteBot", rec, False).inline_keyboard[0][0]
    assert group.url == f"https://t.me/KiteBot/prognoze?startapp=live_{SID}"
    dm = livetrack.map_markup(s, 42, "KiteBot", rec, True).inline_keyboard[0][0]
    assert dm.web_app.url == f"https://kite.example.com/#/live/{SID}"
    assert dm.text == livetrack.MAP_BUTTON_DONE_LV
    bare = livetrack.map_markup(Settings(), -100, "KiteBot", rec, False).inline_keyboard[0][0]
    assert bare.url == LINK
    assert len(f"live_{SID}") <= 64  # Telegram's startapp limit


# --- poll round -------------------------------------------------------------------

class FakeGarmin:
    def __init__(self):
        self.info = {"name": "Rūdis", "start": 1_000, "end": None, "viewable": True,
                     "types": ["kiteboarding_v2"]}
        self.batches: list = []
        self.calls: list = []
        self.starts: list = []

    async def session(self, sid, token):
        return dict(self.info)

    async def points(self, sid, token, after, start=None):
        self.calls.append(after)
        self.starts.append(start)
        points, ended = self.batches.pop(0) if self.batches else ([], False)
        return points, ended, []


class FakeBot:
    username = "KiteBot"

    def __init__(self):
        self.log: list = []
        self._id = 100

    def _msg(self):
        self._id += 1
        return SimpleNamespace(message_id=self._id)

    async def send_message(self, **kw):
        self.log.append(("send", kw["chat_id"], kw["text"]))
        return self._msg()

    async def send_location(self, **kw):
        self.log.append(("pin", kw["chat_id"], kw["latitude"], kw["live_period"]))
        return self._msg()

    async def edit_message_live_location(self, **kw):
        self.log.append(("move", kw["chat_id"], kw["latitude"]))

    async def stop_message_live_location(self, **kw):
        self.log.append(("stop", kw["chat_id"]))

    async def edit_message_text(self, **kw):
        self.log.append(("edit", kw["chat_id"], kw["text"]))


def run(coro):
    return asyncio.run(coro)


def test_poll_round_posts_moves_and_finishes():
    settings = Settings(livetrack_chats=[-100], livetrack_pin=True)
    bot, garmin = FakeBot(), FakeGarmin()
    rec = livetrack.add_session(SID, TOKEN, "mail", now=1)
    now = 10_000

    garmin.batches.append(([[2_000, 57.0, 24.0, 3.0]], False))
    run(livetrack.poll_session(bot, settings, garmin, rec, now_ms=now))
    assert rec["name"] == "Rūdis" and len(rec["points"]) == 1
    assert bot.log[0][0] == "send" and "Rūdis" in bot.log[0][2]
    assert bot.log[1] == ("pin", -100, 57.0, livetrack.LIVE_FOREVER)

    assert garmin.calls[0] is None and garmin.starts[0] == 1_000  # first fetch from session start
    run(livetrack.poll_session(bot, settings, garmin, rec, now_ms=now))  # nothing new
    assert garmin.calls[-1] == 2_000 and len(bot.log) == 2

    garmin.batches.append(([[3_000, 57.01, 24.0, 9.0]], True))
    run(livetrack.poll_session(bot, settings, garmin, rec, now_ms=now))
    kinds = [e[0] for e in bot.log]
    assert kinds == ["send", "pin", "move", "stop", "edit"]
    assert rec["ended"] and "pabeidza" in bot.log[-1][2]
    assert sum(1 for e in bot.log if e[0] == "send") == 1


def test_poll_without_pin_by_default():
    assert Settings().livetrack_pin is False
    bot, garmin = FakeBot(), FakeGarmin()
    rec = livetrack.add_session(SID, TOKEN, "chat")
    garmin.batches.append(([[2_000, 57.0, 24.0, None]], False))
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]),
                               garmin, rec, now_ms=10_000))
    assert [e[0] for e in bot.log] == ["send"]


def test_poll_ends_when_garmin_end_time_passed():
    bot, garmin = FakeBot(), FakeGarmin()
    garmin.info["end"] = 5_000
    rec = livetrack.add_session(SID, TOKEN, "chat")
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), garmin, rec, now_ms=10_000))
    assert rec["ended"]


def test_poll_ignores_names_not_allowed():
    bot, garmin = FakeBot(), FakeGarmin()
    rec = livetrack.add_session(SID, TOKEN, "mail")
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1], livetrack_names=["Anna"]),
                               garmin, rec, now_ms=10_000))
    assert rec["ended"] and rec["error"] == "name" and bot.log == []


def test_poll_protected_link_stops_quietly():
    class Locked(FakeGarmin):
        async def session(self, sid, token):
            raise livetrack.Protected(sid)
    bot = FakeBot()
    rec = livetrack.add_session(SID, TOKEN, "mail")
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), Locked(), rec, now_ms=10_000))
    assert rec["ended"] and rec["error"] == "protected" and bot.log == []


def test_poll_survives_garmin_errors():
    class Broken(FakeGarmin):
        async def session(self, sid, token):
            raise RuntimeError("boom")
    bot = FakeBot()
    rec = livetrack.add_session(SID, TOKEN, "mail", now=1)
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), Broken(), rec, now_ms=10_000))
    assert rec["fails"] == 1 and not rec["ended"]


# --- Garmin client against a fake transport ------------------------------------------

def test_client_sends_csrf_and_begin():
    httpx = pytest.importorskip("httpx")
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.startswith("/session/"):
            return httpx.Response(200, text='<meta name="csrf-token" content="CSRF1">')
        if request.url.path == f"/api/v2/sessions/{SID}":
            return httpx.Response(200, json={"userDisplayName": "Rūdis"})
        return httpx.Response(200, json={"trackPoints": [point("2026-06-01T10:00:00Z", 57, 24)]})

    async def go():
        client = livetrack.LiveTrackClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        info = await client.session(SID, TOKEN)
        got = await client.points(SID, TOKEN, 1780308000000)
        await client.aclose()
        return info, got

    info, (pts, _, types) = run(go())
    assert info["name"] == "Rūdis" and len(pts) == 1 and types == []
    api = [r for r in seen if r.url.path.startswith("/api/")]
    assert all(r.headers["livetrack-csrf-token"] == "CSRF1" for r in api)
    assert api[-1].url.params["begin"] == "2026-06-01T10:00:00.001Z"
    assert api[-1].url.params["token"] == TOKEN


def test_client_access_code_raises_protected():
    httpx = pytest.importorskip("httpx")

    def handler(request):
        if request.url.path.startswith("/session/"):
            return httpx.Response(200, text="")
        return httpx.Response(403, text='{"errorCode": 1009}')

    async def go():
        client = livetrack.LiveTrackClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            await client.session(SID, TOKEN)
        finally:
            await client.aclose()

    with pytest.raises(livetrack.Protected):
        run(go())


# --- Mini App API -------------------------------------------------------------------

def test_live_api(monkeypatch):
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from kitebot import webapp
    from tests.test_webapp import TOKEN as BOT_TOKEN, signed

    rec = livetrack.add_session(SID, TOKEN, "mail")
    rec["name"] = "Rūdis"
    rec["points"] = [[1000, 57.0, 24.0, None], [2000, 57.1, 24.1, 4.0]]
    livetrack.save(rec)

    async def allowed(user_id, settings):
        return user_id == 42

    async def go():
        app = webapp.build_app(BOT_TOKEN, allowed, settings_loader=Settings)
        async with TestClient(TestServer(app)) as client:
            hdr = {webapp.INIT_DATA_HEADER: signed()}
            r = await client.get("/api/live", headers=hdr)
            listing = await r.json()
            r = await client.get(f"/api/live/{SID}?since=1000", headers=hdr)
            one = await r.json()
            missing = await client.get("/api/live/deadbeef-0000", headers=hdr)
            anon = await client.get(f"/api/live/{SID}")
            stranger = await client.get(f"/api/live/{SID}",
                                        headers={webapp.INIT_DATA_HEADER: signed(user_id=7)})
            return listing, one, missing.status, anon.status, stranger.status

    listing, one, missing, anon, stranger = run(go())
    assert listing["sessions"][0]["name"] == "Rūdis"
    assert one["points"] == [[2000, 57.1, 24.1, 4.0]] and TOKEN not in json.dumps(one)
    assert (missing, anon, stranger) == (404, 401, 403)


# --- activity filter ------------------------------------------------------------------

def test_activity_types_found_at_any_depth():
    payload = {"activityType": "KITEBOARDING_V2", "meta": {"typeKey": "kiteboarding"},
               "trackPoints": [{"fitnessPointData": {"activityType": "Kiteboarding"}}]}
    assert livetrack.activity_types(payload) == {"kiteboarding_v2", "kiteboarding"}
    assert livetrack.activity_types({"activityType": 5}) == set()


def test_activity_ok():
    assert livetrack.activity_ok(["other"], Settings().livetrack_activities) is True  # Fenix kite
    assert livetrack.activity_ok(["running"], Settings().livetrack_activities) is False
    assert livetrack.activity_ok(["kiteboarding_v2"], ["kite"]) is True
    assert livetrack.activity_ok(["running"], ["kite"]) is False
    assert livetrack.activity_ok([], ["kite"]) is None
    assert livetrack.activity_ok([], []) is True


def test_poll_skips_other_activities():
    bot, garmin = FakeBot(), FakeGarmin()
    garmin.info["types"] = ["running"]
    rec = livetrack.add_session(SID, TOKEN, "mail")
    garmin.batches.append(([[2_000, 57.0, 24.0, None]], False))
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), garmin, rec, now_ms=10_000))
    assert rec["ended"] and rec["error"] == "activity" and bot.log == []


def test_poll_any_activity_when_filter_empty():
    bot, garmin = FakeBot(), FakeGarmin()
    garmin.info["types"] = ["running"]
    rec = livetrack.add_session(SID, TOKEN, "mail")
    garmin.batches.append(([[2_000, 57.0, 24.0, None]], False))
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1], livetrack_activities=[]),
                               garmin, rec, now_ms=10_000))
    assert bot.log[0][0] == "send"


def test_poll_waits_for_unknown_type_then_never_posts():
    bot, garmin = FakeBot(), FakeGarmin()
    garmin.info["types"] = []
    rec = livetrack.add_session(SID, TOKEN, "mail", now=1)
    settings = Settings(livetrack_chats=[-1])
    for _ in range(livetrack.UNKNOWN_TYPE_ROUNDS + 1):
        garmin.batches.append(([[len(garmin.calls) * 1000 + 2_000, 57.0, 24.0, None]], False))
        run(livetrack.poll_session(bot, settings, garmin, rec, now_ms=10_000))
    assert bot.log == [] and not rec["ended"] and len(rec["points"]) == 4
    garmin.info["end"] = 5_000   # Garmin ends it: stop polling, still nothing posted
    run(livetrack.poll_session(bot, settings, garmin, rec, now_ms=10_000))
    assert rec["ended"] and rec["error"] == "activity unknown" and bot.log == []


def test_poll_type_from_points_counts():
    class PointTyped(FakeGarmin):
        async def points(self, sid, token, after, start=None):
            return [[2_000, 57.0, 24.0, None]], False, ["kiteboarding"]
    bot, garmin = FakeBot(), PointTyped()
    garmin.info["types"] = []
    rec = livetrack.add_session(SID, TOKEN, "mail")
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), garmin, rec, now_ms=10_000))
    assert bot.log[0][0] == "send"


def test_settings_activities(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    monkeypatch.setattr(config, "CONFIG_FILE", cfg)
    cfg.write_text("timezone: Europe/Riga\n", encoding="utf-8")
    assert config.load_settings().livetrack_activities == ["kite", "other"]
    cfg.write_text("livetrack_activities: []\n", encoding="utf-8")
    assert config.load_settings().livetrack_activities == []
    cfg.write_text("livetrack_activities: [Kite, Wing]\n", encoding="utf-8")
    assert config.load_settings().livetrack_activities == ["kite", "wing"]


def test_client_first_fetch_begins_at_session_start():
    httpx = pytest.importorskip("httpx")
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.startswith("/session/"):
            return httpx.Response(200, text='<meta name="csrf-token" content="C">')
        return httpx.Response(200, json={"trackPoints": []})

    async def go():
        client = livetrack.LiveTrackClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        await client.points(SID, TOKEN, None, 1780308000000)
        await client.aclose()

    run(go())
    assert seen[-1].url.params["begin"] == "2026-06-01T10:00:00.000Z"


def test_poll_ended_session_finishes_with_summary():
    class Stopped(FakeGarmin):
        async def points(self, sid, token, after, start=None):
            raise livetrack.Ended(sid)
    bot = FakeBot()
    rec = livetrack.add_session(SID, TOKEN, "mail")
    rec["posts"] = [{"chat_id": -1, "thread_id": None, "text_msg": 5, "pin_msg": 6, "pin_at": 1}]
    rec["points"] = [[1000, 57.0, 24.0, None], [2000, 57.01, 24.0, None]]
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), Stopped(), rec, now_ms=10_000))
    assert rec["ended"] and [e[0] for e in bot.log] == ["stop", "edit"]


def test_client_1008_raises_ended():
    httpx = pytest.importorskip("httpx")

    def handler(request):
        if request.url.path.startswith("/session/"):
            return httpx.Response(200, text="")
        return httpx.Response(403, text='{"errors":[{"type":"SESSION_ACCESS_DENIED","errorCode":1008}]}')

    async def go():
        client = livetrack.LiveTrackClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            await client.points(SID, TOKEN, None, 1780308000000)
        finally:
            await client.aclose()

    with pytest.raises(livetrack.Ended):
        run(go())


# --- near a spot -------------------------------------------------------------------

def test_nearest_spot():
    spots = [Spot("A", 57.0, 24.0), Spot("B", 57.5, 24.0)]
    name, km = livetrack.nearest_spot([[0, 57.45, 24.0, None]], spots)
    assert name == "B" and 5.5 < km < 5.6
    assert livetrack.nearest_spot([], spots) is None


def test_poll_waits_until_near_a_spot_then_posts_with_its_name():
    bot, garmin = FakeBot(), FakeGarmin()
    garmin.info["types"] = ["other"]
    rec = livetrack.add_session(SID, TOKEN, "mail", now=1)
    settings = Settings(livetrack_chats=[-1])
    garmin.batches.append(([[2_000, 56.9, 24.1, None]], False))   # ~12 km away: at home
    run(livetrack.poll_session(bot, settings, garmin, rec, now_ms=10_000))
    assert bot.log == [] and not rec["ended"]
    garmin.batches.append(([[3_000, 57.005, 24.0, None]], False))  # arrived at the spot
    run(livetrack.poll_session(bot, settings, garmin, rec, now_ms=10_000))
    assert bot.log[0][0] == "send" and "Pludmale" in bot.log[0][2] and rec["spot"] == "Pludmale"


def test_poll_never_near_a_spot_never_posts():
    bot, garmin = FakeBot(), FakeGarmin()
    garmin.info["types"] = ["other"]
    rec = livetrack.add_session(SID, TOKEN, "mail", now=1)
    garmin.batches.append(([[2_000, 56.9, 24.1, None]], False))
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), garmin, rec, now_ms=10_000))
    garmin.info["end"] = 5_000
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1]), garmin, rec, now_ms=10_000))
    assert rec["ended"] and rec["error"] == "not at a spot" and bot.log == []


def test_poll_spot_check_off():
    bot, garmin = FakeBot(), FakeGarmin()
    rec = livetrack.add_session(SID, TOKEN, "mail")
    garmin.batches.append(([[2_000, 56.9, 24.1, None]], False))
    run(livetrack.poll_session(bot, Settings(livetrack_chats=[-1], livetrack_spot_km=0),
                               garmin, rec, now_ms=10_000))
    assert bot.log[0][0] == "send" and "·" not in bot.log[0][2]


def test_end_text_names_the_spot():
    rec = {"name": "Rūdis", "spot": "Pludmale",
           "points": [[0, 57.0, 24.0, 2.0], [300_000, 57.01, 24.0, 10.0]]}
    assert livetrack.end_text(rec).startswith("🏁 <b>Rūdis</b> pabeidza (Pludmale): 1,1 km")


# --- everyone on one map ------------------------------------------------------------

def _stored(sid, points, posted=True, ended=False, spot="Pludmale", name="Rūdis"):
    rec = livetrack.add_session(sid, TOKEN, "mail")
    rec.update(points=points, posted=posted, ended=ended, spot=spot, name=name)
    livetrack.save(rec)
    return rec


def test_map_view_shows_posted_live_and_todays_only():
    from datetime import datetime, timezone
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)          # 15:00 in Riga
    today = int(datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc).timestamp() * 1000)
    yesterday = today - 24 * 3600 * 1000
    _stored("aaaaaaaa-0001", [[today, 57.0, 24.0, 5.0]], name="Live")
    _stored("aaaaaaaa-0002", [[today, 57.0, 24.0, None]], ended=True, name="Done today")
    _stored("aaaaaaaa-0003", [[yesterday, 57.0, 24.0, None]], ended=True, name="Yesterday")
    _stored("aaaaaaaa-0004", [[today, 57.0, 24.0, None]], posted=False, name="Filtered")
    _stored("aaaaaaaa-0005", [], name="No points")
    names = [r["name"] for r in livetrack.map_view(now=now)["riders"]]
    assert names == ["Live", "Done today"]
    assert TOKEN not in json.dumps(livetrack.map_view(now=now))


def test_map_view_since_per_rider():
    _stored("aaaaaaaa-0001", [[1000, 57.0, 24.0, None], [2000, 57.1, 24.0, None]], name="A")
    _stored("aaaaaaaa-0002", [[1500, 57.0, 24.0, None]], name="B")
    from datetime import datetime, timezone
    now = datetime.fromtimestamp(3, tz=timezone.utc)
    got = {r["name"]: r["points"] for r in
           livetrack.map_view(livetrack.parse_since("aaaaaaaa-0001:1000"), now=now)["riders"]}
    assert got == {"A": [[2000, 57.1, 24.0, None]], "B": [[1500, 57.0, 24.0, None]]}


def test_parse_since_ignores_junk():
    assert livetrack.parse_since("AAAAAAAA-0001:5,bad:1,../x:2,aaaaaaaa-0002:x,") == {"aaaaaaaa-0001": 5}


def test_help_text_shows_the_bot_address(monkeypatch):
    from kitebot import handlers
    for k in ("LIVETRACK_IMAP_HOST", "LIVETRACK_IMAP_USER", "LIVETRACK_IMAP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    assert "nav ieslēgts" in handlers.livetrack_help_lv(Settings())
    monkeypatch.setenv("LIVETRACK_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("LIVETRACK_IMAP_USER", "kitebot@example.com")
    monkeypatch.setenv("LIVETRACK_IMAP_PASSWORD", "secret-app-password")
    text = handlers.livetrack_help_lv(Settings(livetrack_names=["Anna"]))
    assert "<code>kitebot@example.com</code>" in text and "secret" not in text and "Anna" in text


def test_live_map_button():
    from kitebot import handlers
    s = Settings(webapp_url="https://kite.example.com", webapp_short_name="prognoze")
    assert handlers.livetrack_map_markup(s, 42, "Bot").inline_keyboard[0][0].web_app.url \
        == "https://kite.example.com/#/live"
    assert handlers.livetrack_map_markup(s, -100, "Bot").inline_keyboard[0][0].url \
        == "https://t.me/Bot/prognoze?startapp=live"
    assert handlers.livetrack_map_markup(Settings(), -100, "Bot") is None


def test_live_map_api():
    pytest.importorskip("aiohttp")
    from aiohttp.test_utils import TestClient, TestServer

    from kitebot import webapp
    from tests.test_webapp import TOKEN as BOT_TOKEN, signed

    import time as _time
    t = int(_time.time() * 1000)
    _stored("aaaaaaaa-0001", [[t, 57.0, 24.0, 4.0]], name="Rūdis")

    async def allowed(user_id, settings):
        return True

    async def go():
        app = webapp.build_app(BOT_TOKEN, allowed, settings_loader=Settings)
        async with TestClient(TestServer(app)) as client:
            hdr = {webapp.INIT_DATA_HEADER: signed()}
            full = await (await client.get("/api/live/map", headers=hdr)).json()
            more = await (await client.get(f"/api/live/map?since=aaaaaaaa-0001:{t}",
                                           headers=hdr)).json()
            anon = (await client.get("/api/live/map")).status
            return full, more, anon

    full, more, anon = run(go())
    assert full["riders"][0]["name"] == "Rūdis" and full["riders"][0]["spot"] == "Pludmale"
    assert len(full["riders"][0]["points"]) == 1 and more["riders"][0]["points"] == []
    assert anon == 401


class FakeImap:
    """Just enough IMAP: two Garmin mails (one already read), one other."""
    mails = {}
    log = []

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, password):
        pass

    def select(self, folder, readonly=False):
        FakeImap.log.append(("select", readonly))
        return "OK", [b"3"]

    def uid(self, cmd, *args):
        FakeImap.log.append((cmd, args))
        if cmd == "search":
            assert "UNSEEN" not in args and args[1] == "SINCE"
            return "OK", [b" ".join(u for u in FakeImap.mails)]
        if cmd == "fetch":
            assert args[1] == "(BODY.PEEK[])"   # never marks mail as read
            return "OK", [(b"1 (BODY[] {1}", FakeImap.mails[args[0]]), b")"]
        raise AssertionError(cmd)


def test_fetch_mail_links_reads_read_mail_once_without_marking():
    other = "aaaaaaaa-1111-2222-3333-444444444444"
    FakeImap.mails = {b"7": mail("noreply@garmin.com", LINK),
                      b"8": mail("noreply@garmin.com",
                                 f"https://livetrack.garmin.com/session/{other}/token/T0KEN"),
                      b"9": mail("spam@example.com", LINK)}
    FakeImap.log = []
    ms = livetrack.MailSettings("imap.example.com", "u", "p")
    done = set()
    assert livetrack.fetch_mail_links(ms, done, imap_class=FakeImap) == [(SID, TOKEN), (other, "T0KEN")]
    assert ("select", True) in FakeImap.log and done == {b"7", b"8", b"9"}
    FakeImap.log = []
    assert livetrack.fetch_mail_links(ms, done, imap_class=FakeImap) == []
    assert not [e for e in FakeImap.log if e[0] == "fetch"]

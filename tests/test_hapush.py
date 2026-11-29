from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from kitebot import hapush
from kitebot.analysis import HourPoint, Window
from kitebot.config import Spot
from kitebot.messages import SpotResult

TZ = ZoneInfo("Europe/Riga")
NOW = datetime(2026, 11, 18, 12, 30, tzinfo=TZ)


def spot(name="Test") -> Spot:
    return Spot(name=name, lat=57.0, lon=24.0, min_wind=7, max_wind=16)


def points():
    base = datetime(2026, 11, 18, 0, tzinfo=TZ)
    return [HourPoint(time=base + timedelta(hours=h), speed=5 + h * 0.5, gusts=8 + h * 0.5,
                      direction=270) for h in range(48)]


def window(start_h, end_h, foil=False, day=18) -> Window:
    return Window(start=datetime(2026, 11, day, start_h, tzinfo=TZ),
                  end=datetime(2026, 11, day, end_h, tzinfo=TZ),
                  min_speed=8, max_speed=11, max_gust=14, direction=265, foil_only=foil)


def test_slug_folds_latvian_and_punctuation():
    assert hapush.slug("Mērsrags (ezers)") == "mersrags_ezers"
    assert hapush.slug("Ķīšezers") == "kisezers"
    assert hapush.slug("!!!") == "spot"


def test_state_is_current_hour_wind():
    s = hapush.spot_state(SpotResult(spot=spot(), points=points()), NOW, "ms")
    assert s["state"] == 11.0           # hour 12 -> 5 + 6
    a = s["attributes"]
    assert a["gusts"] == 14.0
    assert a["direction"] == "W"
    assert a["unit_of_measurement"] == "m/s"
    assert a["verdict"] == "none"


def test_verdict_now_today_later():
    r = SpotResult(spot=spot(), points=points(), windows=[window(12, 15)])
    assert hapush.spot_state(r, NOW, "ms")["attributes"]["verdict"] == "now"
    r = SpotResult(spot=spot(), points=points(), windows=[window(14, 17)])
    a = hapush.spot_state(r, NOW, "ms")["attributes"]
    assert a["verdict"] == "today"
    assert a["next_window"]["start"].startswith("2026-11-18T14:00")
    r = SpotResult(spot=spot(), points=points(), windows=[window(10, 12)])
    assert hapush.spot_state(r, NOW, "ms")["attributes"]["verdict"] == "none"  # already over
    r = SpotResult(spot=spot(), points=points(), windows=[window(10, 13, day=19)])
    a = hapush.spot_state(r, NOW, "ms")["attributes"]
    assert a["verdict"] == "later"
    assert a["windows_today"] == []


def test_foil_only_today():
    r = SpotResult(spot=spot(), points=points(), windows=[window(14, 17, foil=True)])
    assert hapush.spot_state(r, NOW, "ms")["attributes"]["verdict"] == "foil"


def test_error_marks_unavailable():
    s = hapush.spot_state(SpotResult(spot=spot(), error="timeout"), NOW, "ms")
    assert s["state"] == "unavailable"
    assert s["attributes"]["error"] == "timeout"


def test_summary_counts_rideable_today():
    results = [
        SpotResult(spot=spot("A"), points=points(), windows=[window(14, 17)]),
        SpotResult(spot=spot("B"), points=points()),
    ]
    s = hapush.summary_state(results, NOW)
    assert s["state"] == 1
    assert s["attributes"]["rideable_today"] == ["A"]
    assert s["attributes"]["entities"] == ["sensor.kite_a", "sensor.kite_b"]


def test_disabled_without_env(monkeypatch):
    monkeypatch.delenv("HA_URL", raising=False)
    monkeypatch.delenv("HA_TOKEN", raising=False)
    assert hapush.ha_settings() is None
    monkeypatch.setenv("HA_URL", "http://ha:8123/")
    monkeypatch.setenv("HA_TOKEN", "x")
    monkeypatch.setenv("HA_PUSH_MINUTES", "1")
    assert hapush.ha_settings() == ("http://ha:8123", "x", 5)

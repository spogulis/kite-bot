"""Daily-post frost cutoff and the snowkite forecast."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from kitebot import config, handlers, messages, snow
from kitebot.analysis import HourPoint, Window, find_windows, warm_windows
from kitebot.config import Settings, SnowSpot
from kitebot.messages import SpotResult

RIGA = ZoneInfo("Europe/Riga")


def today_at(hour: int) -> datetime:
    return datetime.now(RIGA).replace(hour=hour, minute=0, second=0, microsecond=0)


def window(temp=None, snow_cm=None, start_h=12, day=None) -> Window:
    start = (day or today_at(0)).replace(hour=start_h)
    return Window(start=start, end=start + timedelta(hours=3), min_speed=8, max_speed=10,
                  max_gust=13, direction=270, temp=temp, snow_cm=snow_cm)


def points(temp=None, snow_cm=None, speed=9.0, day=None) -> list:
    base = day or today_at(0)
    return [HourPoint(time=base.replace(hour=h), speed=speed, gusts=speed + 3, direction=270,
                      temp=temp, snow_depth=snow_cm) for h in range(10, 15)]


# --- frost cutoff on the daily water post -----------------------------------------

def test_window_carries_mean_temperature_and_thinnest_snow():
    pts = points(temp=-2.0, snow_cm=30)
    pts[1].temp, pts[2].snow_depth = 0.0, 22
    w = find_windows(pts, SnowSpot(name="S", lat=0, lon=0, min_wind=6, max_wind=20),
                     min_hours=2, day_start=8, day_end=20)[0]
    assert round(w.temp, 2) == -1.6
    assert w.snow_cm == 22


def test_missing_snow_hour_means_no_snow():
    pts = points(snow_cm=30)
    pts[2].snow_depth = None
    w = find_windows(pts, SnowSpot(name="S", lat=0, lon=0, min_wind=6, max_wind=20),
                     min_hours=2, day_start=8, day_end=20)[0]
    assert w.snow_cm is None


def test_warm_windows_drops_minus_one_and_colder():
    ws = [window(temp=-1.0), window(temp=-0.9), window(temp=-5), window(temp=None)]
    assert [w.temp for w in warm_windows(ws, -1.0)] == [-0.9, None]
    assert warm_windows(ws, None) == ws


def test_daily_digest_skips_frosty_windows():
    s = config.Spot(name="Engure", lat=57, lon=23)
    results = [SpotResult(spot=s, windows=[window(temp=-1.0), window(temp=2, start_h=15)])]
    kept = messages.today_windows(results, Settings())[0].windows
    assert [w.temp for w in kept] == [2]
    off = Settings(daily_min_temp=None)
    assert len(messages.today_windows(results, off)[0].windows) == 2


def test_daily_min_temp_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    assert config.load_settings().daily_min_temp == -1.0
    (tmp_path / "config.yaml").write_text("daily_min_temp: -3\nsnow_min_depth_cm: 30\n")
    s = config.load_settings()
    assert s.daily_min_temp == -3.0 and s.snow_min_depth_cm == 30
    (tmp_path / "config.yaml").write_text("daily_min_temp: null\n")
    assert config.load_settings().daily_min_temp is None


def test_open_meteo_temperature_and_snow_depth_parsed():
    from kitebot import forecast

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"timezone": "Europe/Riga", "hourly": {
                "time": ["2026-01-10T12:00"], "wind_speed_10m": [9], "wind_gusts_10m": [12],
                "wind_direction_10m": [270], "precipitation": [0],
                "temperature_2m": [-4.5], "snow_depth": [0.32]}}

    class Client:
        async def get(self, url, params, timeout):
            assert "snow_depth" in params["hourly"]
            return Resp()

    spot = config.Spot(name="S", lat=1, lon=2)
    [p] = asyncio.run(forecast.fetch_hours(Client(), spot, 1))
    assert p.temp == -4.5 and round(p.snow_depth) == 32


# --- ice estimate ------------------------------------------------------------------

def days(start: date, temps: list) -> list:
    return [(start + timedelta(days=i), t) for i, t in enumerate(temps)]


def test_no_ice_without_frost_and_freeze_up_lag():
    start = date(2026, 12, 1)
    assert set(snow.estimate_ice(days(start, [3, 1, 2]))) and \
        all(v == 0 for v in snow.estimate_ice(days(start, [3, 1, 2])).values())
    # the first FREEZE_UP_DEGREE_DAYS only cool the water
    ice = snow.estimate_ice(days(start, [-5, -5, -5]))
    assert ice[start + timedelta(days=2)] == 0


def test_ice_grows_like_stefan_and_melts_on_thaw():
    start = date(2027, 1, 1)
    # 10 freeze-up degree-days, then 100 more → 1.7 * sqrt(100) = 17 cm
    temps = [-10] * 11 + [5]
    ice = snow.estimate_ice(days(start, temps))
    assert ice[start + timedelta(days=11)] == 17.0
    assert ice[start + timedelta(days=2)] < ice[start + timedelta(days=11)]
    # the thaw day (+5 °C) takes 5 cm off by the next morning
    ice = snow.estimate_ice(days(start, temps + [0]))
    assert ice[start + timedelta(days=12)] == 12.0


def test_measurement_resets_the_estimate():
    start = date(2027, 1, 1)
    temps = [-2] * 5
    ice = snow.estimate_ice(days(start, temps), measured_cm=25, measured_on=start + timedelta(days=2))
    assert ice[start + timedelta(days=1)] == 0
    assert ice[start + timedelta(days=2)] == 25
    assert ice[start + timedelta(days=3)] > 25


# --- snowkite windows -----------------------------------------------------------------

def test_snow_windows_need_snow_and_lake_ice():
    s = Settings()
    field = SnowSpot(name="Lauks", lat=0, lon=0)
    lake = SnowSpot(name="Ezers", lat=0, lon=0, lake=True, min_ice_cm=12)
    ws = [window(snow_cm=25), window(snow_cm=10, start_h=15), window(snow_cm=None, start_h=9)]
    assert [w.snow_cm for w in snow.snow_windows(ws, field, s, None)] == [25]
    today = today_at(0).date()
    assert snow.snow_windows(ws, lake, s, {today: 8}) == []
    [w] = snow.snow_windows(ws, lake, s, {today: 14})
    assert w.ice_cm == 14
    assert snow.snow_windows(ws, lake, s, None) == []
    custom = SnowSpot(name="Kalns", lat=0, lon=0, min_snow_cm=5)
    assert len(snow.snow_windows(ws, custom, s, None)) == 2


def test_gather_snow_results_reads_land_cell_and_ice(monkeypatch):
    seen = {}

    async def fake_hours(client, spot, days, unit, model="best_match", delays=()):
        seen["cell"] = spot.cell_selection
        return points(snow_cm=30)

    async def fake_daily(client, spot, days, past_days=92):
        return days_list

    days_list = [(today_at(0).date() - timedelta(days=i), -10.0) for i in range(30, 0, -1)]
    days_list.append((today_at(0).date(), -10.0))
    monkeypatch.setattr(snow, "fetch_hours", fake_hours)
    monkeypatch.setattr(snow, "fetch_daily_temps", fake_daily)
    spot = SnowSpot(name="Ezers", lat=0, lon=0, lake=True, cell_selection="sea",
                    min_wind=6, max_wind=20)
    [r] = asyncio.run(snow.gather_snow_results([spot], Settings(), stagger=0))
    assert seen["cell"] == "land"
    assert r.windows and r.windows[0].ice_cm > 15


def test_snow_spots_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SNOW_SPOTS_FILE", tmp_path / "snow_spots.yaml")
    assert config.load_snow_spots(Settings()) == []
    spot = SnowSpot(name="Babīte", lat=56.9, lon=23.8, lake=True, min_snow_cm=15,
                    ice_cm=20, ice_date="2027-01-05", good_directions=[[180, 270]])
    config.save_snow_spots([spot])
    [back] = config.load_snow_spots(Settings())
    assert back == spot
    # the water list is untouched
    assert not (tmp_path / "spots.yaml").exists()


# --- messages and the morning post ---------------------------------------------------

def test_snow_digest_hidden_without_windows_and_reasons_on_demand():
    s = Settings()
    thin = SpotResult(spot=SnowSpot(name="Lauks", lat=0, lon=0), points=points(snow_cm=8))
    assert messages.build_snow_digest([thin], s, day_span=1, header=False, windy_only=True) == ""
    text = messages.build_snow_digest([thin], s)
    assert "par maz sniega (8 cm, vajag 20 cm)" in text
    lake = SnowSpot(name="Ezers", lat=0, lon=0, lake=True)
    thin_ice = SpotResult(spot=lake, points=points(snow_cm=30), ice={today_at(0).date(): 6})
    assert "ledus par plānu (~6 cm, vajag 15 cm)" in messages.build_snow_digest([thin_ice], s)


def test_snow_digest_lines():
    s = Settings()
    w = window(snow_cm=31)
    w.ice_cm = 18
    lake = SnowSpot(name="Ezers", lat=0, lon=0, lake=True)
    text = messages.build_snow_digest([SpotResult(spot=lake, windows=[w])], s,
                                      day_span=1, header=False, windy_only=True)
    assert text.startswith(messages.SNOW_SECTION_LV)
    assert "❄️ 31 cm · 🧊 ~18 cm" in text
    assert messages.ICE_WARNING_LV in text


def test_morning_text_snow_alone_is_enough():
    s = Settings()
    calm = [SpotResult(spot=config.Spot(name="Engure", lat=0, lon=0))]
    assert handlers._morning_text(calm, s, None, "") is None
    assert handlers._morning_text(calm, s, None, "SNOW") == "SNOW"
    recap = handlers.Recap(lines=["🏄 Alfa"])
    assert handlers._morning_text(calm, s, recap, "SNOW").startswith("SNOW\n\n")
    windy = [SpotResult(spot=config.Spot(name="Engure", lat=0, lon=0), windows=[window()])]
    text = handlers._morning_text(windy, s, None, "SNOW")
    assert "Engure" in text and text.endswith("SNOW")


def test_daily_job_adds_the_snow_section(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "FORECAST_LOG_FILE", tmp_path / "forecast_log.json")
    sent: list = []

    class Bot:
        async def send_message(self, **kwargs):
            sent.append(kwargs["text"])

    class Context:
        bot = Bot()

    async def calm(spots, settings, robust=False):
        return [SpotResult(spot=sp) for sp in spots]

    async def nobody(settings, update_records):
        return None, "neviens nebrauca"

    field = SnowSpot(name="Lauks", lat=0, lon=0)

    async def snowy(spots, settings, robust=False):
        return [SpotResult(spot=field, windows=[window(snow_cm=40)])]

    monkeypatch.setattr(config, "load_subscriptions", lambda: [config.Subscription(chat_id=1)])
    monkeypatch.setattr(config, "load_spots", lambda settings=None: [config.Spot(name="E", lat=0, lon=0)])
    monkeypatch.setattr(config, "load_settings", lambda: Settings())
    monkeypatch.setattr(config, "load_snow_spots", lambda settings=None: [field])
    monkeypatch.setattr(handlers, "gather_results", calm)
    monkeypatch.setattr(handlers, "build_woo_section", nobody)
    monkeypatch.setattr(snow, "gather_snow_results", snowy)
    asyncio.run(handlers.daily_job(Context()))
    assert len(sent) == 1 and "Sniega kaits" in sent[0] and "Lauks" in sent[0]

    async def thin(spots, settings, robust=False):
        return [SpotResult(spot=field, points=points(snow_cm=5))]

    sent.clear()
    monkeypatch.setattr(snow, "gather_snow_results", thin)
    asyncio.run(handlers.daily_job(Context()))
    assert sent == []

    async def broken(spots, settings, robust=False):
        raise RuntimeError("boom")

    monkeypatch.setattr(snow, "gather_snow_results", broken)
    asyncio.run(handlers.daily_job(Context()))  # must not raise
    assert sent == []


def test_addsnowspot_location_and_ledus(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SNOW_SPOTS_FILE", tmp_path / "snow_spots.yaml")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    replies: list = []

    class Msg:
        chat_id, message_thread_id, is_topic_message = 5, None, False
        chat = SimpleNamespace(type="private", id=5)
        location = SimpleNamespace(latitude=56.95, longitude=24.1)

        def __init__(self, text):
            self.text = text

        async def reply_text(self, text, **kw):
            replies.append(text)

        reply_html = reply_text

    def update(text):
        return SimpleNamespace(effective_message=Msg(text), effective_user=SimpleNamespace(id=7),
                               effective_chat=Msg.chat)

    ctx = SimpleNamespace(args=[])
    asyncio.run(handlers.cmd_addsnowspot(update("/addsnowspot Babīte ezers sniegs=15"), ctx))
    asyncio.run(handlers.on_location(update(""), ctx))
    [spot] = config.load_snow_spots()
    assert spot.lake and spot.min_snow_cm == 15 and spot.lat == 56.95

    ctx = SimpleNamespace(args=["Babīte", "22"])
    asyncio.run(handlers.cmd_ledus(update("/ledus Babīte 22"), ctx))
    [spot] = config.load_snow_spots()
    assert spot.ice_cm == 22 and spot.ice_date == handlers._today(Settings()).isoformat()
    assert "mērīts 22 cm" in replies[-1]

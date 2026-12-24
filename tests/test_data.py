import sys
import threading
import urllib.request
from datetime import date, datetime

import numpy as np
import pytest

from ivsurface.core.timeutil import IST
from ivsurface.data import kite_api, login, upstox_api
from ivsurface.data.broker import BrokerError, Session, TokenExpired
from ivsurface.data.feed import build_request, decode
from ivsurface.data.history import HistoryStore
from ivsurface.data.instruments import parse_master, sort_underlyings
from ivsurface.data.proto import MarketDataFeedV3_pb2 as pb
from ivsurface.data.settings import Preferences, SecretStore
from ivsurface.data.source import DemoSource, UpstoxSource
from ivsurface.data.broker import RateLimiter
from ivsurface.data.upstox_api import parse_option_chain, token_expiry

MASTER = [
    {"segment": "NSE_FO", "name": "NIFTY", "exchange": "NSE", "expiry": 1797964199000, "instrument_type": "CE",
     "underlying_symbol": "NIFTY", "instrument_key": "NSE_FO|1", "lot_size": 65,
     "underlying_key": "NSE_INDEX|Nifty 50", "underlying_type": "INDEX", "strike_price": 24000.0},
    {"segment": "NSE_FO", "name": "NIFTY", "exchange": "NSE", "expiry": 1797964199000, "instrument_type": "PE",
     "underlying_symbol": "NIFTY", "instrument_key": "NSE_FO|2", "lot_size": 65,
     "underlying_key": "NSE_INDEX|Nifty 50", "underlying_type": "INDEX", "strike_price": 24000.0},
    {"segment": "NSE_FO", "name": "RELIANCE INDUSTRIES LTD", "exchange": "NSE", "expiry": 1798568999000,
     "instrument_type": "CE", "underlying_symbol": "RELIANCE", "instrument_key": "NSE_FO|3", "lot_size": 500,
     "underlying_key": "NSE_EQ|INE002A01018", "underlying_type": "EQUITY", "strike_price": 1400.0},
    {"segment": "NSE_FO", "name": "AARTIIND", "exchange": "NSE", "expiry": 1798568999000, "instrument_type": "FUT",
     "underlying_symbol": "AARTIIND", "instrument_key": "NSE_FO|4", "lot_size": 1000,
     "underlying_key": "NSE_EQ|X", "underlying_type": "EQUITY", "strike_price": 0.0},
    {"segment": "NCD_FO", "name": "USDINR", "instrument_type": "CE", "instrument_key": "NCD_FO|9",
     "underlying_key": "NCD|USDINR", "expiry": 1797964199000},
]

CHAIN_ROWS = [
    {"expiry": "2026-12-22", "strike_price": 24100, "underlying_key": "NSE_INDEX|Nifty 50", "underlying_spot_price": 24050.5,
     "call_options": {"instrument_key": "NSE_FO|11", "market_data": {"ltp": 80, "bid_price": 79.5, "ask_price": 80.5, "oi": 100, "volume": 5}},
     "put_options": {"instrument_key": "NSE_FO|12", "market_data": {"ltp": 120, "bid_price": 119, "ask_price": 121, "oi": 90, "volume": 3}}},
    {"expiry": "2026-12-22", "strike_price": 24000, "underlying_key": "NSE_INDEX|Nifty 50", "underlying_spot_price": 24050.5,
     "call_options": {"instrument_key": "NSE_FO|13", "market_data": {"ltp": 130, "bid_price": 0, "ask_price": 0}},
     "put_options": {"instrument_key": "NSE_FO|14", "market_data": {}}},
]


def test_parse_master_groups_fo_underlyings():
    unds = parse_master(MASTER)
    assert set(unds) == {"NIFTY", "RELIANCE"}  # futures-only and currency excluded
    nifty = unds["NIFTY"]
    assert nifty.kind == "INDEX" and nifty.lot_size == 65 and len(nifty.contracts) == 2
    exp = nifty.expiries(datetime(2026, 12, 1, tzinfo=IST))
    assert len(exp) == 1 and exp[0].hour == 15 and exp[0].minute == 30
    assert [u.symbol for u in sort_underlyings(unds)] == ["NIFTY", "RELIANCE"]


def test_parse_option_chain_sorts_and_maps():
    spot, ch = parse_option_chain(CHAIN_ROWS, date(2026, 12, 22))
    assert spot == 24050.5
    assert list(ch.strikes) == [24000, 24100]
    assert ch.call_keys == ["NSE_FO|13", "NSE_FO|11"]
    assert ch.call_bid[1] == 79.5 and ch.put_ask[1] == 121
    assert ch.call_bid[0] == 0 and np.isnan(ch.put_ltp[0])


def test_rate_limiter_windows():
    rl = RateLimiter(limits=((1.0, 2), (60.0, 3)))
    rl.calls.extend([100.0, 100.1])
    assert rl.wait_time(100.2) == pytest.approx(0.8)
    assert rl.wait_time(101.5) == 0
    rl.calls.append(101.5)
    assert rl.wait_time(102.0) == pytest.approx(58.0)


def test_token_expiry_is_next_0330():
    assert token_expiry(datetime(2026, 12, 17, 10, 0, tzinfo=IST)) == datetime(2026, 12, 18, 3, 30, tzinfo=IST)
    assert token_expiry(datetime(2026, 12, 17, 2, 0, tzinfo=IST)) == datetime(2026, 12, 17, 3, 30, tzinfo=IST)


def test_feed_decode_option_and_index():
    resp = pb.FeedResponse(type=pb.live_feed)
    f = resp.feeds["NSE_FO|11"]
    f.firstLevelWithGreeks.ltpc.ltp = 81.0
    f.firstLevelWithGreeks.firstDepth.bidP = 80.5
    f.firstLevelWithGreeks.firstDepth.askP = 81.5
    f.firstLevelWithGreeks.oi = 1200
    resp.feeds["NSE_INDEX|Nifty 50"].ltpc.ltp = 24060.0
    resp.feeds["NSE_FO|99"].fullFeed.marketFF.marketLevel.bidAskQuote.add(bidP=10, askP=11)
    ticks = decode(resp.SerializeToString())
    assert ticks["NSE_FO|11"].bid == 80.5 and ticks["NSE_FO|11"].ask == 81.5 and ticks["NSE_FO|11"].oi == 1200
    assert ticks["NSE_INDEX|Nifty 50"].ltp == 24060.0 and ticks["NSE_INDEX|Nifty 50"].bid is None
    assert ticks["NSE_FO|99"].bid == 10
    assert b'"method": "sub"' in build_request("sub", ["a"], "ltpc")


def test_upstox_source_applies_ticks():
    class FakeClient:
        def option_chain(self, key, exp):
            return parse_option_chain(CHAIN_ROWS, exp)

        def feed_url(self):
            raise BrokerError("offline")

    class FakeMaster:
        underlyings = parse_master(MASTER)

    src = UpstoxSource(FakeClient(), FakeMaster())
    src._start_stream = lambda: setattr(src, "subscribed_spot", src.snap.spot)
    exp = FakeMaster.underlyings["NIFTY"].expiries(datetime(2026, 12, 1, tzinfo=IST))
    src.open("NIFTY", exp)
    from ivsurface.data.feed import Tick
    src._on_ticks({"NSE_FO|11": Tick(ltp=82, bid=81, ask=83), "NSE_INDEX|Nifty 50": Tick(ltp=24070)})
    snap = src.snapshot()
    assert snap.spot == 24070 and snap.expiries[0].call_bid[1] == 81 and snap.expiries[0].call_ltp[1] == 82
    assert snap.expiries[0].expiry == exp[0]
    assert set(src._stream_keys()) == {"NSE_FO|11", "NSE_FO|12", "NSE_FO|13", "NSE_FO|14"}


def test_demo_source_snapshot_and_context():
    src = DemoSource()
    und = src.underlyings()[0][0]
    src.open(und, src.expiries(und)[:4])
    src.poll()
    snap = src.snapshot()
    assert 1 <= len(snap.expiries) <= 4 and snap.spot > 0
    ctx = src.context()
    assert len(ctx["history"]) == 365 and "vix" in ctx


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows-only")
def test_secret_store_roundtrip(tmp_path):
    store = SecretStore(tmp_path / "s.bin")
    store.set(api_secret="abc", token="t")
    assert b"abc" not in (tmp_path / "s.bin").read_bytes()
    assert SecretStore(tmp_path / "s.bin").get("api_secret") == "abc"
    store.set(token=None)
    assert store.get("token") is None


def test_preferences_roundtrip(tmp_path):
    p = Preferences(api_key="k", max_expiries=4)
    p.save(tmp_path / "p.json")
    q = Preferences.load(tmp_path / "p.json")
    assert q.api_key == "k" and q.max_expiries == 4 and q.disclaimer_accepted == 0


def test_history_store(tmp_path):
    h = HistoryStore(tmp_path / "h.sqlite")
    h.record("NIFTY", date(2026, 12, 1), 0.12, -0.02, 0.003, 24000)
    h.record("NIFTY", date(2026, 12, 1), 0.13, float("nan"), None, 24010)  # same day overwrites
    h.record("NIFTY", date(2026, 12, 17), 0.14, -0.02, 0.003, 24000)
    rows = h.load("NIFTY", before=date(2026, 12, 17))
    assert len(rows) == 1 and rows[0]["atm30"] == 0.13 and rows[0]["rr30"] is None


def test_login_flow_catches_redirect(monkeypatch):
    opened = []
    flow = login.LoginFlow("upstox", "KEY", "SECRET", "http://127.0.0.1:5077/callback", open_browser=opened.append)
    monkeypatch.setattr(upstox_api, "exchange_code",
                        lambda code, k, s, r: {"access_token": f"tok-{code}", "user_name": "Test User", "user_id": "U1"})
    flow.start()
    assert "client_id=KEY" in opened[0] and "redirect_uri=http%3A%2F%2F127.0.0.1%3A5077%2Fcallback" in opened[0]
    result = {}
    t = threading.Thread(target=lambda: result.update(s=flow.wait(10)))
    t.start()
    page = urllib.request.urlopen(f"http://127.0.0.1:5077/callback?code=XYZ&state={flow.state}").read()
    t.join(10)
    assert b"Login complete" in page
    assert result["s"].access_token == "tok-XYZ" and result["s"].valid


def test_login_flow_reopens_same_page():
    opened = []
    flow = login.LoginFlow("upstox", "KEY", "SECRET", "http://127.0.0.1:5078/callback", open_browser=opened.append)
    flow.start()
    try:
        flow.open_page()
        assert len(opened) == 2 and opened[0] == opened[1] and f"state={flow.state}" in opened[1]
    finally:
        flow.cancel()
        with pytest.raises(BrokerError):
            flow.wait(5)


def test_delete_app_data(tmp_path):
    from ivsurface.data.settings import delete_app_data
    folder = tmp_path / "IVSurfaceStudio"
    folder.mkdir()
    Preferences(api_key="k").save(folder / "settings.json")
    HistoryStore(folder / "history.sqlite").record("NIFTY", date(2026, 12, 1), 0.12, None, None, 24000)
    assert delete_app_data(folder) and not folder.exists()


def test_login_flow_rejects_bad_redirect():
    with pytest.raises(BrokerError):
        login.LoginFlow("upstox", "k", "s", "https://example.com/cb")


# ----------------------------------------------------------------- kite ----

KITE_ROWS = [
    {"instrument_token": "1001", "tradingsymbol": "NIFTY26DEC24000CE", "name": "NIFTY", "expiry": "2026-12-29",
     "strike": "24000.0", "lot_size": "65", "instrument_type": "CE", "exchange": "NFO"},
    {"instrument_token": "1002", "tradingsymbol": "NIFTY26DEC24000PE", "name": "NIFTY", "expiry": "2026-12-29",
     "strike": "24000.0", "lot_size": "65", "instrument_type": "PE", "exchange": "NFO"},
    {"instrument_token": "1003", "tradingsymbol": "NIFTY26DEC24100CE", "name": "NIFTY", "expiry": "2026-12-29",
     "strike": "24100.0", "lot_size": "65", "instrument_type": "CE", "exchange": "NFO"},
    {"instrument_token": "1009", "tradingsymbol": "NIFTY26DECFUT", "name": "NIFTY", "expiry": "2026-12-29",
     "strike": "0", "lot_size": "65", "instrument_type": "FUT", "exchange": "NFO"},
    {"instrument_token": "2001", "tradingsymbol": "M&M26DEC3000CE", "name": "M&M", "expiry": "2026-12-29",
     "strike": "3000.0", "lot_size": "200", "instrument_type": "CE", "exchange": "NFO"},
    {"instrument_token": "3001", "tradingsymbol": "SENSEX26D2485000CE", "name": "SENSEX", "expiry": "2026-12-24",
     "strike": "85000.0", "lot_size": "20", "instrument_type": "CE", "exchange": "BFO"},
    {"instrument_token": "4001", "tradingsymbol": "ABCFUT", "name": "ABC", "expiry": "2026-12-29",
     "strike": "0", "lot_size": "1", "instrument_type": "FUT", "exchange": "NFO"},
]


def _depth(bid, ask):
    return {"buy": [{"price": bid, "quantity": 75, "orders": 1}], "sell": [{"price": ask, "quantity": 75, "orders": 1}]}


KITE_QUOTES = {
    "NSE:NIFTY 50": {"instrument_token": 256265, "last_price": 24050.5},
    "NFO:NIFTY26DEC24000CE": {"instrument_token": 1001, "last_price": 130, "oi": 100, "volume": 5,
                              "depth": _depth(129, 131)},
    "NFO:NIFTY26DEC24000PE": {"instrument_token": 1002, "last_price": 80, "depth": _depth(0, 0)},
    "NFO:NIFTY26DECFUT": {"instrument_token": 1009, "last_price": 24110},
}


def test_parse_kite_master():
    from ivsurface.data.instruments import parse_kite_master
    unds = parse_kite_master(KITE_ROWS)
    assert set(unds) == {"NIFTY", "M&M", "SENSEX"}   # futures-only names are left out
    nifty = unds["NIFTY"]
    assert nifty.key == "NSE:NIFTY 50" and nifty.kind == "INDEX" and nifty.exchange == "NSE" and nifty.lot_size == 65
    exp = nifty.expiries(datetime(2026, 12, 1, tzinfo=IST))
    assert len(exp) == 1 and exp[0].hour == 15 and exp[0].minute == 30
    assert {c.symbol for c in nifty.options_for(exp[0])} == {"NFO:NIFTY26DEC24000CE", "NFO:NIFTY26DEC24000PE",
                                                             "NFO:NIFTY26DEC24100CE"}
    assert nifty.future_for(exp[0]).instrument_key == "1009"
    assert unds["M&M"].key == "NSE:M&M" and unds["M&M"].kind == "EQUITY"
    assert unds["SENSEX"].key == "BSE:SENSEX" and unds["SENSEX"].exchange == "BSE"


def _kite_full_packet(token, ltp, volume, oi, bid, ask):
    import struct
    pkt = bytearray(184)
    struct.pack_into(">II", pkt, 0, token, ltp)
    struct.pack_into(">I", pkt, 16, volume)
    struct.pack_into(">I", pkt, 48, oi)
    struct.pack_into(">IIH", pkt, 64, 75, bid, 2)          # best bid: qty, price, orders
    struct.pack_into(">IIH", pkt, 64 + 60, 50, ask, 1)     # best offer
    return bytes(pkt)


def test_kite_ticks_parse_full_and_index_packets():
    import struct
    from ivsurface.data.kite_feed import parse_ticks
    opt = _kite_full_packet((1001 << 8) | 2, 8150, 1200, 3400, 8100, 8200)   # NFO segment
    idx = struct.pack(">IIIIIIII", (256265 << 8) | 9, 2406000, 0, 0, 0, 0, 0, 0)
    frame = struct.pack(">H", 2) + struct.pack(">H", len(opt)) + opt + struct.pack(">H", len(idx)) + idx
    ticks = parse_ticks(frame)
    t = ticks[str((1001 << 8) | 2)]
    assert t.ltp == 81.5 and t.bid == 81.0 and t.ask == 82.0 and t.oi == 3400 and t.volume == 1200
    i = ticks[str((256265 << 8) | 9)]
    assert i.ltp == 24060.0 and i.bid is None
    assert parse_ticks(b"\x00") == {}   # heartbeat


def test_kite_feed_sends_subscribe_and_mode():
    import json
    from ivsurface.data.kite_feed import KiteFeed
    sent = []
    feed = KiteFeed(lambda: "wss://x", lambda ticks: None)
    feed.ws = type("WS", (), {"send": lambda self, m: sent.append(json.loads(m))})()
    feed.connected = True
    feed.set_subscriptions({"full": ["11", "12"]})
    assert sent == [{"a": "subscribe", "v": [11, 12]}, {"a": "mode", "v": ["full", [11, 12]]}]
    feed.set_subscriptions({"full": ["12"]})
    assert sent[-1] == {"a": "unsubscribe", "v": [11]}


class FakeKite:
    def __init__(self, quotes):
        self.quotes_data, self.calls = quotes, []

    def quotes(self, symbols):
        self.calls.append(symbols)
        return {s: self.quotes_data[s] for s in symbols if s in self.quotes_data}

    def ws_url(self):
        raise BrokerError("offline")


def _kite_source(quotes):
    from ivsurface.data.instruments import parse_kite_master
    from ivsurface.data.source import KiteSource

    class Master:
        underlyings = parse_kite_master(KITE_ROWS)

    src = KiteSource(FakeKite(quotes), Master())
    src._start_stream = lambda: setattr(src, "subscribed_spot", src.snap.spot)
    exp = Master.underlyings["NIFTY"].expiries(datetime(2026, 12, 1, tzinfo=IST))
    src.open("NIFTY", exp)
    return src, exp


def test_kite_source_builds_chain_from_quotes_and_ticks():
    from ivsurface.data.feed import Tick
    src, exp = _kite_source(KITE_QUOTES)
    assert src.client.calls[0][0] == "NSE:NIFTY 50" and len(src.client.calls) == 1
    snap = src.snapshot()
    ch = snap.expiries[0]
    assert snap.spot == 24050.5 and snap.underlying_key == "256265" and ch.expiry == exp[0]
    assert list(ch.strikes) == [24000, 24100] and ch.call_keys == ["1001", "1003"] and ch.put_keys == ["1002", None]
    assert ch.call_bid[0] == 129 and ch.call_ask[0] == 131 and ch.call_oi[0] == 100
    assert ch.put_bid[0] == 0 and ch.put_ltp[0] == 80 and np.isnan(ch.call_ltp[1])
    assert ch.future_price == 24110
    assert sorted(src._subscriptions(src._stream_keys(), snap.underlying_key)["full"]) == ["1001", "1002", "1003", "256265"]

    src._on_ticks({"1003": Tick(ltp=60, bid=59, ask=61), "256265": Tick(ltp=24070)})
    snap = src.snapshot()
    assert snap.spot == 24070 and snap.expiries[0].call_bid[1] == 59

    spot, fresh = src._fetch(exp[0])
    assert spot == 24050.5 and fresh.call_bid[0] == 129


def test_kite_source_falls_back_to_future_without_spot_quote():
    quotes = {k: v for k, v in KITE_QUOTES.items() if k != "NSE:NIFTY 50"}
    src, _ = _kite_source(quotes)
    snap = src.snapshot()
    assert snap.spot == 24110 and snap.underlying_key == "NSE:NIFTY 50"
    assert sorted(src._subscriptions(src._stream_keys(), snap.underlying_key)["full"]) == ["1001", "1002", "1003"]


class _Resp:
    def __init__(self, status, body):
        self.status_code, self.body, self.ok = status, body, status < 400

    def json(self):
        return self.body


def test_kite_errors_map_to_friendly_messages():
    assert isinstance(kite_api._friendly_error(_Resp(403, {"error_type": "TokenException", "message": "x"})),
                      TokenExpired)
    err = kite_api._friendly_error(_Resp(403, {"error_type": "PermissionException", "message": "x"}))
    assert not isinstance(err, TokenExpired) and "Kite Connect plan" in str(err)
    assert "rate limit" in str(kite_api._friendly_error(_Resp(429, {})))


def test_kite_token_expiry_is_next_0600():
    assert kite_api.token_expiry(datetime(2026, 12, 17, 10, 0, tzinfo=IST)) == datetime(2026, 12, 18, 6, 0, tzinfo=IST)
    assert kite_api.token_expiry(datetime(2026, 12, 17, 5, 0, tzinfo=IST)) == datetime(2026, 12, 17, 6, 0, tzinfo=IST)


def test_kite_login_flow_catches_request_token(monkeypatch):
    import hashlib
    posted = {}

    def fake_post(url, data=None, **kw):
        posted.update(data, url=url)
        return _Resp(200, {"status": "success", "data": {"access_token": "AT", "user_name": "Kite User",
                                                          "user_id": "AB1234"}})

    monkeypatch.setattr(kite_api.requests, "post", fake_post)
    opened = []
    flow = login.LoginFlow("kite", "KEY", "SECRET", "http://127.0.0.1:5080/callback", open_browser=opened.append)
    flow.start()
    assert opened[0].startswith("https://kite.zerodha.com/connect/login?v=3&api_key=KEY")
    assert "redirect_params=state%3D" in opened[0]
    result = {}
    t = threading.Thread(target=lambda: result.update(s=flow.wait(10)))
    t.start()
    page = urllib.request.urlopen("http://127.0.0.1:5080/callback?action=login&status=success"
                                  f"&request_token=RT&state={flow.state}").read()
    t.join(10)
    assert b"Login complete" in page
    assert posted["checksum"] == hashlib.sha256(b"KEYRTSECRET").hexdigest() and posted["request_token"] == "RT"
    s = result["s"]
    assert s.broker == "kite" and s.api_key == "KEY" and s.access_token == "AT" and s.valid
    assert s.expires_at.hour == 6


def test_session_roundtrip_keeps_broker():
    s = Session("tok", "U1", "Name", "", datetime(2030, 1, 1, tzinfo=IST), broker="kite", api_key="K")
    back = Session.from_dict(s.to_dict())
    assert back.broker == "kite" and back.api_key == "K"
    old = s.to_dict()
    del old["broker"], old["api_key"]            # saved by v1.2.0
    assert Session.from_dict(old).broker == "upstox"

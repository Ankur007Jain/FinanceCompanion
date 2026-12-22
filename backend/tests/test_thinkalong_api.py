"""Read-only API for the thinkalong podcast app: key protection and market data."""
import uuid
from datetime import date

import pytest

import routers.thinkalong as ta
from models import StockAnalysis, StockMemory

KEY = "k" * 40
JOB = "test-job-secret"
AUTH = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("THINKALONG_API_KEY", KEY)
    ta._recent.clear()
    ta._recent_asks.clear()


def _ticker():
    return "T" + uuid.uuid4().hex[:6].upper()


def _ingest(client, ticker, verdict="BUY", change=1.0, important=False, day=None):
    client.post(
        "/jobs/ingest-analysis",
        params={"x_job_secret": JOB},
        json={
            "ticker": ticker, "analysis_date": (day or date.today()).isoformat(),
            "verdict": verdict, "current_price": 100.0, "price_change_pct": change,
            "week52_high": 120.0, "week52_low": 80.0, "week52_position_pct": 50.0,
            "ma50": 98.0, "ma200": 95.0, "rsi": 55.0, "analyst_consensus": "BUY",
            "reasoning": "test", "is_important_day": important,
            "importance_reason": "earnings beat" if important else "",
        },
    )


def test_no_key_is_refused(client):
    assert client.get("/thinkalong/market-summary").status_code == 401


def test_wrong_key_is_refused(client):
    r = client.get("/thinkalong/tickers", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_unset_key_refuses_everything_including_empty_bearer(client, monkeypatch):
    monkeypatch.delenv("THINKALONG_API_KEY")
    assert client.get("/thinkalong/tickers").status_code == 503
    assert client.get("/thinkalong/tickers", headers={"Authorization": "Bearer "}).status_code == 503


def test_short_key_is_not_accepted(client, monkeypatch):
    monkeypatch.setenv("THINKALONG_API_KEY", "short")
    assert client.get("/thinkalong/tickers", headers={"Authorization": "Bearer short"}).status_code == 503


def test_key_in_query_string_does_not_work(client):
    assert client.get("/thinkalong/tickers", params={"authorization": f"Bearer {KEY}"}).status_code == 401


def test_only_get_is_allowed(client):
    assert client.post("/thinkalong/tickers", headers=AUTH).status_code == 405
    assert client.put("/thinkalong/ask", headers=AUTH).status_code == 405
    assert client.delete("/thinkalong/AAPL/latest", headers=AUTH).status_code == 405


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(ta, "_MAX_PER_MINUTE", 3)
    codes = [client.get("/thinkalong/tickers", headers=AUTH).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_latest_and_history(client):
    t = _ticker()
    _ingest(client, t)
    r = client.get(f"/thinkalong/{t.lower()}/latest", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["ticker"] == t and r.json()["verdict"] == "BUY"
    h = client.get(f"/thinkalong/{t}/history", headers=AUTH, params={"days": 5})
    assert h.status_code == 200 and len(h.json()) == 1


def test_unknown_ticker_is_404_and_bad_ticker_is_400(client):
    assert client.get("/thinkalong/NOSUCH/latest", headers=AUTH).status_code == 404
    assert client.get("/thinkalong/bad%20ticker!/latest", headers=AUTH).status_code == 400


def test_tickers_lists_analysed(client):
    t = _ticker()
    _ingest(client, t, verdict="SELL")
    rows = client.get("/thinkalong/tickers", headers=AUTH).json()
    assert {"ticker": t, "latest_date": str(date.today()), "verdict": "SELL"} in rows


def test_memory(client, db_session):
    t = _ticker()
    assert client.get(f"/thinkalong/{t}/memory", headers=AUTH).status_code == 404
    db_session.add(StockMemory(ticker=t, memory_narrative="Has been trending up."))
    db_session.commit()
    r = client.get(f"/thinkalong/{t}/memory", headers=AUTH)
    assert r.status_code == 200 and r.json()["memory_narrative"] == "Has been trending up."


def test_market_summary_counts_movers_and_important_days(client, db_session):
    db_session.query(StockAnalysis).delete()
    db_session.commit()
    a, b, c = _ticker(), _ticker(), _ticker()
    _ingest(client, a, "BUY", 5.0, important=True)
    _ingest(client, b, "SELL", -4.0)
    _ingest(client, c, "HOLD", 0.5)
    r = client.get("/thinkalong/market-summary", headers=AUTH)
    assert r.status_code == 200
    s = r.json()
    assert s["analyzed_count"] == 3
    assert s["verdict_counts"] == {"BUY": 1, "SELL": 1, "HOLD": 1}
    assert s["top_gainers"][0]["ticker"] == a
    assert s["top_losers"][0]["ticker"] == b
    assert s["important_days"] == [{"ticker": a, "verdict": "BUY", "reason": "earnings beat"}]


def test_market_summary_none_is_404(client, db_session):
    db_session.query(StockAnalysis).delete()
    db_session.commit()
    assert client.get("/thinkalong/market-summary", headers=AUTH).status_code == 404


def test_in_app_market_summary_needs_a_signed_in_user(client, db_session):
    from unittest.mock import patch
    _ingest(client, _ticker())
    with patch("routers.auth.id_token.verify_oauth2_token", return_value={"email": "u@example.com", "name": "U"}):
        r = client.get("/analysis/market-summary", params={"id_token": "tok"})
    assert r.status_code == 200 and r.json()["analyzed_count"] >= 1


class _Resp:
    def __init__(self, content, stop_reason, usage):
        self.content, self.stop_reason, self.usage = content, stop_reason, usage


class _Usage:
    def __init__(self, i, o, cr=0, cw=0, searches=0):
        from types import SimpleNamespace
        self.input_tokens, self.output_tokens = i, o
        self.cache_read_input_tokens, self.cache_creation_input_tokens = cr, cw
        self.server_tool_use = SimpleNamespace(web_search_requests=searches)


def _block(**kw):
    from types import SimpleNamespace
    return SimpleNamespace(**kw)


def _fake_client(responses):
    from unittest.mock import AsyncMock, MagicMock
    c = MagicMock()
    c.messages.create = AsyncMock(side_effect=responses)
    return c


def test_ask_needs_the_key(client):
    assert client.post("/thinkalong/ask", json={"question": "What moved?"}).status_code == 401


def test_ask_returns_answer_usage_and_cost(client, db_session):
    from unittest.mock import patch
    t = _ticker()
    _ingest(client, t)
    responses = [
        _Resp([_block(type="tool_use", id="tu1", name="get_stock_analysis", input={"ticker": t})], "tool_use", _Usage(1000, 50)),
        _Resp([_block(type="text", text="It is a BUY.")], "end_turn", _Usage(2000, 100, cr=500, cw=0, searches=2)),
    ]
    fake = _fake_client(responses)
    msgs_before = db_session.query(StockMemory).count()
    with patch("services.ask_once.anthropic.AsyncAnthropic", return_value=fake):
        r = client.post("/thinkalong/ask", headers=AUTH, json={"question": "What about it?", "ticker": t})
    assert r.status_code == 200
    d = r.json()
    assert d["answer"] == "It is a BUY." and d["complete"] is True
    assert d["usage"] == {"input_tokens": 3000, "output_tokens": 150, "cache_read_tokens": 500, "cache_write_tokens": 0, "web_searches": 2}
    expected = 3000 / 1e6 * 2.0 + 150 / 1e6 * 10.0 + 500 / 1e6 * 0.20 + 2 * 0.01
    assert d["cost_usd"] == pytest.approx(expected, abs=1e-6)
    assert db_session.query(StockMemory).count() == msgs_before
    sent_system = fake.messages.create.call_args_list[0].kwargs["system"]
    assert "not from a signed-in user" in sent_system and f"FOCUS TICKER: {t}" in sent_system
    tool_names = [x["name"] for x in fake.messages.create.call_args_list[0].kwargs["tools"]]
    assert tool_names == ["web_search", "get_stock_analysis"]


def test_ask_cut_off_at_max_tokens_is_not_complete(client):
    from unittest.mock import patch
    cut = _Resp([_block(type="text", text="It is a BU")], "max_tokens", _Usage(10, 8192))
    fake = _fake_client([cut])
    with patch("services.ask_once.anthropic.AsyncAnthropic", return_value=fake):
        d = client.post("/thinkalong/ask", headers=AUTH, json={"question": "What moved?"}).json()
    assert d["answer"] == "It is a BU" and d["complete"] is False
    assert fake.messages.create.call_args.kwargs["max_tokens"] == 8192


def test_ask_rate_limit(client, monkeypatch):
    from unittest.mock import patch
    monkeypatch.setattr(ta, "_ASK_PER_MINUTE", 1)
    ok = _Resp([_block(type="text", text="ok")], "end_turn", _Usage(10, 5))
    with patch("services.ask_once.anthropic.AsyncAnthropic", return_value=_fake_client([ok, ok])):
        assert client.post("/thinkalong/ask", headers=AUTH, json={"question": "first one"}).status_code == 200
        assert client.post("/thinkalong/ask", headers=AUTH, json={"question": "second one"}).status_code == 429


def test_ask_rejects_bad_input(client):
    assert client.post("/thinkalong/ask", headers=AUTH, json={"question": "hi"}).status_code == 422
    assert client.post("/thinkalong/ask", headers=AUTH, json={"question": "fine question", "ticker": "bad ticker!"}).status_code == 400

"""
Position calls: "If you own it: Let it run / Book some profit" on rising stocks and
"Accumulate / Wait" on pullbacks. The deterministic half (who qualifies, the stock's own
track record, when to re-ask the AI) is what users' odds are built on, so it is tested here
against hand-built price paths; the AI half is tested for its contract and wiring.
"""
import json
import os
import re
import runpy
import sys
from datetime import date
from pathlib import Path
from types import ModuleType, SimpleNamespace

import google
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
import nightly_position as npos  # noqa: E402

SECRET = {"x_job_secret": "test-job-secret"}


def _series(*legs):
    """Price path from (days, end_price) legs, starting at 50."""
    prices, p = [], 50.0
    for days, end in legs:
        prices += list(np.linspace(p, end, days + 1)[1:])
        p = end
    return pd.Series(prices, index=pd.bdate_range("2020-01-01", periods=len(prices)))


UPTREND = (260, 100)


class TestSituation:
    def test_run_up_in_an_uptrend_is_rising(self):
        s = npos.situation(_series(UPTREND, (21, 120)))
        assert s["situation"] == "RISING" and s["change_21d_pct"] == 20.0 and s["price"] == 120.0

    def test_a_slow_climb_with_no_big_month_is_rising(self):
        s = npos.situation(_series(UPTREND, (63, 130)))
        assert s["situation"] == "RISING" and s["change_63d_pct"] == 30.0 and s["change_21d_pct"] < 15

    def test_a_slow_climb_that_already_fell_10pct_is_a_pullback(self):
        s = npos.situation(_series(UPTREND, (50, 145), (13, 128)))
        assert s["change_63d_pct"] >= 25 and s["situation"] == "PULLBACK"

    def test_dip_in_an_uptrend_is_a_pullback(self):
        s = npos.situation(_series(UPTREND, (15, 88)))
        assert s["situation"] == "PULLBACK" and s["off_high_63d_pct"] == -12.0

    def test_a_crash_below_the_200_day_average_is_neither(self):
        assert npos.situation(_series(UPTREND, (15, 60))) is None

    @pytest.mark.parametrize("jump", [19.4, 0.25])
    def test_an_unadjusted_split_in_the_feed_gets_no_call(self, jump):
        close = _series(UPTREND, (21, 120))
        close.iloc[-5:] *= jump
        assert npos.suspect_jump(close) == pytest.approx(jump, rel=0.02) and npos.situation(close) is None

    def test_quiet_and_short_histories_are_neither(self):
        assert npos.situation(_series(UPTREND)) is None
        assert npos.situation(_series((100, 70))) is None


class TestTrackRecord:
    def test_counts_finished_runs_and_whether_they_gave_back_5pct(self):
        close = _series(UPTREND, (21, 120), (20, 105), (60, 125),   # run 1, then a 7%+ give-back
                        (21, 150), (90, 175), (80, 176))            # run 2, then a slow climb: kept going
        # run 2 and the slow climb after it count every 21 days, as in the backtest
        assert npos.track_record(close, "RISING") == (4, 1)

    def test_todays_unfinished_episode_is_not_counted(self):
        close = _series(UPTREND, (21, 120), (20, 105), (60, 125), (21, 150))
        assert npos.track_record(close, "RISING") == (1, 1)

    def test_pullbacks_count_whether_it_was_higher_3_months_later(self):
        close = _series(UPTREND, (15, 88), (80, 110), (20, 115), (15, 101), (80, 95), (60, 96))
        assert npos.track_record(close, "PULLBACK") == (2, 1)


TODAY = date(2026, 12, 21)
SIT = {"situation": "RISING", "price": 120.0}


@pytest.mark.parametrize("prev,expected", [
    ({"latest": None, "last_asked": None}, True),
    ({"latest": {"call_date": "2026-12-18"}, "last_asked": {"call_date": "2026-12-18", "situation": "RISING", "price": 118.0}}, False),
    ({"latest": {"call_date": "2026-12-10"}, "last_asked": {"call_date": "2026-12-10", "situation": "RISING", "price": 118.0}}, True),
    ({"latest": {"call_date": "2026-12-18"}, "last_asked": {"call_date": "2026-12-14", "situation": "RISING", "price": 118.0}}, True),
    ({"latest": {"call_date": "2026-12-18"}, "last_asked": {"call_date": "2026-12-18", "situation": "PULLBACK", "price": 118.0}}, True),
    ({"latest": {"call_date": "2026-12-18"}, "last_asked": {"call_date": "2026-12-18", "situation": "RISING", "price": 111.0}}, True),
], ids=["first time", "same facts carry", "episode broke off", "a week old", "situation changed", "price moved 8%"])
def test_when_the_ai_is_asked_again(prev, expected):
    assert npos.should_ask(prev, SIT, TODAY) is expected


NEED = {"situation": "RISING", "price": 120.0, "change_21d_pct": 20.0, "change_63d_pct": 28.0, "off_high_63d_pct": 0.0,
        "analyst_upside_pct": 12.0, "analyst_count": 20, "track_cases": 13, "track_hits": 10, "ask": True}


class TestQuestion:
    def test_names_the_move_that_triggered_it(self):
        assert "up 20.0% in the past month" in npos.question("ZZQ", {**NEED, "track_since": 2021})
        slow = npos.question("ZZQ", {**NEED, "change_21d_pct": 6.0, "track_since": 2021})
        assert "up 28.0% over the past 3 months" in slow

    @pytest.mark.parametrize("upside,count,expected", [
        (12.0, 20, "target is 12% above today's price (20 analysts)"),
        (-4.0, None, "target is 4% below today's price;"),
        (None, 20, None),
    ])
    def test_analyst_target_is_a_fact_not_a_rule(self, upside, count, expected):
        for sit in ({**NEED, "track_since": 2021}, {**NEED, "situation": "PULLBACK", "off_high_63d_pct": -12.0, "track_since": 2021}):
            q = npos.question("ZZQ", {**sit, "analyst_upside_pct": upside, "analyst_count": count})
            assert (expected in q) if expected else ("analyst price target" not in q)
A = {"category": "BOOK_SOME", "one_liner": "Results out Dec 3; nothing big ahead; gave back gains after 10 of 13 runs.",
     "findings": [{"text": "Q3 results beat, Dec 3", "source": "https://example.com/q3"}]}


class TestPayload:
    def test_fresh_call_carries_both_opinions(self):
        p = npos.build_payload("ZZPC", "2026-12-21", NEED, A, {"category": "LET_IT_RUN", "one_liner": "Launch Mar 3."})
        assert p["carry"] is False and p["category_a"] == "BOOK_SOME" and p["category_b"] == "LET_IT_RUN"
        assert json.loads(p["findings_a"])[0]["source"] == "https://example.com/q3"
        assert (p["change_63d_pct"], p["analyst_upside_pct"]) == (28.0, 12.0)

    def test_a_bad_gemini_answer_is_dropped_not_fatal(self):
        p = npos.build_payload("ZZPC", "2026-12-21", NEED, A, {"category": "SELL", "one_liner": "x"})
        assert "category_b" not in p

    @pytest.mark.parametrize("a", [None, {**A, "category": "ACCUMULATE"}, {**A, "one_liner": ""}, {**A, "one_liner": "x" * 221}])
    def test_refuses_a_missing_or_invalid_claude_answer(self, a):
        with pytest.raises(ValueError):
            npos.build_payload("ZZPC", "2026-12-21", NEED, a, None)

    def test_carry_needs_no_ai_files(self):
        p = npos.build_payload("ZZPC", "2026-12-21", {**NEED, "ask": False}, None, None)
        assert p["carry"] is True and "category_a" not in p

    def test_matches_the_backend_contract(self):
        from schemas import IngestPositionCallRequest
        p = npos.build_payload("ZZPC", "2026-12-21", NEED, A, {"category": "LET_IT_RUN", "one_liner": "Launch."})
        assert set(p) <= set(IngestPositionCallRequest.model_fields)


def _post(client, **body):
    base = {"ticker": "ZZPE", "situation": "RISING", "price": 120.0, "change_21d_pct": 20.0,
            "track_cases": 13, "track_hits": 10}
    return client.post("/jobs/ingest-position-call", params=SECRET, json={**base, **body})


class TestEndpoints:
    def test_save_carry_and_latest(self, client: TestClient):
        r = _post(client, call_date="2026-12-15", category_a="BOOK_SOME", one_liner_a="Nothing ahead.",
                  findings_a='[{"text": "t", "source": "s"}]', category_b="LET_IT_RUN", one_liner_b="Launch.",
                  change_63d_pct=31.0, analyst_upside_pct=8.5)
        assert r.status_code == 200 and r.json()["asked"] is True
        assert _post(client, call_date="2026-12-16", price=122.0, carry=True).status_code == 200

        latest = client.get("/jobs/position-call-latest", params={"ticker": "zzpe", **SECRET}).json()
        assert latest["latest"]["call_date"] == "2026-12-16"
        assert latest["last_asked"] == {"call_date": "2026-12-15", "situation": "RISING", "price": 120.0}

        os.environ["ADMIN_SECRET"] = "pc-admin"
        calls = client.get("/jobs/admin/position-calls", params={"x_admin_secret": "pc-admin", "days": 4000}).json()["calls"]
        carried = next(c for c in calls if c["ticker"] == "ZZPE" and c["call_date"] == "2026-12-16")
        assert carried["asked"] is False and carried["price"] == 122.0
        assert carried["category_a"] == "BOOK_SOME" and carried["asked_date"] == "2026-12-15" and carried["category_b"] == "LET_IT_RUN"
        asked = next(c for c in calls if c["ticker"] == "ZZPE" and c["call_date"] == "2026-12-15")
        assert (asked["change_63d_pct"], asked["analyst_upside_pct"]) == (31.0, 8.5)

    def test_same_night_is_updated_not_duplicated(self, client: TestClient):
        _post(client, ticker="ZZPF", call_date="2026-12-15", category_a="BOOK_SOME", one_liner_a="First.")
        _post(client, ticker="ZZPF", call_date="2026-12-15", category_a="LET_IT_RUN", one_liner_a="Second.")
        calls = client.get("/jobs/admin/position-calls", params={"x_admin_secret": os.environ.get("ADMIN_SECRET", ""), "days": 4000}).json()["calls"]
        assert [c["one_liner_a"] for c in calls if c["ticker"] == "ZZPF"] == ["Second."]

    def test_a_same_day_retry_keeps_tonights_call(self, client: TestClient):
        _post(client, ticker="ZZPJ", call_date="2026-12-15", category_a="BOOK_SOME", one_liner_a="Asked tonight.")
        r = _post(client, ticker="ZZPJ", call_date="2026-12-15", carry=True)
        assert r.status_code == 200 and r.json() == {"status": "unchanged", "ticker": "ZZPJ", "asked": True}

    def test_carry_with_nothing_before_is_refused(self, client: TestClient):
        assert _post(client, ticker="ZZPG", call_date="2026-12-15", carry=True).status_code == 409

    @pytest.mark.parametrize("body", [
        {"category_a": "ACCUMULATE", "one_liner_a": "x"},
        {"category_a": "BOOK_SOME", "one_liner_a": "  "},
        {"category_a": "BOOK_SOME", "one_liner_a": "x", "category_b": "SELL"},
        {"situation": "FALLING", "category_a": "WAIT", "one_liner_a": "x"},
    ])
    def test_invalid_calls_are_refused(self, client: TestClient, body):
        assert _post(client, ticker="ZZPH", call_date="2026-12-15", **body).status_code == 422

    def test_needs_the_job_secret(self, client: TestClient):
        r = client.post("/jobs/ingest-position-call", params={"x_job_secret": "wrong"},
                        json={"ticker": "ZZPI", "call_date": "2026-12-15", "situation": "RISING", "price": 1.0})
        assert r.status_code == 401


def test_check_puts_the_analyst_target_in_the_question(tmp_path):
    from unittest.mock import MagicMock, patch
    close = _series(UPTREND, (21, 120))
    rows = [{"Date": d.strftime("%Y-%m-%d"), "Close": float(v)} for d, v in close.items()]
    (tmp_path / "raw_ZZCK.json").write_text(json.dumps({"history_json": json.dumps(rows)}))
    (tmp_path / "summary_ZZCK.json").write_text(json.dumps({"upside_pct": 18.4, "analyst_count": 31}))
    resp = MagicMock(json=lambda: {"latest": None, "last_asked": None})
    with patch("requests.get", return_value=resp):
        assert npos.check("ZZCK", str(tmp_path), TODAY, "http://x", "s") == 0
    need = json.loads((tmp_path / "position_need_ZZCK.json").read_text())
    assert need["ask"] is True and need["analyst_upside_pct"] == 18.4
    assert "18% above today's price (31 analysts)" in need["question"]


def test_gemini_judges_the_research_without_seeing_claudes_answer(monkeypatch, tmp_path):
    seen = {}

    class Client:
        def __init__(self, **kw):
            seen["client"] = kw
            self.models = SimpleNamespace(generate_content=self._generate)

        def _generate(self, **kw):
            seen["call"] = kw
            return SimpleNamespace(text=json.dumps({"category": "LET_IT_RUN", "one_liner": "Launch Mar 3."}))

    genai = ModuleType("google.genai")
    types = ModuleType("google.genai.types")
    types.HttpOptions = types.GenerateContentConfig = types.ThinkingConfig = lambda **kw: kw
    genai.Client, genai.types = Client, types
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", types)
    monkeypatch.setattr(google, "genai", genai, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(sys, "argv", ["nightly_position_b.py", "ZZGP"])
    files = {"need": Path("/tmp/position_need_ZZGP.json"), "summary": Path("/tmp/summary_ZZGP.json"),
             "a": Path("/tmp/position_a_ZZGP.json"), "b": Path("/tmp/position_b_ZZGP.json"),
             "memory": Path("/tmp/memory_ZZGP.txt")}
    files["memory"].write_text("Ran another 20% after the last 'fully priced' call.")
    files["need"].write_text(json.dumps({**NEED, "question": npos.question("ZZGP", {**NEED, "track_since": 2021})}))
    files["summary"].write_text(json.dumps({"news": ["Headline one"], "earnings_date": "2027-02-25"}))
    files["a"].write_text(json.dumps(A))
    try:
        runpy.run_path(str(REPO / "scripts" / "nightly_position_b.py"), run_name="__main__")
        assert json.loads(files["b"].read_text())["category"] == "LET_IT_RUN"
    finally:
        for f in files.values():
            f.unlink(missing_ok=True)
    prompt = seen["call"]["contents"]
    assert "Q3 results beat, Dec 3" in prompt and "Headline one" in prompt and "10 times" in prompt
    assert "3-month change 28.0%" in prompt and "12% above today's price (20 analysts)" in prompt
    assert "Ran another 20% after the last 'fully priced' call." in prompt
    assert A["one_liner"] not in prompt and "BOOK_SOME" not in prompt.split("Research found")[1].split("Reply with")[0]
    assert seen["client"]["http_options"] == {"api_version": "v1beta"}
    assert seen["call"]["model"] == "gemini-3.8-flash" and seen["call"]["config"]["thinking_config"] == {"thinking_level": "low"}
    assert seen["call"]["config"]["response_mime_type"] == "application/json"


class TestNightlyWiring:
    workflow = (REPO / ".github" / "workflows" / "nightly.yml").read_text()

    def test_agent_can_search_the_web(self):
        """claude-code-action@beta's agent mode always disallows WebSearch, whatever allowed_tools
        says (every batch on 2026-12-22 got "No such tool available"); v1 honours --allowedTools."""
        assert "anthropics/claude-code-action@v1" in self.workflow
        tools = re.search(r'--allowedTools "([^"]+)"', self.workflow).group(1).split(",")
        assert "WebSearch" in tools and "--disallowedTools" not in self.workflow

    def test_every_batch_gets_the_runs_single_date(self):
        assert "RUN_DATE: ${{ needs.split.outputs.run_date }}" in self.workflow

    def test_call_date_is_the_runs_date(self, monkeypatch):
        from unittest.mock import patch
        monkeypatch.setenv("BACKEND_URL", "http://x"); monkeypatch.setenv("JOB_SECRET", "s")
        monkeypatch.setenv("RUN_DATE", "2026-12-15")
        with patch.object(npos, "check", return_value=0) as check:
            npos.main(["check", "zzrd"])
        assert check.call_args.args[:3] == ("ZZRD", "/tmp", date(2026, 12, 15))

    def test_position_step_runs_after_the_verdict_is_saved(self):
        order = [self.workflow.index(s) for s in (
            "scripts/nightly_ingest_analysis.py TICKER",
            "scripts/nightly_position.py check TICKER",
            "scripts/nightly_position_b.py TICKER",
            "scripts/nightly_position.py save TICKER",
            "## Step 5")]
        assert order == sorted(order)

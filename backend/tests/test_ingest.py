"""
Tests for POST /jobs/ingest-analysis and GET /jobs/admin/analyzed-today.
Covers field mapping, upsert logic, fundamentals, and secret validation.
"""
from datetime import date, timedelta
import pytest
from fastapi.testclient import TestClient


GOOD_SECRET = "test-job-secret"
ADMIN_SECRET = "test-admin-secret"

_BASE = {
    "ticker": "TSLA",
    "analysis_date": str(date.today()),
    "verdict": "BUY",
    "current_price": 250.00,
    "price_change_pct": 1.5,
    "week52_high": 300.00,
    "week52_low": 150.00,
    "week52_position_pct": 66.7,
    "ma50": 240.00,
    "ma200": 220.00,
    "rsi": 58.5,
    "analyst_consensus": "BUY",
    "entry_target": 245.00,
    "exit_target": 290.00,
    "stop_loss": 230.00,
    "hold_period": "2-4 weeks",
    "reasoning": "Strong momentum and improving margins.",
    "news_summary": "Tesla beats Q4 deliveries estimate.",
    "ripple_analysis": "Positive for EV supply chain.",
    "is_important_day": False,
    "importance_reason": "",
}

_FUNDAMENTALS = {
    "pe_trailing": 45.2,
    "pe_forward": 30.1,
    "revenue_growth": 0.19,
    "earnings_growth": 0.25,
    "profit_margin": 0.15,
    "debt_to_equity": 0.8,
    "free_cashflow": 4_500_000_000.0,
    "return_on_equity": 0.22,
    "beta": 2.1,
    "short_float_pct": 0.03,
    "short_ratio": 1.5,
    "inst_ownership_pct": 0.65,
    "insider_ownership_pct": 0.14,
    "sp500_52w_change": 0.25,
    "stock_52w_change": 0.42,
    "dividend_yield": None,
    "market_cap": 800_000_000_000.0,
    "sector": "Consumer Cyclical",
    "industry": "Auto Manufacturers",
}


class TestIngestSecurity:
    def test_bad_secret_returns_401(self, client: TestClient):
        r = client.post(
            "/jobs/ingest-analysis",
            params={"x_job_secret": "wrong"},
            json=_BASE,
        )
        assert r.status_code == 401

    def test_missing_secret_returns_401(self, client: TestClient):
        r = client.post("/jobs/ingest-analysis", json=_BASE)
        assert r.status_code == 401

    def test_good_secret_accepted(self, client: TestClient):
        payload = {**_BASE, "ticker": "AMZN", "analysis_date": str(date.today() - timedelta(days=5))}
        r = client.post(
            "/jobs/ingest-analysis",
            params={"x_job_secret": GOOD_SECRET},
            json=payload,
        )
        assert r.status_code == 200
        assert r.json()["status"] in ("created", "updated")


class TestIngestCreate:
    def test_creates_new_analysis(self, client: TestClient):
        payload = {**_BASE, "ticker": "GOOGL", "analysis_date": str(date.today())}
        r = client.post(
            "/jobs/ingest-analysis",
            params={"x_job_secret": GOOD_SECRET},
            json=payload,
        )
        assert r.status_code == 200
        assert r.json() == {"status": "created", "ticker": "GOOGL"}

    @pytest.mark.parametrize("ticker,model,day,expected", [
        ("GCA", "gemini-3.8-flash", date(2026, 12, 31), 1000 / 1e6 * 0.75 + 500 / 1e6 * 3.75),
        ("GCB", "gemini-3.8-flash", date(2027, 1, 1), 1000 / 1e6 * 1.50 + 500 / 1e6 * 7.50),
        ("GCC", "gemini-2.5-flash", date(2027, 1, 1), 1000 / 1e6 * 0.30 + 500 / 1e6 * 2.50),
        ("GCD", "gemini-9-unknown", date(2027, 1, 1), None),
    ])
    def test_gemini_cost_uses_the_model_that_answered(self, client: TestClient, db_session, ticker, model, day, expected):
        from models import StockAnalysis
        payload = {**_BASE, "ticker": ticker, "analysis_date": str(day),
                   "gemini_model": model, "gemini_tokens_input": 1000, "gemini_tokens_output": 500}
        assert client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload).status_code == 200
        row = db_session.query(StockAnalysis).filter_by(ticker=ticker).one()
        assert row.cost_usd == (None if expected is None else pytest.approx(expected))

    def test_fundamentals_are_persisted(self, client: TestClient):
        from fastapi.testclient import TestClient
        from routers.auth import get_current_user
        from unittest.mock import patch

        payload = {**_BASE, **_FUNDAMENTALS, "ticker": "MSFT", "analysis_date": str(date.today())}
        r = client.post(
            "/jobs/ingest-analysis",
            params={"x_job_secret": GOOD_SECRET},
            json=payload,
        )
        assert r.status_code == 200

        # Retrieve and verify fundamentals via /analysis endpoint
        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "fund@example.com", "name": "Fund"}):
            r2 = client.get("/analysis/MSFT/latest", params={"id_token": "fake"})
        assert r2.status_code == 200
        data = r2.json()
        assert data["pe_trailing"] == pytest.approx(45.2, rel=1e-3)
        assert data["pe_forward"] == pytest.approx(30.1, rel=1e-3)
        assert data["revenue_growth"] == pytest.approx(0.19, rel=1e-3)
        assert data["profit_margin"] == pytest.approx(0.15, rel=1e-3)
        assert data["beta"] == pytest.approx(2.1, rel=1e-3)
        assert data["short_float_pct"] == pytest.approx(0.03, rel=1e-3)
        assert data["inst_ownership_pct"] == pytest.approx(0.65, rel=1e-3)
        assert data["market_cap"] == pytest.approx(800_000_000_000.0, rel=1e-3)
        assert data["sector"] == "Consumer Cyclical"
        assert data["industry"] == "Auto Manufacturers"

    def test_stop_loss_and_hold_period_persisted(self, client: TestClient):
        from unittest.mock import patch

        payload = {**_BASE, "ticker": "NVDA", "analysis_date": str(date.today()),
                   "stop_loss": 460.00, "hold_period": "3-5 days"}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "sl@example.com", "name": "SL"}):
            r = client.get("/analysis/NVDA/latest", params={"id_token": "fake"})
        data = r.json()
        assert data["stop_loss"] == pytest.approx(460.00)
        assert data["hold_period"] == "3-5 days"

    def test_is_important_day_flag(self, client: TestClient):
        from unittest.mock import patch

        payload = {**_BASE, "ticker": "MRVL", "analysis_date": str(date.today()),
                   "is_important_day": True, "importance_reason": "Earnings beat, verdict reversal"}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "imp@example.com", "name": "Imp"}):
            r = client.get("/analysis/MRVL/latest", params={"id_token": "fake"})
        data = r.json()
        assert data["is_important_day"] is True
        assert "reversal" in data["importance_reason"]


class TestIngestUpsert:
    def test_duplicate_ingest_updates_not_duplicates(self, client: TestClient):
        from unittest.mock import patch

        payload = {**_BASE, "ticker": "META", "analysis_date": str(date.today()),
                   "verdict": "HOLD", "reasoning": "First pass."}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)

        payload2 = {**payload, "verdict": "BUY", "reasoning": "Updated with new data."}
        r = client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload2)
        assert r.json()["status"] == "updated"

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "meta@example.com", "name": "Meta"}):
            hist = client.get("/analysis/META/history", params={"id_token": "fake"})
        assert len(hist.json()) == 1
        assert hist.json()[0]["verdict"] == "BUY"

    def test_different_dates_create_separate_rows(self, client: TestClient):
        from unittest.mock import patch

        yesterday = str(date.today() - timedelta(days=1))
        today = str(date.today())
        for d in (yesterday, today):
            client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                        json={**_BASE, "ticker": "AAPL2", "analysis_date": d})

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "dates@example.com", "name": "Dates"}):
            hist = client.get("/analysis/AAPL2/history", params={"id_token": "fake"})
        assert len(hist.json()) == 2


class TestBuySignalFloor:
    """Regression: the nightly.yml prompt's "CONVICTION FLOOR: signal_convergence_score
    < 5 -> WATCH" was only ever a written instruction to the LLM agent — nothing
    enforced it server-side, the same gap that let rsi silently vanish from most
    nightly posts. Checked against real production BUY outcomes: score 5-6 are a coin
    flip or actively negative, 7+ shows a real edge. Raised the floor to 7 and enforce
    it deterministically at ingest, regardless of what the agent submitted."""

    def test_buy_below_floor_is_downgraded_to_watch(self, client: TestClient):
        from unittest.mock import patch
        payload = {**_BASE, "ticker": "FLOOR1", "analysis_date": str(date.today()),
                   "verdict": "BUY", "signal_convergence_score": 6}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "floor1@example.com", "name": "Floor"}):
            hist = client.get("/analysis/FLOOR1/history", params={"id_token": "fake"})
        assert hist.json()[0]["verdict"] == "WATCH"

    def test_buy_at_floor_is_kept(self, client: TestClient):
        from unittest.mock import patch
        payload = {**_BASE, "ticker": "FLOOR2", "analysis_date": str(date.today()),
                   "verdict": "BUY", "signal_convergence_score": 7}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "floor2@example.com", "name": "Floor"}):
            hist = client.get("/analysis/FLOOR2/history", params={"id_token": "fake"})
        assert hist.json()[0]["verdict"] == "BUY"

    def test_buy_with_no_score_is_not_touched(self, client: TestClient):
        """No signal_convergence_score at all (e.g. an older/different code path) must
        not be treated as "below floor" — only an explicit low score downgrades."""
        from unittest.mock import patch
        payload = {**_BASE, "ticker": "FLOOR3", "analysis_date": str(date.today()), "verdict": "BUY"}
        payload.pop("signal_convergence_score", None)
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "floor3@example.com", "name": "Floor"}):
            hist = client.get("/analysis/FLOOR3/history", params={"id_token": "fake"})
        assert hist.json()[0]["verdict"] == "BUY"

    def test_non_buy_verdicts_are_never_touched_by_the_floor(self, client: TestClient):
        from unittest.mock import patch
        payload = {**_BASE, "ticker": "FLOOR4", "analysis_date": str(date.today()),
                   "verdict": "WATCH", "signal_convergence_score": 2}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "floor4@example.com", "name": "Floor"}):
            hist = client.get("/analysis/FLOOR4/history", params={"id_token": "fake"})
        assert hist.json()[0]["verdict"] == "WATCH"


class TestAnalyzedToday:
    def test_bad_admin_secret_returns_401(self, client: TestClient):
        r = client.get("/jobs/admin/analyzed-today", params={"x_admin_secret": "bad"})
        assert r.status_code == 401

    def test_analyzed_today_includes_ingested_ticker(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        payload = {**_BASE, "ticker": "SNAP", "analysis_date": str(date.today())}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)

        r = client.get("/jobs/admin/analyzed-today", params={"x_admin_secret": "test-admin-secret"})
        assert r.status_code == 200
        assert "SNAP" in r.json()["analyzed"]
        assert r.json()["date"] == str(date.today())

    def test_analyzed_today_excludes_old_dates(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        payload = {**_BASE, "ticker": "OLD1", "analysis_date": str(date.today() - timedelta(days=1))}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)

        r = client.get("/jobs/admin/analyzed-today", params={"x_admin_secret": "test-admin-secret"})
        assert "OLD1" not in r.json()["analyzed"]


class TestIngestSnapshot:
    def test_snapshot_saves_and_returns_saved(self, client: TestClient):
        payload = {
            "ticker": "SNAP1",
            "cache_date": str(date.today()),
            "info_json": '{"currentPrice": 100.0}',
            "history_json": '[{"Date": "2026-01-01", "Close": 99.0}]',
            "news_json": '[{"title": "SNAP1 earnings beat"}]',
            "calendar_json": '{"Earnings Date": ["2026-07-15"]}',
        }
        r = client.post("/jobs/ingest-snapshot", params={"x_job_secret": GOOD_SECRET}, json=payload)
        assert r.status_code == 200
        assert r.json()["status"] == "saved"
        assert r.json()["ticker"] == "SNAP1"

    def test_snapshot_rejects_bad_secret(self, client: TestClient):
        payload = {"ticker": "X", "cache_date": str(date.today())}
        r = client.post("/jobs/ingest-snapshot", params={"x_job_secret": "wrong"}, json=payload)
        assert r.status_code == 401

    def test_snapshot_upserts_on_same_date(self, client: TestClient):
        payload = {
            "ticker": "UPSRT",
            "cache_date": str(date.today()),
            "info_json": '{"currentPrice": 50.0}',
        }
        r1 = client.post("/jobs/ingest-snapshot", params={"x_job_secret": GOOD_SECRET}, json=payload)
        assert r1.status_code == 200

        payload["info_json"] = '{"currentPrice": 55.0}'
        r2 = client.post("/jobs/ingest-snapshot", params={"x_job_secret": GOOD_SECRET}, json=payload)
        assert r2.status_code == 200
        assert r2.json()["status"] == "saved"

    def test_snapshot_accepts_null_fields(self, client: TestClient):
        payload = {"ticker": "MINML", "cache_date": str(date.today())}
        r = client.post("/jobs/ingest-snapshot", params={"x_job_secret": GOOD_SECRET}, json=payload)
        assert r.status_code == 200


class TestIngestSimpleFields:
    """Ingest must pre-generate plain-English fields — the UI's default Simple mode
    otherwise falls back to a live translation on every card expand, for every user."""

    def test_ingest_triggers_simple_fields_generation(self, client: TestClient):
        from unittest.mock import AsyncMock, patch

        payload = {**_BASE, "ticker": "SIMPF", "analysis_date": str(date.today())}
        with patch("services.simple_fields.generate_simple_fields", new_callable=AsyncMock) as gen:
            r = client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
            assert r.status_code == 200
            # TestClient runs background tasks synchronously after the response
            gen.assert_called_once()
            analysis_arg = gen.call_args.args[0]
            assert analysis_arg.ticker == "SIMPF"

    def test_update_path_also_triggers_generation(self, client: TestClient):
        from unittest.mock import AsyncMock, patch

        payload = {**_BASE, "ticker": "SIMPG", "analysis_date": str(date.today())}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
        with patch("services.simple_fields.generate_simple_fields", new_callable=AsyncMock) as gen:
            r = client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
            assert r.json()["status"] == "updated"
            gen.assert_called_once()

    def test_skips_rows_that_already_have_simple_fields(self, client: TestClient, db_session):
        from unittest.mock import AsyncMock, patch
        from models import StockAnalysis

        payload = {**_BASE, "ticker": "SIMPH", "analysis_date": str(date.today())}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
        row = db_session.query(StockAnalysis).filter(StockAnalysis.ticker == "SIMPH").first()
        row.reasoning_simple = "Already simplified."
        db_session.commit()

        with patch("services.simple_fields.generate_simple_fields", new_callable=AsyncMock) as gen:
            client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)
            gen.assert_not_called()


class TestIngestHorizon:
    """TickerHorizon is ticker-keyed, not date-keyed — horizon-weekly.yml only calls
    ingest-horizon for tickers it actually recomputed; reuse weeks don't call it at all,
    and the existing row (untouched) still merges correctly into analysis responses."""

    def test_bad_secret_returns_401(self, client: TestClient):
        r = client.post("/jobs/ingest-horizon", params={"x_job_secret": "wrong"},
                         json={"ticker": "THZ1", "computed_date": str(date.today()),
                               "time_horizon_fit": "LONG_TERM_HOLD"})
        assert r.status_code == 401

    def test_creates_new_horizon_and_merges_into_latest_analysis(self, client: TestClient):
        from unittest.mock import patch

        today = str(date.today())
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                    json={**_BASE, "ticker": "THZ1", "analysis_date": today})
        r = client.post("/jobs/ingest-horizon", params={"x_job_secret": GOOD_SECRET},
                         json={"ticker": "THZ1", "computed_date": today,
                               "time_horizon_fit": "LONG_TERM_HOLD",
                               "time_horizon_reasoning": "Durable moat."})
        assert r.status_code == 200
        assert r.json() == {"status": "saved", "ticker": "THZ1"}

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "thz1@example.com", "name": "T"}):
            resp = client.get("/analysis/THZ1/latest", params={"id_token": "fake"})
        data = resp.json()
        assert data["time_horizon_fit"] == "LONG_TERM_HOLD"
        assert data["time_horizon_reasoning"] == "Durable moat."
        assert data["time_horizon_last_computed"] == today

    def test_reingest_updates_existing_row_not_a_duplicate(self, client: TestClient):
        from unittest.mock import patch

        day1 = str(date.today() - timedelta(days=10))
        today = str(date.today())
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                    json={**_BASE, "ticker": "THZ2", "analysis_date": today})
        client.post("/jobs/ingest-horizon", params={"x_job_secret": GOOD_SECRET},
                    json={"ticker": "THZ2", "computed_date": day1,
                          "time_horizon_fit": "SHORT_TERM_TRADE_ONLY",
                          "time_horizon_reasoning": "Weak balance sheet."})
        client.post("/jobs/ingest-horizon", params={"x_job_secret": GOOD_SECRET},
                    json={"ticker": "THZ2", "computed_date": today,
                          "time_horizon_fit": "LONG_TERM_HOLD",
                          "time_horizon_reasoning": "Debt paid down, margins recovered."})

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "thz2@example.com", "name": "T"}):
            resp = client.get("/analysis/THZ2/latest", params={"id_token": "fake"})
        data = resp.json()
        assert data["time_horizon_fit"] == "LONG_TERM_HOLD"
        assert data["time_horizon_last_computed"] == today

    def test_no_ingest_call_means_horizon_fields_stay_null(self, client: TestClient):
        """A reuse week: horizon-weekly.yml simply never calls ingest-horizon for this
        ticker. Confirms absence (not a resend) is the correct no-op."""
        from unittest.mock import patch

        payload = {**_BASE, "ticker": "THZ4", "analysis_date": str(date.today())}
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET}, json=payload)

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "thz4@example.com", "name": "T"}):
            r = client.get("/analysis/THZ4/latest", params={"id_token": "fake"})
        data = r.json()
        assert data["time_horizon_fit"] is None
        assert data["time_horizon_last_computed"] is None

    def test_horizon_persists_across_new_nightly_analysis_rows(self, client: TestClient):
        """The whole point of decoupling onto its own table: a new StockAnalysis row from
        the next Mon-Fri nightly run must still carry the existing horizon judgment via
        the join, even though horizon-weekly.yml did nothing that day."""
        from unittest.mock import patch

        day1 = str(date.today() - timedelta(days=1))
        today = str(date.today())
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                    json={**_BASE, "ticker": "THZ9", "analysis_date": day1})
        client.post("/jobs/ingest-horizon", params={"x_job_secret": GOOD_SECRET},
                    json={"ticker": "THZ9", "computed_date": day1,
                          "time_horizon_fit": "BOTH", "time_horizon_reasoning": "Fine either way."})

        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                    json={**_BASE, "ticker": "THZ9", "analysis_date": today, "verdict": "SELL"})

        with patch("routers.auth.id_token.verify_oauth2_token",
                   return_value={"email": "thz9@example.com", "name": "T"}):
            r = client.get("/analysis/THZ9/latest", params={"id_token": "fake"})
        data = r.json()
        assert data["verdict"] == "SELL"
        assert data["time_horizon_fit"] == "BOTH"          # still there
        assert data["time_horizon_last_computed"] == day1  # unchanged — no recompute happened


class TestLastHorizonEndpoint:
    def test_bad_admin_secret_returns_401(self, client: TestClient):
        r = client.get("/jobs/admin/last-horizon", params={"x_admin_secret": "bad"})
        assert r.status_code == 401

    def test_returns_horizon_snapshot_for_requested_ticker(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        client.post("/jobs/ingest-horizon", params={"x_job_secret": GOOD_SECRET},
                    json={"ticker": "THZ5", "computed_date": str(date.today()),
                          "time_horizon_fit": "AVOID", "time_horizon_reasoning": "Structural decline.",
                          "pe_forward": 30.1, "revenue_cagr_3y": -0.05, "margin_trend_3y": "CONTRACTING",
                          "inst_ownership_trend": "DISTRIBUTING"})

        r = client.get("/jobs/admin/last-horizon",
                        params={"x_admin_secret": "test-admin-secret", "tickers": "THZ5"})
        assert r.status_code == 200
        horizons = r.json()["horizons"]
        assert horizons["THZ5"]["time_horizon_fit"] == "AVOID"
        assert horizons["THZ5"]["pe_forward"] == pytest.approx(30.1, rel=1e-3)
        assert horizons["THZ5"]["margin_trend_3y"] == "CONTRACTING"
        assert horizons["THZ5"]["inst_ownership_trend"] == "DISTRIBUTING"

    def test_tickers_filter_scopes_query(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        for t in ("THZ6", "THZ7"):
            client.post("/jobs/ingest-horizon", params={"x_job_secret": GOOD_SECRET},
                        json={"ticker": t, "computed_date": str(date.today()),
                              "time_horizon_fit": "BOTH", "time_horizon_reasoning": "Fine either way."})

        r = client.get("/jobs/admin/last-horizon",
                        params={"x_admin_secret": "test-admin-secret", "tickers": "THZ6"})
        horizons = r.json()["horizons"]
        assert "THZ6" in horizons
        assert "THZ7" not in horizons  # filtered out — not part of this batch's request

    def test_ticker_never_judged_is_omitted(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        r = client.get("/jobs/admin/last-horizon",
                        params={"x_admin_secret": "test-admin-secret", "tickers": "THZ8"})
        assert "THZ8" not in r.json()["horizons"]


class TestFundamentalsHistoryEndpoint:
    """Feeds scripts/compute_fundamentals_trend.py — self-derived trend from a ticker's
    own accumulated stock_analyses rows, zero new external API cost."""

    def test_bad_admin_secret_returns_401(self, client: TestClient):
        r = client.get("/jobs/admin/fundamentals-history", params={"x_admin_secret": "bad"})
        assert r.status_code == 401

    def test_no_tickers_param_returns_empty(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"
        r = client.get("/jobs/admin/fundamentals-history", params={"x_admin_secret": "test-admin-secret"})
        assert r.json() == {"fundamentals": {}}

    def test_returns_dated_series_for_requested_ticker(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        day1 = str(date.today() - timedelta(days=30))
        today = str(date.today())
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                    json={**_BASE, "ticker": "FHIST1", "analysis_date": day1, "revenue_growth": 0.10})
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                    json={**_BASE, "ticker": "FHIST1", "analysis_date": today, "revenue_growth": 0.18})

        r = client.get("/jobs/admin/fundamentals-history",
                        params={"x_admin_secret": "test-admin-secret", "tickers": "FHIST1"})
        series = r.json()["fundamentals"]["FHIST1"]
        assert series[day1]["revenue_growth"] == pytest.approx(0.10, rel=1e-3)
        assert series[today]["revenue_growth"] == pytest.approx(0.18, rel=1e-3)

    def test_tickers_filter_scopes_query(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        for t in ("FHIST2", "FHIST3"):
            client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                        json={**_BASE, "ticker": t, "analysis_date": str(date.today())})

        r = client.get("/jobs/admin/fundamentals-history",
                        params={"x_admin_secret": "test-admin-secret", "tickers": "FHIST2"})
        fundamentals = r.json()["fundamentals"]
        assert "FHIST2" in fundamentals
        assert "FHIST3" not in fundamentals

    def test_days_window_excludes_old_rows(self, client: TestClient):
        import os
        os.environ["ADMIN_SECRET"] = "test-admin-secret"

        old = str(date.today() - timedelta(days=200))
        client.post("/jobs/ingest-analysis", params={"x_job_secret": GOOD_SECRET},
                    json={**_BASE, "ticker": "FHIST4", "analysis_date": old})

        r = client.get("/jobs/admin/fundamentals-history",
                        params={"x_admin_secret": "test-admin-secret", "tickers": "FHIST4", "days": 30})
        assert "FHIST4" not in r.json()["fundamentals"]

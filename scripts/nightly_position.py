"""
Nightly pipeline — position calls ("If you own it: Let it run / Book some profit / Accumulate / Wait").
Usage:
  python3 scripts/nightly_position.py check TICKER   # after Step 1: writes /tmp/position_need_TICKER.json if it qualifies
  python3 scripts/nightly_position.py save TICKER    # after Claude (+ Gemini) answered: POSTs the call
Requires BACKEND_URL and JOB_SECRET in the environment.

Only stocks in one of two situations get a call: RISING (up 15%+ in a month, or a slow climb
of 25%+ over 3 months that hasn't pulled back, above the 200-day average) or PULLBACK (10%+
below the 3-month high, still above the 200-day average). The thresholds and the track-record
definitions match the backtest the feature was designed on (130 tracked stocks, 2019-2026):
after either kind of run-up the stock fell 5%+ at some point in the next 3 months about 2 times
in 3, yet was up ~11% on average 3 months later — so the AI is asked what is still ahead, not
to call a top.
"""
import argparse
import json
import os
import sys
from datetime import date, timedelta

import pandas as pd

RISE_PCT, RISE_DAYS = 0.15, 21
CLIMB_PCT, CLIMB_DAYS = 0.25, 63
PULLBACK_PCT, HIGH_DAYS = 0.10, 63
MA_DAYS = 200
OUTCOME_DAYS, GIVE_BACK_PCT, SPACING = 63, 0.05, 21
REASK_DAYS, REASK_MOVE, EPISODE_GAP_DAYS = 7, 0.07, 4
SPLIT_UP, SPLIT_DOWN = 3.0, 0.4
MAX_ONE_LINER = 220

CATEGORIES = {"RISING": ("LET_IT_RUN", "BOOK_SOME"), "PULLBACK": ("ACCUMULATE", "WAIT")}


def masks(close: pd.Series) -> tuple[pd.Series, pd.Series]:
    above = close > close.rolling(MA_DAYS).mean()
    dipped = close / close.rolling(HIGH_DAYS).max() - 1 <= -PULLBACK_PCT
    month_run = close / close.shift(RISE_DAYS) - 1 >= RISE_PCT
    slow_climb = (close / close.shift(CLIMB_DAYS) - 1 >= CLIMB_PCT) & ~dipped
    rising = (month_run | slow_climb) & above
    pullback = dipped & above & ~rising
    return rising, pullback


def suspect_jump(close: pd.Series) -> float | None:
    """A one-day 3x rise or 60% fall in the last 3 months is almost always an unadjusted
    split in the price feed, not a real move: CAN went $0.13 -> $2.54 on 2026-12-04 and
    would otherwise have shown as a +1,075% month while it was actually down 37%."""
    step = (close / close.shift(1)).iloc[-HIGH_DAYS:]
    bad = step[(step >= SPLIT_UP) | (step <= SPLIT_DOWN)]
    return round(float(bad.iloc[-1]), 2) if len(bad) else None


def situation(close: pd.Series) -> dict | None:
    if len(close) <= MA_DAYS or suspect_jump(close) is not None:
        return None
    rising, pullback = masks(close)
    if rising.iloc[-1]:
        name = "RISING"
    elif pullback.iloc[-1]:
        name = "PULLBACK"
    else:
        return None
    price = float(close.iloc[-1])
    cases, hits = track_record(close, name)
    return {
        "situation": name,
        "price": round(price, 2),
        "change_21d_pct": round((price / float(close.iloc[-1 - RISE_DAYS]) - 1) * 100, 1),
        "change_63d_pct": round((price / float(close.iloc[-1 - CLIMB_DAYS]) - 1) * 100, 1),
        "off_high_63d_pct": round((price / float(close.iloc[-HIGH_DAYS:].max()) - 1) * 100, 1),
        "track_cases": cases,
        "track_hits": hits,
        "track_since": close.index[0].year,
    }


def track_record(close: pd.Series, name: str) -> tuple[int, int]:
    """RISING: earlier runs after which the stock gave back 5%+ within 3 months.
    PULLBACK: earlier dips after which it was higher 3 months later.
    Only moments whose 3-month outcome is already known count, so today's episode never does."""
    mask = masks(close)[0 if name == "RISING" else 1].to_numpy()
    p = close.to_numpy()
    cases = hits = 0
    last = -SPACING
    for i in range(len(p) - OUTCOME_DAYS - 1):
        if not mask[i] or i - last < SPACING:
            continue
        last = i
        cases += 1
        if name == "RISING":
            hits += bool(p[i + 1:i + 1 + OUTCOME_DAYS].min() <= p[i] * (1 - GIVE_BACK_PCT))
        else:
            hits += bool(p[i + OUTCOME_DAYS] > p[i])
    return cases, hits


def should_ask(prev: dict, sit: dict, today: date) -> bool:
    """Ask the AI again only when something changed; otherwise yesterday's answer carries
    forward, so the badge doesn't flip night to night on the same facts."""
    latest, asked = prev.get("latest"), prev.get("last_asked")
    if not latest or not asked:
        return True
    if date.fromisoformat(latest["call_date"]) < today - timedelta(days=EPISODE_GAP_DAYS):
        return True
    if asked["situation"] != sit["situation"]:
        return True
    if date.fromisoformat(asked["call_date"]) <= today - timedelta(days=REASK_DAYS):
        return True
    return abs(sit["price"] / asked["price"] - 1) >= REASK_MOVE


def analyst_line(upside_pct: float | None, count: int | None) -> str:
    if upside_pct is None:
        return ""
    where = f"{abs(upside_pct):.0f}% {'above' if upside_pct >= 0 else 'below'} today's price"
    who = f" ({count} analysts)" if count else ""
    return f" The average analyst price target is {where}{who}; targets tend to follow the price, so weigh it lightly."


def question(ticker: str, sit: dict) -> str:
    n, k, since = sit["track_cases"], sit["track_hits"], sit["track_since"]
    analysts = analyst_line(sit.get("analyst_upside_pct"), sit.get("analyst_count"))
    if sit["situation"] == "RISING":
        record = f"After {n} similar runs since {since}, it gave back 5%+ within three months {k} times." if n else "No earlier runs like this to compare."
        move = (f"up {sit['change_21d_pct']}% in the past month" if sit["change_21d_pct"] >= RISE_PCT * 100
                else f"up {sit['change_63d_pct']}% over the past 3 months")
        return (
            f"{ticker} is {move} and is in a long-term uptrend. {record}{analysts}\n"
            "Choose for someone who already owns it:\n"
            "- LET_IT_RUN: a specific catalyst is still ahead (launch, earnings, deal, approval) that the price "
            "does not already reflect, or business momentum is clearly accelerating.\n"
            "- BOOK_SOME: the known catalysts have already happened or are priced in, and nothing specific ahead "
            "is likely to push it much higher soon. This means selling part of the position, not all of it.\n"
            "Do not try to call a top; decide on whether something concrete is still ahead."
        )
    record = f"After {n} similar dips since {since}, it was higher three months later {k} times." if n else "No earlier dips like this to compare."
    return (
        f"{ticker} is {abs(sit['off_high_63d_pct'])}% below its 3-month high but still above its 200-day average. {record}{analysts}\n"
        "Choose for someone deciding whether to add:\n"
        "- ACCUMULATE: the drop is market- or sector-wide, or an overreaction, and nothing found damages the business.\n"
        "- WAIT: company-specific bad news (guidance cut, lost customer, investigation, fundamental downgrade), "
        "or the fall is still accelerating.\n"
        "Decide on why it fell, not on how far."
    )


ANSWER_RULES = (
    f"one_liner: one plain-English sentence, at most {MAX_ONE_LINER} characters, naming the specific evidence "
    "(the event and its date, or the news). You may include the track record. Every number must come from the "
    "facts above or a source you found; never invent one."
)


def validate_answer(ans: dict, sit_name: str, who: str) -> None:
    if ans.get("category") not in CATEGORIES[sit_name]:
        raise ValueError(f"{who} category {ans.get('category')!r} is not one of {CATEGORIES[sit_name]}")
    line = (ans.get("one_liner") or "").strip()
    if not line or len(line) > MAX_ONE_LINER:
        raise ValueError(f"{who} one_liner must be 1-{MAX_ONE_LINER} characters")


def _history(ticker: str, tmp: str) -> pd.Series:
    with open(f"{tmp}/raw_{ticker}.json") as f:
        rows = json.loads(json.load(f)["history_json"])
    s = pd.Series({pd.Timestamp(r["Date"][:10]): r["Close"] for r in rows}, dtype=float)
    return s.sort_index().dropna()


def _load(path: str):
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def build_payload(ticker: str, today: str, need: dict, a: dict | None, b: dict | None) -> dict:
    payload = {k: need.get(k) for k in ("situation", "price", "change_21d_pct", "change_63d_pct", "off_high_63d_pct",
                                         "analyst_upside_pct", "track_cases", "track_hits")}
    payload.update({"ticker": ticker, "call_date": today, "carry": not need["ask"]})
    if need["ask"]:
        if a is None:
            raise ValueError("Claude's answer file is missing")
        validate_answer(a, need["situation"], "Claude")
        payload.update({"category_a": a["category"], "one_liner_a": a["one_liner"].strip(),
                        "findings_a": json.dumps(a.get("findings") or [])})
        if b and b.get("category"):
            try:
                validate_answer(b, need["situation"], "Gemini")
                payload.update({"category_b": b["category"], "one_liner_b": b["one_liner"].strip()})
            except ValueError as e:
                print(f"[{ticker}] Gemini answer dropped: {e}")
    return payload


def check(ticker: str, tmp: str, today: date, backend: str, secret: str) -> int:
    import requests
    need_path = f"{tmp}/position_need_{ticker}.json"
    if os.path.exists(need_path):
        os.remove(need_path)
    close = _history(ticker, tmp)
    jump = suspect_jump(close)
    if jump is not None:
        print(f"[{ticker}] no position call — price history has a {jump}x one-day move (likely an unadjusted split)")
        return 0
    sit = situation(close)
    if sit is None:
        print(f"[{ticker}] no position call (not rising or pulled back)")
        return 0
    r = requests.get(f"{backend}/jobs/position-call-latest", params={"ticker": ticker, "x_job_secret": secret}, timeout=30)
    r.raise_for_status()
    summary = _load(f"{tmp}/summary_{ticker}.json") or {}
    sit["analyst_upside_pct"], sit["analyst_count"] = summary.get("upside_pct"), summary.get("analyst_count")
    sit["ask"] = should_ask(r.json(), sit, today)
    sit["question"] = question(ticker, sit)
    with open(need_path, "w") as f:
        json.dump(sit, f)
    print(f"[{ticker}] {sit['situation']} — {'ask the AI' if sit['ask'] else 'carry forward last answer'}")
    return 0


def save(ticker: str, tmp: str, today: date, backend: str, secret: str) -> int:
    import requests
    need = _load(f"{tmp}/position_need_{ticker}.json")
    if need is None:
        return 0
    try:
        payload = build_payload(ticker, today.isoformat(), need,
                                _load(f"{tmp}/position_a_{ticker}.json"), _load(f"{tmp}/position_b_{ticker}.json"))
    except ValueError as e:
        print(f"[{ticker}] POSITION CALL NOT SAVED — {e}. Fix /tmp/position_a_{ticker}.json and re-run save.")
        return 2
    r = requests.post(f"{backend}/jobs/ingest-position-call", params={"x_job_secret": secret}, json=payload, timeout=60)
    if r.status_code != 200:
        print(f"[{ticker}] POSITION CALL NOT SAVED — HTTP {r.status_code}: {r.text[:300]}")
        return 1
    if r.json().get("status") == "unchanged":
        print(f"[{ticker}] position call already saved tonight — kept")
    else:
        print(f"[{ticker}] position call saved ({'carried forward' if payload['carry'] else payload['category_a']})")
    return 0


def main(argv=None, tmp: str = "/tmp", today: date | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["check", "save"])
    ap.add_argument("ticker")
    args = ap.parse_args(argv)
    fn = check if args.command == "check" else save
    run_date = os.environ.get("RUN_DATE")
    today = today or (date.fromisoformat(run_date) if run_date else date.today())
    return fn(args.ticker.upper(), tmp, today, os.environ["BACKEND_URL"], os.environ["JOB_SECRET"])


if __name__ == "__main__":
    sys.exit(main())

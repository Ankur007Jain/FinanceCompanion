"""
Nightly pipeline — Step 3b: Gemini's independent verdict (Verdict B).
Usage: python3 scripts/nightly_verdict_b.py TICKER
Reads /tmp/summary_{ticker}.json (written by nightly_fetch.py) and writes /tmp/verdict_b_{ticker}.json.
Requires GEMINI_API_KEY in the environment; writes {"verdict": None} if unavailable.
"""
import sys, json, os, re, time
from google import genai
from google.genai import types

ticker = sys.argv[1]
api_key = os.environ.get("GEMINI_API_KEY", "")
if not api_key:
    print(f"[{ticker}] GEMINI_API_KEY not set — skipping Verdict B")
    with open(f"/tmp/verdict_b_{ticker}.json", "w") as f:
        json.dump({"verdict": None}, f)
    raise SystemExit(0)

with open(f"/tmp/summary_{ticker}.json") as f:
    d = json.load(f)

# Past lessons for this ticker (written by nightly_fetch_memory.py) — optional
memory = ""
try:
    with open(f"/tmp/memory_{ticker}.txt") as f:
        memory = f.read().strip()
except FileNotFoundError:
    pass

news_str = "; ".join(d.get("news", [])[:3])
sr_line = ""
if d.get("support_20d"):
    sr_line = f"Support (20d): ${d['support_20d']}  Resistance (20d): ${d.get('resistance_20d', 'N/A')}  Pivot: ${d.get('pivot', 'N/A')}  R1: ${d.get('piv_r1', 'N/A')}  S1: ${d.get('piv_s1', 'N/A')}"
ctx_line = ""
if d.get("sp500_day_chg") is not None:
    ctx_line = f"S&P 500 today: {d['sp500_day_chg']:+.2f}%  Sector ETF ({d.get('sector_etf', 'N/A')}): {d.get('sector_day_chg', 0):+.2f}%  Relative strength vs sector: {d.get('relative_strength_1d', 0):+.2f}%"

# Long-term trend context — a stock badly lagging the market over both 1yr and 5yr is a
# structural-decline signal, not just a dip; Gemini is told to weigh this, not gate on it.
longterm_line = (
    f"1yr return: {d.get('stock_52w_change', 'N/A')}% (S&P {d.get('sp500_52w_change', 'N/A')}%)  "
    f"5yr return: {d.get('stock_5y_change', 'N/A')}% (S&P {d.get('sp500_5y_change', 'N/A')}%) "
    f"— if both badly lag the market, weigh that as a possible structural decline, not just a dip."
)
# Fundamentals — weak/negative values plus high debt and negative FCF mean the business may
# not survive a downturn; weigh this against any "it's cheap" narrative. Null = unknown, not zero.
fundamentals_line = (
    f"P/E: {d.get('pe_trailing') or 'N/A'} (fwd {d.get('pe_forward') or 'N/A'})  "
    f"Rev growth: {d.get('revenue_growth') or 'N/A'}  Earnings growth: {d.get('earnings_growth') or 'N/A'}  "
    f"Profit margin: {d.get('profit_margin') or 'N/A'}  ROE: {d.get('return_on_equity') or 'N/A'}  "
    f"D/E: {d.get('debt_to_equity') or 'N/A'}  FCF: {d.get('free_cashflow') or 'N/A'}  "
    f"Short float: {d.get('short_float_pct') or 'N/A'}  Inst. ownership: {d.get('inst_ownership_pct') or 'N/A'} "
    f"— weigh weak/negative fundamentals against any technical bounce; null means unknown, not zero."
)

memory_block = ""
if memory:
    memory_block = (
        f"\nPast lessons from this ticker's own analysis history — do not repeat these mistakes; "
        f"if you disagree with a lesson, say why in your reasoning:\n{memory}\n"
    )

_chg = d.get('change_pct')
chg_text = f"{_chg:+.2f}% today" if _chg is not None else "day change unavailable"

prompt = f"""You are an independent stock analyst. Analyze {ticker} and return ONLY valid JSON with no markdown fences.
{memory_block}
Data for {ticker}:
Price: ${d.get('price', 0):.2f} ({chg_text})
52-week range: ${d.get('lo52', 0):.2f}-${d.get('hi52', 0):.2f} ({d.get('range_pct', 50):.1f}% of range)
RSI(14): {d.get('rsi', 50):.1f}
MA50: {d.get('ma50') or 'N/A'}  MA200: {d.get('ma200') or 'N/A'}
{sr_line}
{ctx_line}
{longterm_line}
{fundamentals_line}
Analyst consensus: {d.get('analyst', 'HOLD')}  Analyst upside: {d.get('upside_pct') or 'N/A'}%
Recent news: {news_str}
Next earnings: {d.get('earnings_date') or 'Unknown'}

Never invent a number. Every figure in your reasoning/bull_case/bear_case must come from the
data above — if you don't have a figure, say so rather than stating an invented one as fact.

Reply with exactly this JSON object and nothing else:
{{
  "verdict": "BUY or HOLD or SELL or WATCH",
  "reasoning": "5-8 sentence analysis",
  "conviction_score": 0,
  "risk_level": "LOW or MED or HIGH",
  "bull_case": "one sentence",
  "bear_case": "one sentence"
}}"""

# api_version is explicit because the library's default is not ours to rely on: google-genai
# 3.0.0 moved to v1, which rejects thinking_config ("Thinking is not enabled for api version
# v1") and silently took every Gemini verdict to null from 2026-11-06.
client = genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta"))
verdict_b = None

# Primary model first, then (on the last attempt only) the previous model, so a rejected model ID or
# thinking setting can't take every Gemini verdict to null again (cf. the 2026-11-06 outage).
# gemini-3.8-flash per ai.google.dev/gemini-api/docs/models: newest Flash, thinking is always on and its
# lowest documented level is "low" (no "minimal"/off), unlike gemini-2.5-flash's thinking_budget=0.
# Override with GEMINI_MODEL / GEMINI_THINKING_LEVEL without a code change.
PRIMARY_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
PRIMARY_THINKING = types.ThinkingConfig(thinking_level=os.environ.get("GEMINI_THINKING_LEVEL", "low"))
FALLBACK_MODEL = "gemini-2.5-flash"
FALLBACK_THINKING = types.ThinkingConfig(thinking_budget=0)

for attempt in range(3):
    model_name, thinking = (FALLBACK_MODEL, FALLBACK_THINKING) if attempt == 2 else (PRIMARY_MODEL, PRIMARY_THINKING)
    try:
        resp = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                thinking_config=thinking,
                response_mime_type="application/json",  # no code fences or half-formed JSON to retry
            ),
        )
        raw = resp.text.strip()
        raw = re.sub(r"^```json\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        verdict_b = json.loads(raw)
        verdict_b["gemini_model"] = model_name
        usage = getattr(resp, "usage_metadata", None)
        if usage:
            verdict_b["gemini_tokens_input"] = usage.prompt_token_count
            # Thinking is billed as output but isn't in candidates_token_count.
            verdict_b["gemini_tokens_output"] = (usage.candidates_token_count or 0) + (getattr(usage, "thoughts_token_count", 0) or 0)
        print(f"[{ticker}] Verdict B (Gemini {model_name}): {verdict_b.get('verdict')}")
        break
    except Exception as e:
        print(f"[{ticker}] Gemini ({model_name}) attempt {attempt + 1}/3 failed: {e}")
        if attempt < 2:
            time.sleep(30)

if verdict_b is None:
    print(f"[{ticker}] Gemini failed after 3 attempts — verdict_b will be null")
    verdict_b = {"verdict": None}

with open(f"/tmp/verdict_b_{ticker}.json", "w") as f:
    json.dump(verdict_b, f)

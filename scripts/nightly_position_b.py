"""
Nightly pipeline — Gemini's independent position call (second opinion).
Usage: python3 scripts/nightly_position_b.py TICKER
Reads /tmp/position_need_TICKER.json, /tmp/summary_TICKER.json and the research Claude found
(/tmp/position_a_TICKER.json "findings" only — never Claude's category or one-liner), writes
/tmp/position_b_TICKER.json. Writes {"category": null} if Gemini is unavailable.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nightly_position import ANSWER_RULES, CATEGORIES  # noqa: E402

ticker = sys.argv[1].upper()
out_path = f"/tmp/position_b_{ticker}.json"


def write(obj):
    with open(out_path, "w") as f:
        json.dump(obj, f)


try:
    with open(f"/tmp/position_need_{ticker}.json") as f:
        need = json.load(f)
except FileNotFoundError:
    raise SystemExit(0)
if not need.get("ask"):
    raise SystemExit(0)

api_key = os.environ.get("GEMINI_API_KEY", "")
if not api_key:
    print(f"[{ticker}] GEMINI_API_KEY not set — no second opinion")
    write({"category": None})
    raise SystemExit(0)

with open(f"/tmp/summary_{ticker}.json") as f:
    d = json.load(f)
try:
    with open(f"/tmp/position_a_{ticker}.json") as f:
        findings = json.load(f).get("findings") or []
except FileNotFoundError:
    findings = []

try:
    with open(f"/tmp/memory_{ticker}.txt") as f:
        memory = f.read().strip()
except FileNotFoundError:
    memory = ""
memory_block = f"Past lessons from this stock's own history (do not repeat a mistake they warn about):\n{memory}\n" if memory else ""

found = "\n".join(f"- {x.get('text', '')} ({x.get('source', 'no source')})" for x in findings) or "- nothing found"
headlines = "\n".join(f"- {h}" for h in d.get("news", [])[:8]) or "- none"
choices = " or ".join(CATEGORIES[need["situation"]])

prompt = f"""You are an independent stock analyst. Return ONLY a JSON object.

{need['question']}

Facts:
Price ${need['price']} | 1-month change {need['change_21d_pct']}% | 3-month change {need.get('change_63d_pct')}% | {need['off_high_63d_pct']}% from 3-month high
Next earnings: {d.get('earnings_date') or 'Unknown'} | Analyst consensus: {d.get('analyst') or 'N/A'}
Recent headlines:
{headlines}
Research found tonight (web search):
{found}
{memory_block}
{ANSWER_RULES}

Reply with exactly: {{"category": "{choices}", "one_liner": "..."}}"""

from google import genai  # noqa: E402
from google.genai import types  # noqa: E402

# Same model choice as nightly_verdict_b.py (one GEMINI_MODEL setting drives both), v1beta
# because v1 rejects thinking_config, and the previous model on the last attempt only.
client = genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta"))
PRIMARY = (os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
           types.ThinkingConfig(thinking_level=os.environ.get("GEMINI_THINKING_LEVEL", "low")))
FALLBACK = ("gemini-2.5-flash", types.ThinkingConfig(thinking_budget=0))
answer = None
for attempt in range(3):
    model_name, thinking = FALLBACK if attempt == 2 else PRIMARY
    try:
        resp = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(thinking_config=thinking, response_mime_type="application/json"),
        )
        answer = json.loads(resp.text)
        print(f"[{ticker}] Gemini ({model_name}) position call: {answer.get('category')}")
        break
    except Exception as e:
        print(f"[{ticker}] Gemini ({model_name}) attempt {attempt + 1}/3 failed: {e}")
        if attempt < 2:
            time.sleep(30)

write(answer or {"category": None})

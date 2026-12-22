"""
Generate plain-English (simple) versions of the 5 key analysis text fields using Haiku.
Called after each nightly analysis is saved — fire-and-forget.
"""
import os
import logging
import anthropic
from sqlalchemy.orm import Session
from models import StockAnalysis

logger = logging.getLogger(__name__)

_HAIKU = "claude-haiku-5-5"
# Matches services/nightly_runner.py's _PRICING table — per million tokens.
# Haiku 5.5 official rate (platform.claude.com models page, 2026-12-22): $0.10 / $0.50 for prompts <=100K tokens.
_HAIKU_PRICE_IN = 0.10
_HAIKU_PRICE_OUT = 0.50

_SYSTEM = (
    "You rewrite financial analysis text into plain, jargon-free English for a general audience. "
    "Keep the same meaning and numbers. No bullet points — prose only. Same length or shorter."
)

_FIELDS = ["reasoning", "bull_case", "bear_case", "thesis_invalidation", "news_summary"]


async def generate_simple_fields(analysis: StockAnalysis, db: Session) -> None:
    """Rewrite text fields into plain English and save back to the analysis row."""
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        return

    inputs = {f: getattr(analysis, f) for f in _FIELDS if getattr(analysis, f)}
    if not inputs:
        return

    prompt_parts = [f"{k}: {v}" for k, v in inputs.items()]
    prompt = (
        f"Ticker: {analysis.ticker}\n\n"
        "Rewrite each of the following fields in plain English. "
        "Return ONLY a JSON object with the same keys.\n\n"
        + "\n\n".join(prompt_parts)
    )

    try:
        client = anthropic.AsyncAnthropic(api_key=api_key)
        resp = await client.messages.create(
            model=_HAIKU,
            thinking={"type": "disabled"},
            max_tokens=1500,
            system=_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        import json, re
        raw = resp.content[0].text.strip()
        # Strip markdown code fences if present
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        fields = json.loads(raw)

        for f in _FIELDS:
            if f in fields and fields[f]:
                setattr(analysis, f"{f}_simple", fields[f])

        usage = resp.usage
        analysis.simple_fields_tokens_input = usage.input_tokens
        analysis.simple_fields_tokens_output = usage.output_tokens
        analysis.simple_fields_cost_usd = (
            (usage.input_tokens / 1_000_000) * _HAIKU_PRICE_IN
            + (usage.output_tokens / 1_000_000) * _HAIKU_PRICE_OUT
        )

        db.commit()
        logger.info(f"[{analysis.ticker}] Simple fields saved.")
    except Exception as e:
        logger.warning(f"[{analysis.ticker}] Simple fields failed: {e}")

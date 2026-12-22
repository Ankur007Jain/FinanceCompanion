"""
News Agent — fetches headlines from the shared news feed (services/news_feed.py) and
Finnhub, deduplicates, then uses Claude Haiku to produce a concise sentiment summary.
"""
import os
import asyncio
from typing import Optional

import finnhub
import anthropic

from services.news_feed import fetch_headlines

_HAIKU = "claude-haiku-5-5"


def _finnhub_client() -> Optional[finnhub.Client]:
    key = os.getenv("FINNHUB_API_KEY", "")
    return finnhub.Client(api_key=key) if key else None


def _yf_news(ticker: str, yf_data=None) -> list[str]:
    try:
        items = yf_data.news if yf_data is not None else []
        if not items:
            # Cache rows written during a feed outage hold [] — fetch live rather than
            # analysing a brand-new ticker blind.
            info = yf_data.info if yf_data is not None else {}
            items = fetch_headlines(ticker, info.get("longName") or info.get("shortName"), info.get("quoteType"))
        lines = []
        for n in items[:8]:
            # yfinance nests fields under "content" as of ~1.x; fall back to the old flat
            # shape so this keeps working across versions without another silent break.
            content = n.get("content", {}) or {}
            title = content.get("title") or n.get("title", "")
            publisher = (content.get("provider") or {}).get("displayName") or n.get("publisher", "")
            url = (
                (content.get("canonicalUrl") or {}).get("url")
                or (content.get("clickThroughUrl") or {}).get("url")
                or n.get("link") or n.get("url") or ""
            )
            if "news.google.com" in url:
                url = ""  # opaque ~250-char redirect — the summary is user-facing prose
            if url:
                lines.append(f"{title} [{publisher}] — {url}")
            else:
                lines.append(f"{title} [{publisher}]")
        return lines
    except Exception:
        return []


def _finnhub_news(ticker: str) -> list[str]:
    client = _finnhub_client()
    if not client:
        return []
    try:
        from datetime import date, timedelta
        today = date.today().isoformat()
        week_ago = (date.today() - timedelta(days=7)).isoformat()
        items = client.company_news(ticker, _from=week_ago, to=today) or []
        lines = []
        for n in items[:8]:
            headline = n.get("headline", "")
            source = n.get("source", "")
            url = n.get("url") or ""
            if url:
                lines.append(f"{headline} [{source}] — {url}")
            else:
                lines.append(f"{headline} [{source}]")
        return lines
    except Exception:
        return []


def _deduplicate(yf_lines: list[str], fh_lines: list[str]) -> str:
    seen: set[str] = set()
    merged = []
    for line in yf_lines + fh_lines:
        key = line[:60].lower()
        if key not in seen:
            seen.add(key)
            merged.append(line)
    return "\n".join(merged[:12])


_EMPTY_USAGE = {"input_tokens": 0, "output_tokens": 0, "cache_read": 0, "cache_write": 0, "model": "claude-haiku-5-5"}


async def fetch_news(ticker: str, company_name: str = "", yf_data=None) -> tuple[str, dict]:
    loop = asyncio.get_event_loop()
    yf_lines, fh_lines = await asyncio.gather(
        loop.run_in_executor(None, _yf_news, ticker, yf_data),
        loop.run_in_executor(None, _finnhub_news, ticker),
    )
    raw = _deduplicate(yf_lines, fh_lines)
    if not raw.strip():
        return "No recent news found.", _EMPTY_USAGE

    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        return raw, _EMPTY_USAGE

    client = anthropic.AsyncAnthropic(api_key=api_key)
    name = company_name or ticker
    prompt = (
        f"You are analyzing recent news for {name} ({ticker}).\n\n"
        f"Raw headlines (with source URLs where available):\n{raw}\n\n"
        "Write a 3-4 sentence summary for a busy professional who is not a finance expert. "
        "Plain English only — no jargon. "
        "For the single most important story, name the source, and if a URL is listed for it, include that URL in parentheses at the end of that sentence. "
        "Cover: what actually happened, whether it's good or bad for the stock, and any upcoming event to watch."
    )
    resp = await client.messages.create(
        model=_HAIKU, thinking={"type": "disabled"}, max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )
    usage = {
        "input_tokens": resp.usage.input_tokens,
        "output_tokens": resp.usage.output_tokens,
        "cache_read": getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
        "cache_write": getattr(resp.usage, "cache_write_input_tokens", 0) or 0,
        "model": _HAIKU,
    }
    return resp.content[0].text.strip(), usage

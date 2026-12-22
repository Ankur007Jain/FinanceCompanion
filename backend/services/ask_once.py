"""One-shot Ask for the thinkalong podcast app: no user, no saved chat, no memory writes. Reports its own cost."""
import os
from datetime import date

import anthropic
from sqlalchemy.orm import Session

from services.model_router import _SONNET
from services.nightly_runner import _PRICING
from services.prompt_builder import _STATIC_SYSTEM, build_ticker_dossier

NO_USER = "thinkalong-no-user"
WEB_SEARCH_USD = 0.01
MAX_ROUNDS = 4

_WEB_SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
_GET_STOCK_ANALYSIS_TOOL = {
    "name": "get_stock_analysis",
    "description": (
        "Get the full stored analysis for a ticker: verdict, conviction, bull and bear case, news, "
        "ripple effects, memory and recent history. Prefer this to web_search for anything already analysed."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"ticker": {"type": "string", "description": "Ticker symbol, e.g. NVDA"}},
        "required": ["ticker"],
    },
}

_CONTEXT = (
    "This question comes from a podcast researcher, not from a signed-in user. There is no portfolio, "
    "watchlist or chat history: never ask about holdings or refer to 'your' positions. Answer for a general "
    "listener. Always say which numbers come from the app's stored analysis and which from web search, "
    "with dates."
)


def price_usage(usage: dict) -> float:
    p = _PRICING[_SONNET]
    return round(
        usage["input_tokens"] / 1e6 * p["in"]
        + usage["output_tokens"] / 1e6 * p["out"]
        + usage["cache_read_tokens"] / 1e6 * p["cache_read"]
        + usage["cache_write_tokens"] / 1e6 * p["cache_write"]
        + usage["web_searches"] * WEB_SEARCH_USD,
        6,
    )


async def ask_once(db: Session, question: str, ticker: str | None) -> dict:
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not configured")

    system = f"{_STATIC_SYSTEM}\n\nToday is {date.today().isoformat()}.\n{_CONTEXT}"
    if ticker:
        system += f"\n\nFOCUS TICKER: {ticker}\n\n" + build_ticker_dossier(ticker, db, NO_USER)

    client = anthropic.AsyncAnthropic(api_key=api_key)
    messages: list[dict] = [{"role": "user", "content": question}]
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "web_searches": 0}
    answer = ""
    truncated = False

    for _ in range(MAX_ROUNDS):
        resp = await client.messages.create(
            model=_SONNET,
            max_tokens=8192,
            system=system,
            messages=messages,
            tools=[_WEB_SEARCH_TOOL, _GET_STOCK_ANALYSIS_TOOL],
        )
        u = resp.usage
        usage["input_tokens"] += u.input_tokens or 0
        usage["output_tokens"] += u.output_tokens or 0
        usage["cache_read_tokens"] += getattr(u, "cache_read_input_tokens", 0) or 0
        usage["cache_write_tokens"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        server = getattr(u, "server_tool_use", None)
        usage["web_searches"] += (getattr(server, "web_search_requests", 0) or 0) if server else 0

        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        if resp.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": resp.content})
            results = [
                {
                    "type": "tool_result",
                    "tool_use_id": b.id,
                    "content": build_ticker_dossier(str(b.input.get("ticker", "")), db, NO_USER),
                }
                for b in resp.content
                if getattr(b, "type", "") == "tool_use" and b.name == "get_stock_analysis"
            ]
            messages.append({"role": "user", "content": results})
            continue
        if resp.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": resp.content})
            continue
        answer = text
        truncated = resp.stop_reason == "max_tokens"
        break

    return {
        "answer": answer,
        "ticker": ticker,
        "model": _SONNET,
        "usage": usage,
        "cost_usd": price_usage(usage),
        "complete": bool(answer) and not truncated,
    }

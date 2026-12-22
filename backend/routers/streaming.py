"""
Streaming router — SSE chatbot with web search tool.
web_search is Anthropic's native server-side tool (Claude executes the search itself
and the result comes back inline in the same stream) — not a client-side tool we
execute and round-trip ourselves, unlike get_stock_analysis below. Previously used
duckduckgo_search (free, unofficial scraping library); switched off it after real
production chat logs showed repeated "Search is rate-limited" failures serious enough
that users noticed stale/wrong answers (Bitcoin price, exec changes, earnings news).
Tool use loop: stream → detect get_stock_analysis tool_use → execute → continue stream.
"""
import asyncio
import json
import logging
import os
import time
from datetime import datetime

import anthropic
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from database import SessionLocal, get_db
from models import Conversation, Message, ToolCall, User, UserLearning
from routers.auth import get_current_user
from schemas import SendMessageRequest
from services.model_router import _SONNET, _estimate_max_tokens, _should_use_extended_thinking, _THINKING_EFFORT, _THINKING_MIN_MAX_TOKENS
from services.prompt_builder import build_system_prompt, build_ticker_dossier, build_user_learnings_block
from services.stock_memory import append_lesson

router = APIRouter(prefix="/conversations", tags=["streaming"])
logger = logging.getLogger(__name__)

# Only the most recent messages are resent live each turn — a real production
# conversation was found sending the ENTIRE history every turn with no cap: 68x cost
# growth within one conversation (1.8K -> 119K uncached input tokens), and by message
# 57 alone that's 60.8% of Sonnet's 200K context window — a live collision course with
# a hard failure, not just rising cost. get_chat_history is the safety valve for
# whatever this trims off (see below) — verbatim retrieval, not silent data loss.
_MAX_LIVE_HISTORY = 20

# conversation_id -> (token, monotonic start) for the reply currently being generated. A
# second message that arrived mid-generation was answered from history missing the
# still-unsaved first reply — a duplicate, double-billed answer (#164: a phone dropped the
# first stream after 0.6s, the backend kept going and saved it, the app showed a blank
# bubble, and the user's "Continue" got the whole question answered again). Railway runs a
# single uvicorn process, so an in-process map is enough; entries past the cap are ignored
# so a wedged generation can't lock a conversation.
_IN_FLIGHT: dict[str, tuple[object, float]] = {}
_IN_FLIGHT_MAX_AGE_SECONDS = 600

# How often to send a keep-alive SSE event while genuinely waiting on Anthropic mid-turn
# (a long thinking phase, a slow web search) — distinct from having nothing to say.
# Reproduced live: a real thinking phase left a 32.8s gap with only one event (a single
# thinking_start signal at its very start — see the "thinking" branch below) fired the
# whole time, landing ~3s inside ChatClient.tsx's 30s no-event watchdog and killing a
# request that was otherwise about to succeed cleanly. That watchdog resets on ANY SSE
# event type, so a periodic heartbeat with real margin below its 30s threshold is enough
# on its own — no frontend change needed.
_HEARTBEAT_INTERVAL_SECONDS = 8

# Bounded auto-continuation for a genuine mid-prose max_tokens cutoff (Claude was still
# writing the answer, not paused for a tool call). Cost/quality reasoning, written down
# because it's easy to get backwards:
# - Zero added cost for the normal case: this path only ever runs when stop_reason is
#   already "max_tokens" with no tool call pending — every conversation that finishes
#   within budget (the vast majority) never touches this code at all.
# - Not "extra" spend for the case it DOES run: the continuation's output tokens are
#   exactly what the user asked for and would otherwise never arrive — today, without
#   this, the alternative is either total silence (nothing generated) or a reply cut off
#   mid-sentence, and in production this specific failure mode led to the user retrying
#   the same doomed request nine times, which is real spend for zero delivered value.
#   One bounded continuation replacing nine blind retries is a net cost reduction, not
#   an increase.
# - Repeated system-prompt/history tokens on the continuation call are the same content
#   already inside this conversation's 1h prompt-cache window (see the cache_control
#   comments below) — a cache-read re-send, not a fresh full-price one.
# - Bounded at 2 attempts (3 total API calls max for one user turn) specifically so a
#   pathological case that keeps hitting the ceiling can't spiral into unbounded spend;
#   Fix 1 (compact-format threshold) and the raised floor above should make actually
#   reaching this rare to begin with.
# - Only triggers when the cut content's LAST block is plain text (see the isinstance
#   check below) — a truncated tool_use/server_tool_use block is a genuinely harder
#   problem (resuming a half-issued tool call safely) that isn't attempted here; that
#   case still falls through to the honest truncation marker instead.
_MAX_CONTINUATION_ATTEMPTS = 2
_CONTINUATION_PROMPT = (
    "Continue your previous answer from exactly where it left off. Do not repeat "
    "anything you already said and do not add a new greeting or preamble — just "
    "continue the sentence/thought seamlessly, as if uninterrupted."
)

_WEB_SEARCH_TOOL = {
    "type": "web_search_20250305",
    "name": "web_search",
    "max_uses": 5,
}

_GET_STOCK_ANALYSIS_TOOL = {
    "name": "get_stock_analysis",
    "description": (
        "Get the full analysis for a ticker — verdict, conviction, bull/bear case, reasoning, "
        "news, ripple effects, memory of past lessons, and 5-day history. Use this when the user "
        "asks specifically about a ticker other than the one in focus (you only have a compact "
        "numeric summary for those). Works for any ticker, not just ones the user tracks. Prefer "
        "this over web_search for anything we've already analyzed — it's our own vetted data."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "ticker": {"type": "string", "description": "The stock ticker symbol, e.g. NVDA"}
        },
        "required": ["ticker"],
    },
}

_GET_CHAT_HISTORY_TOOL = {
    "name": "get_chat_history",
    "description": (
        "Retrieve real past messages — either from the user's OTHER conversations about a "
        "specific ticker, or older messages from earlier in THIS conversation that are no "
        "longer in the live context (only the most recent ~20 messages are kept live for cost "
        "reasons). Always returns real quoted messages, never a summary. Use this when the user "
        "references something discussed before that you don't see in the current context — "
        "'like we discussed', 'in my SLV chat', or asking about a ticker they've talked about "
        "elsewhere."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "ticker": {
                "type": "string",
                "description": "Ticker to find past conversations about, e.g. SLV. Omit to look further back in this same conversation instead.",
            }
        },
        "required": [],
    },
}

_SAVE_LEARNING_TOOL = {
    "name": "save_learning",
    "description": (
        "Save a durable fact, preference, or instruction about this user that should be "
        "remembered in every future conversation. Two scopes: leave ticker empty for a "
        "GLOBAL fact ('manages 48 stocks', 'keep answers short'); set ticker for a personal "
        "note tied to one stock ('already knows SLV/GLD overlap, don't re-explain it'). This "
        "is always private to this user — for an objective correction about the ticker itself "
        "that should help every user, use flag_stock_correction instead.\n\n"
        "Trigger on explicit language ('remember...', 'from now on...', 'don't forget...') or "
        "a clearly stated lasting preference/fact — call this directly, no need to check first. "
        "If you're INFERRING something might be worth remembering from a pattern in the "
        "conversation rather than the user stating it outright, ask them to confirm before "
        "calling this tool — don't save an inferred guess as if it were a confirmed instruction. "
        "Do NOT use this for one-off statements or anything already visible in their "
        "watchlist/portfolio data."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "learning": {"type": "string", "description": "The fact/preference/instruction, stated concisely in one sentence"},
            "ticker": {"type": "string", "description": "Leave empty for global. Set to a ticker for a personal note tied to that stock only."},
        },
        "required": ["learning"],
    },
}

_DELETE_LEARNING_TOOL = {
    "name": "delete_learning",
    "description": (
        "Remove a previously saved learning — use when the user says something was saved "
        "wrong, no longer applies, or asks you to forget something. Pass the learning's exact "
        "text as it appears in 'THINGS TO REMEMBER ABOUT THIS USER' or 'Things you've told me "
        "about this ticker specifically' in your context — copy it verbatim, don't paraphrase. "
        "If you're not sure which saved learning the user means, ask them to confirm which one "
        "before calling this — deleting the wrong one is worse than asking."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "learning": {"type": "string", "description": "The exact text of the learning to remove, copied verbatim from context"},
        },
        "required": ["learning"],
    },
}

_FLAG_CORRECTION_TOOL = {
    "name": "flag_stock_correction",
    "description": (
        "Flag a factual correction about a TICKER ITSELF — not the user's personal situation — "
        "that should be remembered for every future analysis of that stock and shared with "
        "every user tracking it, e.g. correcting an outdated fact you stated (a former "
        "executive, a stale price, superseded news). This updates the stock's shared memory "
        "that the nightly analysis reads every night. Do NOT use this for the user's personal "
        "preferences — use save_learning for those."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "ticker": {"type": "string"},
            "correction": {"type": "string", "description": "The correction, stated as one specific factual sentence"},
        },
        "required": ["ticker", "correction"],
    },
}


# Below this, a real gap is worth telling the model about — below it, normal
# back-and-forth, no annotation (matches iMessage/Slack showing a date divider only
# when time actually passed, not on every message).
_GAP_THRESHOLD_SECONDS = 3600


def _elapsed_str(prev_dt: datetime, cur_dt: datetime) -> str | None:
    """Human-readable elapsed time between two timestamps, or None if the gap's under
    an hour (not worth mentioning). Real production bug this design avoids: computing
    this relative to "now" instead of two fixed timestamps would make the annotation
    text on an already-cached historical message change every day going forward,
    silently breaking that message's cache match (and everything after it in the
    prefix) forever — see the two call sites below for which case is which."""
    gap = (cur_dt - prev_dt).total_seconds()
    if gap < _GAP_THRESHOLD_SECONDS:
        return None
    if gap < 86400:
        return f"{gap / 3600:.1f} hours later"
    days = round(gap / 86400)
    unit = "day" if days == 1 else "days"
    return f"{days} {unit} later, on {cur_dt.date().isoformat()}"


def _gap_prefix(prev_dt: datetime, cur_dt: datetime) -> str:
    s = _elapsed_str(prev_dt, cur_dt)
    return f"[{s}]\n\n" if s else ""


def _build_live_history(history_rows: list, live_rows: list) -> list[dict]:
    """The messages array for the API call, with elapsed-time markers at real gaps.
    Every message here (before the newest one gets appended by the caller) ends up
    inside the cache_control-covered prefix (see stream_message), so each gap is
    computed from two FIXED, already-recorded timestamps — never "now" — so the
    annotation text is permanently stable once written, satisfying Anthropic's
    exact-prefix-match requirement for a cache hit."""
    offset = len(history_rows) - len(live_rows)
    result = []
    for i, m in enumerate(live_rows):
        prev = live_rows[i - 1] if i > 0 else (history_rows[offset - 1] if offset > 0 else None)
        gap = _gap_prefix(prev.created_at, m.created_at) if prev else ""
        result.append({"role": m.role, "content": gap + m.content})
    return result


def _fetch_chat_history(ticker: str, conversation_id: str, user_email: str, db) -> str:
    """Verbatim retrieval, never summarized — the safety valve for the capped live
    window and the mechanism for cross-conversation memory, same tool either way.
    ticker given -> search the user's OTHER conversations for that ticker. No ticker
    -> pull the trimmed-off older portion of THIS conversation."""
    _RETRIEVE_LIMIT = 15
    if ticker:
        ticker = ticker.upper()
        other_conv = (
            db.query(Conversation)
            .filter(
                Conversation.user_email == user_email,
                Conversation.ticker == ticker,
                Conversation.id != conversation_id,
            )
            .order_by(Conversation.updated_at.desc())
            .first()
        )
        if not other_conv:
            return f"No other conversation found about {ticker}."
        rows = (
            db.query(Message)
            .filter(Message.conversation_id == other_conv.id)
            .order_by(Message.created_at.desc())
            .limit(_RETRIEVE_LIMIT)
            .all()
        )
        rows.reverse()
        if not rows:
            return f"No other conversation found about {ticker}."
        header = f"--- Real messages from your other {ticker} conversation ({other_conv.updated_at.date().isoformat()}) ---"
    else:
        all_rows = (
            db.query(Message)
            .filter(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
            .all()
        )
        older = all_rows[:-_MAX_LIVE_HISTORY] if len(all_rows) > _MAX_LIVE_HISTORY else []
        if not older:
            return "No earlier messages in this conversation beyond what's already in context."
        rows = older[-_RETRIEVE_LIMIT:]
        header = "--- Earlier messages from this conversation, no longer in live context ---"

    # Tool-result content, never part of the cached messages prefix (only the live
    # conversation array in stream_message gets a cache breakpoint) — safe to compute
    # gaps live, relative to right now, no cache-stability constraint applies here.
    lines = [header]
    how_long_ago = _elapsed_str(rows[-1].created_at, datetime.utcnow())
    if how_long_ago:
        lines.append(f"(most recent message here was {how_long_ago.replace(' later', ' ago')})")
    for i, r in enumerate(rows):
        gap = _gap_prefix(rows[i - 1].created_at, r.created_at) if i > 0 else ""
        lines.append(f"{gap}[{r.role}]: {r.content}")
    return "\n\n".join(lines)


def _log_web_searches(final, conversation_id: str, session) -> None:
    """Pairs each server_tool_use(web_search) block with its following
    web_search_tool_result block (Anthropic emits them adjacent, in order) and logs
    one ToolCall row per search — the only way to know actual search frequency and
    failure rate; the SSE events streamed to the client aren't persisted anywhere."""
    pending_query = None
    for block in getattr(final, "content", []) or []:
        btype = getattr(block, "type", "")
        if btype == "server_tool_use" and getattr(block, "name", "") == "web_search":
            pending_query = (getattr(block, "input", {}) or {}).get("query", "")
        elif btype == "web_search_tool_result" and pending_query is not None:
            content = getattr(block, "content", None)
            is_error = isinstance(content, dict) and content.get("type") == "web_search_tool_result_error"
            session.add(ToolCall(
                conversation_id=conversation_id, tool_name="web_search",
                query=pending_query, succeeded=not is_error,
            ))
            pending_query = None
    if pending_query is not None:
        # A server_tool_use with no matching result block shouldn't normally happen,
        # but don't silently drop the log entry if the API ever returns one.
        session.add(ToolCall(conversation_id=conversation_id, tool_name="web_search", query=pending_query, succeeded=False))
    session.commit()


async def _generate_title(content: str) -> str:
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        return content[:40]
    client = anthropic.AsyncAnthropic(api_key=api_key)
    resp = await client.messages.create(
        model="claude-haiku-5-5", thinking={"type": "disabled"}, max_tokens=30,
        messages=[{"role": "user", "content": f"Give a 4-6 word title for this finance question: {content[:200]}"}],
    )
    return resp.content[0].text.strip().strip('"')


@router.post("/{conversation_id}/messages/stream")
async def stream_message(
    conversation_id: str,
    body: SendMessageRequest,
    db: Session = Depends(get_db),
):
    user = get_current_user(body.id_token, db)
    conv = db.get(Conversation, conversation_id)
    if not conv or conv.user_email != user.email:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    running = _IN_FLIGHT.get(conversation_id)
    if running and time.monotonic() - running[1] < _IN_FLIGHT_MAX_AGE_SECONDS:
        raise HTTPException(status_code=409, detail="Still writing the previous answer in this chat — it'll appear in a moment.")

    # Free-tier token cap disabled until there's an admin page to manage tiers/limits —
    # tokens_used is still tracked below for when that lands.

    # Load history — capped to the most recent _MAX_LIVE_HISTORY messages. Anything
    # trimmed off is still fetchable verbatim via the get_chat_history tool, not lost.
    history_rows = db.query(Message).filter(
        Message.conversation_id == conversation_id
    ).order_by(Message.created_at).all()
    is_first = len(history_rows) == 0
    live_rows = history_rows[-_MAX_LIVE_HISTORY:] if len(history_rows) > _MAX_LIVE_HISTORY else history_rows

    history = _build_live_history(history_rows, live_rows)
    if history:
        # Cache breakpoint on the last message that's stable across requests — everything
        # up through here was already sent last turn, so it reads from cache instead of
        # being resent as fresh input tokens every time. The new user message below stays
        # OUTSIDE this block deliberately: it's exactly the part that changes every
        # request, and a breakpoint on a block that changes every call never gets a hit.
        # 1h TTL (was the 5m default): real conversations have gaps well under an hour but
        # often over 5 minutes, so the default was rewriting the whole growing history on
        # most turns instead of reading it — confirmed via cache_write_tokens dwarfing
        # cache_read_tokens on multi-message days in production. A read refreshes the TTL,
        # so an active conversation now stays on one write for its entire lifetime.
        last = history[-1]
        history[-1] = {
            "role": last["role"],
            "content": [{"type": "text", "text": last["content"], "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
        }
    # This message was never going to be part of the cached prefix anyway (it's brand
    # new every request), so unlike every message above, its gap is safe to compute
    # live against right now rather than a fixed timestamp.
    new_gap = _gap_prefix(live_rows[-1].created_at, datetime.utcnow()) if live_rows else ""
    history.append({"role": "user", "content": new_gap + body.content})

    # Save user message
    user_msg = Message(
        conversation_id=conversation_id,
        role="user",
        content=body.content,
    )
    db.add(user_msg)
    db.commit()

    base_prompt, dynamic_context = build_system_prompt(user.email, db, conv.ticker)
    learnings_block = build_user_learnings_block(user.email, db)
    # Merged into base_prompt's block (was its own breakpoint) — Anthropic caps a request
    # at 4 cache breakpoints total, and this slot was needed to cache the messages array
    # itself (see the history breakpoint above), which wasn't being cached at all before.
    # base_prompt is small (~500 tokens) and learnings changes rarely, so a save_learning
    # mid-conversation now busts this whole block instead of just its own — cheap either
    # way at this size, so an acceptable tradeoff for getting message-history caching.
    static_block = base_prompt + (f"\n\n{learnings_block}" if learnings_block else "")
    # ttl:"1h" here too — not because this block is big enough to benefit (it's ~500
    # tokens, under Sonnet 5's 1024-token cache minimum, so it never actually caches
    # either way), but because the API requires TTLs to be non-increasing across the
    # whole request (tools -> system -> messages): a 1h block is not allowed to follow
    # a 5m one. Leaving this on the 5m default while every later block is 1h made
    # every single chat request 400 in production.
    api_system = [{"type": "text", "text": static_block, "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    if dynamic_context:
        # Also cacheable: rebuilt fresh from the DB every call, so this only ever changes
        # when the underlying data actually changes (new nightly run, watchlist edit) — never
        # a staleness risk. Was silently never caching before (cache_read_tokens = 0 on every
        # production message): the static block alone is ~500 tokens, under Anthropic's
        # ~1024-token minimum to cache on Sonnet. This block easily clears it (~28k tokens
        # observed), so a 2nd+ message in the same conversation now hits it at ~10% cost
        # instead of paying full price for identical content again. As of the split below,
        # this block no longer contains the focus ticker's dossier — it's the same content
        # regardless of which ticker is in focus, so it stays cache-shareable across every
        # ticker-scoped conversation this user has, not just repeated turns in one.
        # 1h TTL — this is the largest block (~28k+ tokens observed) and only changes when
        # the underlying data does, so there's no reason to let it cold-write on a 5-minute
        # gap between messages.
        api_system.append({"type": "text", "text": dynamic_context, "cache_control": {"type": "ephemeral", "ttl": "1h"}})

    if conv.ticker:
        # The focus ticker's full dossier — deliberately the LAST block in the array,
        # not folded into dynamic_context above. Anthropic's cache breakpoints match
        # an exact PREFIX up to each cache_control marker, not each block in isolation:
        # if this (which changes every time the user switches which ticker they're
        # viewing) came before the shared block above, it would poison that block's
        # cache match too, even though its own content is otherwise identical across
        # every ticker-scoped conversation. Putting it last means only THIS block
        # needs a fresh write on a switch — confirmed with real data: it was the
        # cause of a 71%-of-block cache miss on every ticker switch before this split.
        focus_dossier = (
            f"📌 ACTIVE CONVERSATION TOPIC: {conv.ticker}. The user is chatting specifically about "
            f"{conv.ticker} right now. When they say \"this stock\", \"this share\", \"it\", or similar, "
            f"they mean {conv.ticker} — not any other ticker listed above. Lead your answer with "
            f"{conv.ticker}; only bring in other tickers if the user explicitly asks about them.\n\n"
        ) + build_ticker_dossier(conv.ticker, db, user.email)
        # 1h TTL — a read refreshes it, so bouncing between a few tickers within the hour
        # keeps hitting each one's own cache entry instead of re-writing on every switch.
        api_system.append({"type": "text", "text": focus_dossier, "cache_control": {"type": "ephemeral", "ttl": "1h"}})

    max_tokens = _estimate_max_tokens(body.content)
    use_thinking = _should_use_extended_thinking(body.content)
    if use_thinking:
        # Adaptive thinking has no manual budget to add on top of — the model decides
        # how much to think — but max_tokens still needs headroom for thinking + the
        # final answer combined, so bump it up rather than eating into the existing
        # tier's output budget for genuinely complex, multi-constraint questions.
        max_tokens = max(max_tokens, _THINKING_MIN_MAX_TOKENS)

    # Always Sonnet — a router that downgraded short messages to Haiku was letting real
    # financial advice ("mrk" -> "MRK: Hold, don't sell today.") through the cheaper model,
    # because it judged model choice from the current message alone with no notion that
    # "no" or "1 more" is a continuation of an active buy/sell decision. Confirmed in
    # production logs before removing it. Quality is non-negotiable; Haiku stays reserved
    # for title generation and the overnight simple-field rewrites, neither of which is
    # advice a user acts on with money.
    model = _SONNET

    title_task = asyncio.create_task(_generate_title(body.content)) if is_first else None

    async def generate():
        session = SessionLocal()
        full_text = ""
        total_in = total_out = total_cr = total_cw = 0
        persisted = False
        reached_end_turn = False
        in_flight_token = object()
        _IN_FLIGHT[conversation_id] = (in_flight_token, time.monotonic())

        def persist():
            # Saves whatever was generated so far. Called both on the happy path and
            # from `finally`, so a client disconnect / dropped connection mid-stream
            # doesn't silently lose an assistant reply that Claude already generated
            # (and that already cost tokens).
            nonlocal persisted
            # total_out > 0 means at least one real API turn happened and cost real
            # tokens — reproduced live (a "hi" deep in a long conversation burning
            # 2048+ tokens on unprompted thinking with zero visible text): full_text
            # can stay empty even though a turn genuinely ran. Previously that meant
            # persist() no-opped entirely — nothing in the DB, nothing in the logs,
            # a real API call with nothing to show for it anywhere. Only a true no-op
            # (nothing ever called, e.g. missing API key before the first request) has
            # both full_text empty AND total_out == 0 — that's the one case worth
            # skipping.
            if persisted or (not full_text and total_out == 0):
                return
            persisted = True
            # reached_end_turn only flips True at the loop's clean break (below) — if
            # persist() fires from the except/finally path before that (an exception
            # mid-turn, or the client disconnecting), full_text may be cut off
            # mid-sentence. Without this, a partial reply was saved and later displayed
            # identically to a complete one, with no indication anything was cut short.
            content = full_text
            if not reached_end_turn:
                content += "\n\n_[Response interrupted before it finished — connection lost or an error occurred.]_"
            try:
                session.add(Message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=content,
                    model_used=model,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    cache_read_tokens=total_cr,
                    cache_write_tokens=total_cw,
                ))
                db_user = session.get(User, user.email)
                if db_user and db_user.tier != "premium" and not db_user.is_admin:
                    db_user.tokens_used = (db_user.tokens_used or 0) + total_in + total_out
                session.commit()
            except Exception:
                logger.exception("persist() failed to save assistant message for conversation %s", conversation_id)
                session.rollback()

        try:
            # Debug visibility into the actual system prompt sent to Claude — restricted
            # to a single account, not a general feature.
            if user.email == "ankur07jain@gmail.com":
                full_system_text = "\n\n".join(block["text"] for block in api_system)
                yield f"data: {json.dumps({'type': 'system_prompt', 'text': full_system_text})}\n\n"

            api_key = os.getenv("ANTHROPIC_API_KEY", "")
            if not api_key:
                yield f"data: {json.dumps({'type': 'error', 'message': 'ANTHROPIC_API_KEY not configured'})}\n\n"
                return

            client = anthropic.AsyncAnthropic(api_key=api_key)
            messages = list(history)
            continuation_attempts = 0

            while True:
                current_tool_id = current_tool_name = current_tool_input = current_tool_type = ""
                tool_uses: list[dict] = []

                stream_kwargs = dict(
                    model=model,
                    max_tokens=max_tokens,
                    system=api_system,
                    messages=messages,
                    tools=[
                        _WEB_SEARCH_TOOL, _GET_STOCK_ANALYSIS_TOOL, _GET_CHAT_HISTORY_TOOL,
                        _SAVE_LEARNING_TOOL, _DELETE_LEARNING_TOOL, _FLAG_CORRECTION_TOOL,
                    ],
                )
                if use_thinking:
                    # Sonnet 5 requires adaptive thinking, not the old enabled+budget_tokens
                    # shape — confirmed via a real 400 from the API and the current API
                    # reference before making this change (see model_router.py comment).
                    stream_kwargs["thinking"] = {"type": "adaptive"}
                    stream_kwargs["output_config"] = {"effort": _THINKING_EFFORT}

                async with client.messages.stream(**stream_kwargs) as stream:
                    # Heartbeats must never cancel the actual network read — reproduced
                    # live and confirmed as a real regression: wrapping
                    # stream_iter.__anext__() directly in asyncio.wait_for() cancels that
                    # coroutine on timeout, and cancelling a live httpx read mid-flight
                    # corrupts the underlying connection. Observed directly: a heartbeat
                    # fired at t=4.7s, and the very next read immediately raised
                    # StopAsyncIteration with stop_reason=None and zero text — the stream
                    # was simply dead, not finished. So instead: a background task drains
                    # the real stream into a queue at its own pace, completely
                    # uninterrupted, and only the (safe, in-memory) queue read is ever
                    # subject to the heartbeat timeout.
                    event_queue: asyncio.Queue = asyncio.Queue()

                    async def _pump():
                        try:
                            async for ev in stream:
                                await event_queue.put(("event", ev))
                        except Exception as pump_exc:
                            await event_queue.put(("error", pump_exc))
                        finally:
                            await event_queue.put(("done", None))

                    pump_task = asyncio.create_task(_pump())
                    try:
                        while True:
                            try:
                                kind, payload = await asyncio.wait_for(event_queue.get(), timeout=_HEARTBEAT_INTERVAL_SECONDS)
                            except asyncio.TimeoutError:
                                # Nothing drained from the real stream in a while — it's
                                # still running in the background (a long thinking phase,
                                # a slow web search), not a dead connection. Reproduced
                                # live: a real thinking phase left a 32.8s silent gap with
                                # only a single thinking_start event fired at its start,
                                # ~3s short of ChatClient.tsx's 30s no-event watchdog —
                                # tripping it on a request that was otherwise about to
                                # succeed cleanly. armWatchdog() resets on ANY event type,
                                # so a heartbeat here is enough on its own — no frontend
                                # change needed.
                                yield f"data: {json.dumps({'type': 'heartbeat'})}\n\n"
                                continue
                            if kind == "done":
                                break
                            if kind == "error":
                                raise payload
                            event = payload

                            etype = getattr(event, "type", "")

                            if etype == "content_block_start":
                                cb = getattr(event, "content_block", None)
                                cb_type = getattr(cb, "type", "") if cb else ""
                                # tool_use = client-side (get_stock_analysis), we execute
                                # and round-trip below. server_tool_use = web_search,
                                # Anthropic already executed it server-side by the time
                                # this stream finishes — nothing for us to run, just
                                # stream the UI event.
                                if cb_type in ("tool_use", "server_tool_use"):
                                    current_tool_id = cb.id
                                    current_tool_name = cb.name
                                    current_tool_input = ""
                                    current_tool_type = cb_type
                                    yield f"data: {json.dumps({'type': 'tool_start', 'tool': current_tool_name})}\n\n"
                                elif cb_type == "thinking":
                                    # Extended thinking adds real latency before the first
                                    # visible text_delta — a silent gap that long
                                    # otherwise reads as a hang. Thinking content itself
                                    # is never streamed as chunks (content_block_delta
                                    # below only forwards text_delta), just this one
                                    # signal that it's in progress.
                                    yield f"data: {json.dumps({'type': 'thinking_start'})}\n\n"

                            elif etype == "content_block_delta":
                                delta = getattr(event, "delta", None)
                                if delta:
                                    dtype = getattr(delta, "type", "")
                                    if dtype == "text_delta":
                                        chunk = delta.text
                                        full_text += chunk
                                        yield f"data: {json.dumps({'type': 'chunk', 'text': chunk})}\n\n"
                                    elif dtype == "input_json_delta":
                                        current_tool_input += getattr(delta, "partial_json", "")

                            elif etype == "content_block_stop":
                                if current_tool_name and current_tool_type == "tool_use":
                                    try:
                                        parsed_input = json.loads(current_tool_input) if current_tool_input else {}
                                    except Exception:
                                        parsed_input = {}
                                    tool_uses.append({
                                        "id": current_tool_id,
                                        "name": current_tool_name,
                                        "input": parsed_input,
                                    })
                                current_tool_name = ""
                                current_tool_type = ""
                    finally:
                        # The pump keeps consuming the real stream even after we stop
                        # reading from the queue (an exception above, or the client
                        # disconnecting) — cancel it so it doesn't keep calling Anthropic
                        # for a response nobody's listening to anymore.
                        pump_task.cancel()
                        try:
                            await pump_task
                        except (asyncio.CancelledError, Exception):
                            pass

                    final = await stream.get_final_message()
                    usage = final.usage
                    total_in += usage.input_tokens
                    total_out += usage.output_tokens
                    total_cr += getattr(usage, "cache_read_input_tokens", 0) or 0
                    total_cw += getattr(usage, "cache_creation_input_tokens", 0) or 0

                _log_web_searches(final, conversation_id, session)

                if final.stop_reason == "end_turn":
                    reached_end_turn = True
                    break

                if not tool_uses:
                    # No client-side tool call to round-trip on this turn. Previously
                    # this branch also caught stop_reason="max_tokens" and treated it as
                    # a clean finish (reached_end_turn=True) just because there was no
                    # tool_use — silently misclassifying an answer that got cut off
                    # mid-sentence as a complete one. A genuine mid-prose cutoff gets one
                    # bounded shot at finishing instead (see _MAX_CONTINUATION_ATTEMPTS'
                    # comment for the cost/quality reasoning); anything else that reaches
                    # here without a tool call falls through to the truncation marker.
                    if (
                        final.stop_reason == "max_tokens"
                        and continuation_attempts < _MAX_CONTINUATION_ATTEMPTS
                        and final.content
                        and getattr(final.content[-1], "type", "") == "text"
                    ):
                        continuation_attempts += 1
                        messages.append({"role": "assistant", "content": final.content})
                        messages.append({"role": "user", "content": _CONTINUATION_PROMPT})
                        continue
                    break  # reached_end_turn stays False — persist() marks this interrupted

                # Execute client-side tool calls. web_search is server-side and already
                # resolved above; its result is already part of `final.content`, which
                # gets appended to `messages` unchanged below.
                tool_results = []
                for tu in tool_uses:
                    name = tu["name"]
                    if name == "get_stock_analysis":
                        pivot_ticker = tu["input"].get("ticker", "")
                        result = build_ticker_dossier(pivot_ticker, session, user.email)
                        session.add(ToolCall(
                            conversation_id=conversation_id, tool_name="get_stock_analysis",
                            query=pivot_ticker, succeeded=True,
                        ))
                        session.commit()
                        yield f"data: {json.dumps({'type': 'tool_result', 'query': pivot_ticker})}\n\n"
                        tool_results.append({"type": "tool_result", "tool_use_id": tu["id"], "content": result})

                    elif name == "get_chat_history":
                        ticker = tu["input"].get("ticker", "")
                        result = _fetch_chat_history(ticker, conversation_id, user.email, session)
                        session.add(ToolCall(
                            conversation_id=conversation_id, tool_name="get_chat_history",
                            query=ticker or "(this conversation, older messages)", succeeded=True,
                        ))
                        session.commit()
                        yield f"data: {json.dumps({'type': 'tool_result', 'query': ticker or 'chat history'})}\n\n"
                        tool_results.append({"type": "tool_result", "tool_use_id": tu["id"], "content": result})

                    elif name == "save_learning":
                        learning = tu["input"].get("learning", "").strip()
                        learn_ticker = (tu["input"].get("ticker") or "").strip().upper() or None
                        if learning:
                            session.add(UserLearning(
                                user_email=user.email, learning=learning, ticker=learn_ticker,
                                source_conversation_id=conversation_id,
                            ))
                        session.add(ToolCall(
                            conversation_id=conversation_id, tool_name="save_learning",
                            query=f"[{learn_ticker or 'global'}] {learning}", succeeded=bool(learning),
                        ))
                        session.commit()
                        yield f"data: {json.dumps({'type': 'tool_result', 'query': learning})}\n\n"
                        tool_results.append({
                            "type": "tool_result", "tool_use_id": tu["id"],
                            "content": "Saved." if learning else "Nothing to save — learning was empty.",
                        })

                    elif name == "delete_learning":
                        target_text = tu["input"].get("learning", "").strip()
                        deleted = 0
                        if target_text:
                            deleted = (
                                session.query(UserLearning)
                                .filter(UserLearning.user_email == user.email, UserLearning.learning == target_text)
                                .delete()
                            )
                        session.add(ToolCall(
                            conversation_id=conversation_id, tool_name="delete_learning",
                            query=target_text, succeeded=bool(deleted),
                        ))
                        session.commit()
                        yield f"data: {json.dumps({'type': 'tool_result', 'query': target_text})}\n\n"
                        tool_results.append({
                            "type": "tool_result", "tool_use_id": tu["id"],
                            "content": "Removed." if deleted else "No exact match found for that text — nothing removed.",
                        })

                    elif name == "flag_stock_correction":
                        ticker = tu["input"].get("ticker", "").strip()
                        correction = tu["input"].get("correction", "").strip()
                        if ticker and correction:
                            append_lesson(ticker, correction, "Chat", session)
                        session.add(ToolCall(
                            conversation_id=conversation_id, tool_name="flag_stock_correction",
                            query=f"{ticker}: {correction}", succeeded=bool(ticker and correction),
                        ))
                        session.commit()
                        yield f"data: {json.dumps({'type': 'tool_result', 'query': ticker})}\n\n"
                        tool_results.append({
                            "type": "tool_result", "tool_use_id": tu["id"],
                            "content": "Saved to shared memory." if (ticker and correction) else "Missing ticker or correction — not saved.",
                        })

                messages.append({"role": "assistant", "content": final.content})
                messages.append({"role": "user", "content": tool_results})

                # The loop is about to start a new turn — Claude's next text_delta chunks
                # otherwise land directly against whatever full_text already ends with
                # (e.g. "...one sec." immediately followed by "Only XLP is..." with zero
                # separator), producing run-on text like "sec.Only". Insert a paragraph
                # break in both what's persisted and what's actively streamed to the
                # client, but only if this turn actually produced visible text.
                if full_text:
                    full_text += "\n\n"
                    yield f"data: {json.dumps({'type': 'chunk', 'text': chr(10) + chr(10)})}\n\n"

            # Title
            nonlocal title_task
            if title_task:
                try:
                    new_title = await title_task
                    conv_db = session.get(Conversation, conversation_id)
                    if conv_db:
                        conv_db.title = new_title
                        conv_db.updated_at = datetime.utcnow()
                        session.commit()
                    yield f"data: {json.dumps({'type': 'title', 'title': new_title})}\n\n"
                except Exception:
                    pass

            persist()
            yield f"data: {json.dumps({'type': 'done', 'input_tokens': total_in, 'output_tokens': total_out})}\n\n"

        except Exception as e:
            # Previously only sent to the client over SSE — an exception here never
            # appeared in server-side logs at all, so a genuine backend failure looked
            # identical to a client that just closed its browser tab. Confirmed live:
            # investigating a real "no response" report required rebuilding the whole
            # request from scratch via direct API calls, with nothing to go on from
            # the logs, because nothing had ever been logged server-side.
            logger.exception("Streaming chat turn failed for conversation %s", conversation_id)
            persist()
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"
        finally:
            persist()
            session.close()
            # Released only after persist(), so a message that was turned away with 409
            # finds the finished reply already in history when it's sent again.
            if _IN_FLIGHT.get(conversation_id, (None, 0))[0] is in_flight_token:
                del _IN_FLIGHT[conversation_id]

    return StreamingResponse(generate(), media_type="text/event-stream")

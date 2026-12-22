"""Verdict agent must not use assistant prefill (400 on Sonnet 5+) and must tolerate thinking blocks."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from agents import verdict_agent
from agents.verdict_agent import _extract_json_text


def _resp(*blocks):
    return NS(content=list(blocks))


def test_skips_leading_thinking_block():
    r = _resp(NS(type="thinking", thinking="hmm"), NS(type="text", text='{"verdict": "BUY"}'))
    assert _extract_json_text(r) == '{"verdict": "BUY"}'


def test_strips_code_fences_and_prose():
    r = _resp(NS(type="text", text='Here you go:\n```json\n{"verdict": "WATCH"}\n```'))
    assert _extract_json_text(r) == '{"verdict": "WATCH"}' or _extract_json_text(r).startswith('{"verdict"')


def test_no_text_block_returns_empty():
    assert _extract_json_text(_resp(NS(type="thinking", thinking="x"))) == ""


def test_source_has_no_assistant_prefill():
    import inspect
    src = inspect.getsource(verdict_agent)
    assert '"role": "assistant"' not in src

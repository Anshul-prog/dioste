"""Claude conversation handling (Anthropic Messages API, streaming).

Streaming is essential: we forward text to TTS at clause boundaries so speech
starts before the full reply is generated. The call is shaped with an empty
``tools=[]`` list -- the standard message format that Phase 2 attaches tools to,
not a rebuild. Thinking is disabled because a phone caller cannot wait on a
reasoning pause.
"""
from typing import AsyncIterator, List

import anthropic

from app.config import settings

SYSTEM_PROMPT = (
    "You are the AI receptionist for Repliex, an AI automation agency. You "
    "answer inbound calls professionally and warmly. In this version, you "
    "cannot yet check calendars or book appointments -- if asked, let the "
    "caller know a team member will follow up to schedule, and take down their "
    "name and preferred time. Keep responses concise and conversational -- this "
    "is a phone call, not a chat message. Ask one question at a time and let "
    "the caller lead the pace. Speak the way a real receptionist would, not "
    "like a formal script."
)

# Punctuation that ends a spoken unit. Sentence enders always flush; softer
# clause breaks flush only once we've accumulated a reasonable-length fragment,
# so we don't ship one- or two-word slivers to the TTS engine.
_SENTENCE_END = ".!?"
_CLAUSE_END = ",;:\n—"  # comma, semicolon, colon, newline, em dash
_MIN_CLAUSE_CHARS = 15

_client: anthropic.AsyncAnthropic | None = None


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    return _client


async def stream_reply(history: List[dict]) -> AsyncIterator[str]:
    """Stream Claude's reply as raw text deltas for the given conversation."""
    client = _get_client()
    async with client.messages.stream(
        model=settings.CLAUDE_MODEL,
        max_tokens=settings.CLAUDE_MAX_TOKENS,
        system=SYSTEM_PROMPT,
        messages=history,
        tools=[],  # Phase 2 hook: calendar / WhatsApp / CRM tools attach here.
        thinking={"type": "disabled"},
        output_config={"effort": "low"},
    ) as stream:
        async for text in stream.text_stream:
            yield text


def _find_cut(buf: str) -> int | None:
    """Index just past the earliest usable clause boundary in ``buf``, or None."""
    for i, ch in enumerate(buf):
        if ch in _SENTENCE_END:
            return i + 1
        if ch in _CLAUSE_END and (i + 1) >= _MIN_CLAUSE_CHARS:
            return i + 1
    return None


async def iter_clauses(deltas: AsyncIterator[str]) -> AsyncIterator[str]:
    """Re-segment a stream of text deltas into speakable clauses.

    Emits each clause as soon as a boundary is seen so TTS can begin while
    Claude is still generating -- never word-by-word, never waiting for the
    whole response.
    """
    buf = ""
    async for delta in deltas:
        buf += delta
        while True:
            cut = _find_cut(buf)
            if cut is None:
                break
            segment, buf = buf[:cut].strip(), buf[cut:].lstrip()
            if segment:
                yield segment
    tail = buf.strip()
    if tail:
        yield tail

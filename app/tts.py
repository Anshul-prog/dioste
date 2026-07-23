"""ElevenLabs text-to-speech: per-turn streaming + pre-warmed greeting cache.

Two paths:
  * ``prewarm_greeting()`` renders the opening line ONCE at app startup and
    stores the raw ulaw_8000 bytes in a module-level cache. On call connect we
    stream those cached bytes straight to the caller -- bypassing the LLM for
    the first line, which is the fix for dead air at call start.
  * ``ElevenLabsStream`` opens a stream-input websocket per bot turn. Clauses
    from the LLM are fed in as they're generated; ulaw_8000 audio comes back
    and is forwarded to Plivo unconverted (telephony-native format).
"""
import asyncio
import base64
import json
import logging
from typing import AsyncIterator

import websockets

from app.config import settings

logger = logging.getLogger("repliex.tts")

_greeting_audio: bytes = b""


def _configured() -> bool:
    return bool(settings.ELEVENLABS_API_KEY and settings.ELEVENLABS_VOICE_ID)


async def _connect(url: str, headers: dict):
    try:
        return await websockets.connect(
            url, additional_headers=headers, max_size=None
        )
    except TypeError:
        return await websockets.connect(url, extra_headers=headers, max_size=None)


# --------------------------------------------------------------------------- #
# Greeting pre-warming (module-level cache, not a per-call render or DB round-trip)
# --------------------------------------------------------------------------- #
async def prewarm_greeting() -> None:
    """Render the greeting once and cache the ulaw_8000 bytes in memory."""
    global _greeting_audio
    if not _configured():
        logger.warning(
            "ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID not set; greeting not "
            "pre-warmed. Set them (run scripts/audition_voices.py to pick a "
            "voice) to remove dead air on connect."
        )
        return

    def _render() -> bytes:
        from elevenlabs.client import ElevenLabs

        client = ElevenLabs(api_key=settings.ELEVENLABS_API_KEY)
        stream = client.text_to_speech.convert(
            voice_id=settings.ELEVENLABS_VOICE_ID,
            model_id=settings.ELEVENLABS_MODEL,
            output_format=settings.ELEVENLABS_OUTPUT_FORMAT,
            text=settings.GREETING_TEXT,
        )
        return b"".join(stream)

    try:
        _greeting_audio = await asyncio.to_thread(_render)
        logger.info("Greeting pre-warmed: %d bytes cached", len(_greeting_audio))
    except Exception as exc:  # noqa: BLE001
        logger.error("Greeting pre-warm failed: %s", exc)


def get_greeting_audio() -> bytes:
    return _greeting_audio


# --------------------------------------------------------------------------- #
# Per-turn streaming synthesis
# --------------------------------------------------------------------------- #
class ElevenLabsStream:
    """A single ElevenLabs stream-input websocket for one bot turn."""

    def __init__(self) -> None:
        self.ws = None

    @property
    def ready(self) -> bool:
        return self.ws is not None

    async def connect(self) -> None:
        if not _configured():
            logger.warning("ElevenLabs not configured; TTS turn will be silent.")
            return
        # auto_mode=true removes the input buffer and generates as text arrives,
        # which is what we want when feeding clause-by-clause from an LLM.
        url = (
            f"wss://api.elevenlabs.io/v1/text-to-speech/"
            f"{settings.ELEVENLABS_VOICE_ID}/stream-input"
            f"?model_id={settings.ELEVENLABS_MODEL}"
            f"&output_format={settings.ELEVENLABS_OUTPUT_FORMAT}"
            f"&auto_mode=true"
        )
        headers = {"xi-api-key": settings.ELEVENLABS_API_KEY}
        self.ws = await _connect(url, headers)
        # Handshake: a single space initializes the connection.
        await self.ws.send(
            json.dumps(
                {
                    "text": " ",
                    "voice_settings": {
                        "stability": 0.5,
                        "similarity_boost": 0.8,
                        "use_speaker_boost": True,
                    },
                }
            )
        )

    async def feed(self, text: str) -> None:
        """Send one clause. ElevenLabs requires a trailing space per chunk."""
        if self.ws is None:
            return
        await self.ws.send(json.dumps({"text": text.strip() + " "}))

    async def end(self) -> None:
        """Signal end-of-input; ElevenLabs flushes remaining audio then closes."""
        if self.ws is None:
            return
        await self.ws.send(json.dumps({"text": ""}))

    async def audio(self) -> AsyncIterator[bytes]:
        """Yield ulaw_8000 audio chunks until the final message."""
        if self.ws is None:
            return
        async for raw in self.ws:
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if data.get("audio"):
                yield base64.b64decode(data["audio"])
            if data.get("isFinal"):
                break

    async def close(self) -> None:
        if self.ws is None:
            return
        try:
            await self.ws.close()
        except Exception:
            pass
        self.ws = None

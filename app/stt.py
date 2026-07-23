"""Deepgram Flux streaming connection wrapper.

Flux is Deepgram's voice-agent model: it combines Nova-3-grade transcription
with native turn detection, so a single connection gives us both the caller's
transcript *and* the turn signals we need for interruption handling -- no
separate VAD / fixed silence timeout.

We use a raw websocket (not the SDK) because Flux is newer than the pinned
deepgram-sdk and the v2 endpoint + Flux params are what we need pinned exactly.

Two normalized signals matter to the pipeline (see telephony.py):
  * a speech-start signal while the bot is talking  -> interruption trigger
  * end-of-turn + final transcript                  -> run the LLM
"""
import json
from typing import AsyncIterator, Optional

import websockets

from app.config import settings

# Flux emits a single "TurnInfo" message whose ``event`` field discriminates
# the phase of the turn. We normalize both the (event-in-TurnInfo) shape and a
# (type == event-name) shape so we're robust to the exact schema variant.
_TURN_EVENTS = {
    "StartOfTurn",
    "Update",
    "EagerEndOfTurn",
    "TurnResumed",
    "EndOfTurn",
}


async def _connect(url: str, headers: dict):
    """websockets renamed extra_headers -> additional_headers in v13. Try both."""
    try:
        return await websockets.connect(
            url, additional_headers=headers, max_size=None
        )
    except TypeError:
        return await websockets.connect(url, extra_headers=headers, max_size=None)


def _normalize(data: dict) -> Optional[dict]:
    """Map a raw Flux message to ``{"event": <phase>, "transcript": <str>}``."""
    msg_type = data.get("type")
    event = None
    if msg_type == "TurnInfo":
        event = data.get("event")
    elif msg_type in _TURN_EVENTS:
        event = msg_type
    if event not in _TURN_EVENTS:
        return None  # Connected / Metadata / other control frames
    return {"event": event, "transcript": (data.get("transcript") or "").strip()}


class FluxSTT:
    """One Deepgram Flux streaming session for one call."""

    def __init__(self) -> None:
        self.ws = None

    async def connect(self) -> None:
        # linear16 @ 8 kHz: Plivo's native telephony rate, decoded from mu-law
        # upstream, so no resampling is introduced anywhere in the path.
        url = (
            f"{settings.DEEPGRAM_URL}"
            f"?model={settings.DEEPGRAM_MODEL}"
            f"&encoding=linear16"
            f"&sample_rate={settings.SAMPLE_RATE}"
            f"&eot_threshold={settings.DEEPGRAM_EOT_THRESHOLD}"
        )
        headers = {"Authorization": f"Token {settings.DEEPGRAM_API_KEY}"}
        self.ws = await _connect(url, headers)

    async def send(self, pcm16: bytes) -> None:
        """Forward one chunk of 16-bit PCM audio to Flux (binary frame)."""
        if self.ws is not None:
            await self.ws.send(pcm16)

    async def events(self) -> AsyncIterator[dict]:
        """Yield normalized turn events until the connection closes."""
        if self.ws is None:
            return
        async for raw in self.ws:
            if isinstance(raw, (bytes, bytearray)):
                continue
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                continue
            event = _normalize(data)
            if event is not None:
                yield event

    async def close(self) -> None:
        if self.ws is None:
            return
        try:
            await self.ws.send(json.dumps({"type": "CloseStream"}))
        except Exception:
            pass
        try:
            await self.ws.close()
        except Exception:
            pass
        self.ws = None

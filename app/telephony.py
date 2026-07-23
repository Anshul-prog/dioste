"""Plivo webhook + bidirectional WebSocket stream handling.

This module wires the whole real-time loop together:

  POST /answer  -> returns PlivoXML that opens a bidirectional mu-law stream to
                   this app's own /stream WebSocket.
  WS   /stream  -> raw audio/x-mulaw @ 8 kHz in both directions.

Per active call we keep an in-memory ``CallSession``. The most important state
is ``bot_speaking`` and ``generation``: the moment Deepgram reports caller speech
while the bot is talking, we (1) stop sending TTS frames, (2) cancel the in-flight
Claude+TTS task, (3) flush Plivo's playout buffer with ``clearAudio``, and (4)
begin the new caller utterance as the next turn. That barge-in path is the point
of Phase 1, so it is built to actually fire on a real interruption.
"""
import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect

from app import db, llm, tts
from app.audio import chunk_bytes, mulaw_to_pcm16
from app.config import settings
from app.stt import FluxSTT

logger = logging.getLogger("repliex.telephony")
router = APIRouter()

# Frame sizes for playback to Plivo. Short buffers keep barge-in snappy and let
# clearAudio flush almost immediately (8 kHz mu-law: 160 bytes = 20 ms).
_GREETING_FRAME = 160  # 20 ms, paced in real time so a barge-in stops it fast
_TTS_FRAME = 320  # 40 ms


def _now() -> datetime:
    return datetime.now(timezone.utc)


@router.api_route("/answer", methods=["GET", "POST"])
async def answer(request: Request) -> Response:
    """Plivo hits this on an inbound call; return XML opening the audio stream."""
    call_uuid = ""
    from_number = ""
    if request.method == "POST":
        form = await request.form()
        call_uuid = form.get("CallUUID", "")
        from_number = form.get("From", "")
    else:
        call_uuid = request.query_params.get("CallUUID", "")
        from_number = request.query_params.get("From", "")

    host = settings.PUBLIC_HOST or request.headers.get("host", "")
    # Pass caller identity to the WS via query string (the /answer webhook and
    # the /stream socket are separate connections).
    stream_url = (
        f"wss://{host}/stream"
        f"?call_uuid={quote(call_uuid)}&from={quote(from_number)}"
    )

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        '<Stream bidirectional="true" keepCallAlive="true" '
        'audioTrack="inbound" contentType="audio/x-mulaw;rate=8000">'
        f"{escape(stream_url)}"
        "</Stream>"
        "</Response>"
    )
    return Response(content=xml, media_type="application/xml")


@router.websocket("/stream")
async def stream(ws: WebSocket) -> None:
    await ws.accept()
    call_uuid = ws.query_params.get("call_uuid", "")
    caller = ws.query_params.get("from", "")
    session = CallSession(ws, call_uuid, caller)
    await session.run()


class CallSession:
    """All live state for one phone call."""

    def __init__(self, ws: WebSocket, call_uuid: str, caller: str) -> None:
        self.ws = ws
        self.call_uuid = call_uuid
        self.caller = caller
        self.stream_id: str = ""

        self.stt = FluxSTT()
        self.history: list[dict] = []
        self.db_call_id: Optional[str] = None

        # Interruption state.
        self.bot_speaking = False
        # ``generation`` increments on every new bot turn and on every barge-in;
        # in-flight forwarders capture the value and stop the moment it changes.
        self.generation = 0
        self.current_task: Optional[asyncio.Task] = None
        self.dg_task: Optional[asyncio.Task] = None
        self.turn_number = 0

        # Multiple coroutines send to the Plivo socket (greeting task, TTS
        # forwarder, clearAudio). Serialize them.
        self._send_lock = asyncio.Lock()
        self._closed = False

        # Distinct media.track values seen from Plivo — logged once each so a
        # live call confirms what Plivo actually sends (should only be "inbound").
        self._tracks_seen: set = set()

    # ----------------------------------------------------------------- run
    async def run(self) -> None:
        # Parallel setup on connect: open Deepgram, confirm greeting cache, and
        # write the initial call record concurrently. Sequential awaits here are
        # exactly what causes multi-second dead air before the first word.
        setup = await asyncio.gather(
            self.stt.connect(),
            db.create_call(self.call_uuid, self.caller),
            return_exceptions=True,
        )
        if isinstance(setup[0], Exception):
            logger.error("Deepgram connect failed: %s", setup[0])
        self.db_call_id = setup[1] if not isinstance(setup[1], Exception) else None

        # Start listening to Deepgram turn events.
        self.dg_task = asyncio.create_task(self._dg_loop())

        # Play the pre-warmed greeting immediately (interruptible like any turn).
        self.generation += 1
        self.current_task = asyncio.create_task(
            self._play_greeting(self.generation)
        )

        # Main loop: read Plivo's frames.
        try:
            async for raw in self.ws.iter_text():
                try:
                    data = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                event = data.get("event")
                if event == "media":
                    await self._on_media(data)
                elif event == "start":
                    self.stream_id = (data.get("start") or {}).get(
                        "streamId", ""
                    ) or data.get("streamId", "")
                    if not self.call_uuid:
                        self.call_uuid = (data.get("start") or {}).get("callId", "")
                elif event == "stop":
                    break
                # dtmf / playedStream / clearedAudio / checkpoint: ignore
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.error("Plivo stream loop error: %s", exc)
        finally:
            await self._cleanup()

    # ------------------------------------------------------------ Plivo in
    async def _on_media(self, data: dict) -> None:
        """Caller audio frame -> decode mu-law -> forward PCM to Deepgram.

        This runs regardless of whether the bot is speaking: we must keep
        listening while talking, or we could never detect a barge-in.

        Defensive filter: only inbound (caller) audio may reach STT, so nothing
        the bot plays back could ever trigger a false barge-in. Per Plivo's
        protocol the server is only ever sent the inbound track anyway, so this
        is belt-and-suspenders — and the one-time log confirms it on a live call.
        """
        media = data.get("media") or {}
        track = media.get("track")
        if track not in self._tracks_seen:
            self._tracks_seen.add(track)
            logger.info("media track observed from Plivo: %r", track)
        if track is not None and track != "inbound":
            return  # never forward non-caller audio to STT
        payload = media.get("payload")
        if not payload:
            return
        try:
            mulaw = base64.b64decode(payload)
        except Exception:
            return
        try:
            await self.stt.send(mulaw_to_pcm16(mulaw))
        except Exception:
            pass

    # -------------------------------------------------------- Deepgram loop
    async def _dg_loop(self) -> None:
        """React to Flux turn signals: barge-in on speech, run LLM on end-of-turn."""
        try:
            async for event in self.stt.events():
                etype = event["event"]
                transcript = event.get("transcript", "")
                logger.info(
                    "deepgram event=%s bot_speaking=%s transcript=%r",
                    etype,
                    self.bot_speaking,
                    transcript,
                )
                if etype in ("StartOfTurn", "Update", "EagerEndOfTurn"):
                    # Caller is producing speech. If the bot is mid-response,
                    # this is a barge-in. interrupt() is idempotent per turn.
                    if self.bot_speaking:
                        await self.interrupt(reason=f"deepgram:{etype}")
                elif etype == "EndOfTurn":
                    await self._handle_user_turn(transcript)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("Deepgram loop error: %s", exc)
        else:
            # The events() generator ended = STT connection closed. Without it,
            # no further turns are detected — the call goes silent (hypothesis 2).
            logger.warning(
                "deepgram event loop ended (STT connection closed) — "
                "no further turn detection; call will be silent"
            )

    # ------------------------------------------------------------ barge-in
    async def interrupt(self, reason: str = "barge-in") -> None:
        """Cut the bot off: stop sending, cancel generation, flush playout."""
        if self.current_task is None or self.current_task.done():
            return
        # This is the single most important event to see in a live-call log:
        # exactly when, and why, the bot's audio was cut.
        logger.info(
            "INTERRUPT fired (%s) turn=%d gen=%d -> cutting bot audio",
            reason,
            self.turn_number,
            self.generation,
        )
        # Bumping the generation invalidates any forwarder still trying to send.
        self.generation += 1
        self.bot_speaking = False
        await self._send_clear_audio()
        self.current_task.cancel()

    async def _handle_user_turn(self, transcript: str) -> None:
        transcript = transcript.strip()
        if not transcript:
            # An end-of-turn with no words (e.g. a noise/echo blip that Deepgram
            # couldn't transcribe) produces no reply — a likely "silence" cause.
            logger.info("end-of-turn with EMPTY transcript — no response generated")
            return
        logger.info("caller turn finalized: %r", transcript)
        # If the bot is still finishing (no explicit barge-in fired), stop it so
        # we never run two responses at once.
        if self.current_task is not None and not self.current_task.done():
            await self.interrupt(reason="new-turn")

        caller_speech_end_at = _now()
        self.history.append({"role": "user", "content": transcript})
        self.generation += 1
        gen = self.generation
        self.current_task = asyncio.create_task(
            self._produce_response(gen, transcript, caller_speech_end_at)
        )

    # ------------------------------------------------------- bot output
    async def _produce_response(
        self, gen: int, transcript: str, caller_speech_end_at: datetime
    ) -> None:
        """Stream Claude -> clauses -> ElevenLabs -> Plivo, cancellable at any point."""
        self.turn_number += 1
        turn_no = self.turn_number
        self.bot_speaking = True
        logger.info("producing response for turn %d (gen=%d)", turn_no, gen)

        el = tts.ElevenLabsStream()
        bot_text_parts: list[str] = []
        first_audio_at: Optional[datetime] = None
        was_interrupted = False
        forward_task: Optional[asyncio.Task] = None

        async def _forward() -> None:
            nonlocal first_audio_at
            async for audio in el.audio():
                if self.generation != gen:
                    break
                if first_audio_at is None:
                    first_audio_at = _now()  # first real audio to the caller
                    logger.info("first bot audio -> caller (turn %d)", turn_no)
                await self._send_audio(gen, audio)

        try:
            await el.connect()
            forward_task = asyncio.create_task(_forward())

            async for clause in llm.iter_clauses(llm.stream_reply(self.history)):
                if self.generation != gen:
                    break
                bot_text_parts.append(clause)
                if el.ready:
                    await el.feed(clause)

            await el.end()
            if forward_task is not None:
                await forward_task

            self.bot_speaking = False
            self.history.append(
                {"role": "assistant", "content": " ".join(bot_text_parts)}
            )
            logger.info(
                "response complete (turn %d): %r", turn_no, " ".join(bot_text_parts)
            )
        except asyncio.CancelledError:
            was_interrupted = True
            logger.info("response INTERRUPTED (turn %d)", turn_no)
            # Keep the partial line in history so the model knows what it said.
            if bot_text_parts:
                self.history.append(
                    {"role": "assistant", "content": " ".join(bot_text_parts)}
                )
            raise
        except Exception as exc:  # noqa: BLE001
            # A provider error (ElevenLabs/Claude) here would otherwise vanish as
            # an unretrieved task exception and present as unexplained silence.
            logger.error(
                "response FAILED (turn %d): %s", turn_no, exc, exc_info=True
            )
        finally:
            self.bot_speaking = False
            if forward_task is not None and not forward_task.done():
                forward_task.cancel()
            asyncio.create_task(el.close())
            # Log decoupled from cancellation so a barge-in never loses the row.
            asyncio.create_task(
                db.log_turn(
                    call_id=self.db_call_id,
                    turn_number=turn_no,
                    caller_speech_end_at=caller_speech_end_at,
                    bot_response_start_at=first_audio_at,
                    transcript_text=transcript,
                    bot_response_text=" ".join(bot_text_parts),
                    was_interrupted=was_interrupted,
                )
            )

    async def _play_greeting(self, gen: int) -> None:
        """Stream the cached greeting to the caller (no LLM, no dead air)."""
        audio = tts.get_greeting_audio()
        if not audio:
            logger.warning("no cached greeting audio — silent connect (dead air)")
            self.bot_speaking = False
            return
        logger.info("greeting playback START (%d bytes, gen=%d)", len(audio), gen)
        self.bot_speaking = True
        cut = False
        try:
            for frame in chunk_bytes(audio, _GREETING_FRAME):
                if self.generation != gen:
                    cut = True  # generation bumped => an interrupt cancelled us
                    break
                await self._send_frame(frame)
                await asyncio.sleep(0.02)  # pace at real time (20 ms/frame)
        except asyncio.CancelledError:
            cut = True
            raise
        finally:
            self.bot_speaking = False
            logger.info(
                "greeting playback %s (gen=%d)",
                "CUT OFF by interrupt" if cut else "completed normally",
                gen,
            )

    # ------------------------------------------------------- Plivo out
    async def _send_audio(self, gen: int, ulaw: bytes) -> None:
        """Re-chunk and send TTS audio, bailing the instant generation changes."""
        for frame in chunk_bytes(ulaw, _TTS_FRAME):
            if self.generation != gen:
                return
            await self._send_frame(frame)

    async def _send_frame(self, ulaw_frame: bytes) -> None:
        if self._closed:
            return
        message = {
            "event": "playAudio",
            "media": {
                "contentType": "audio/x-mulaw",
                "sampleRate": "8000",
                "payload": base64.b64encode(ulaw_frame).decode("ascii"),
            },
        }
        async with self._send_lock:
            try:
                await self.ws.send_text(json.dumps(message))
            except Exception:
                self._closed = True

    async def _send_clear_audio(self) -> None:
        """Tell Plivo to drop everything already buffered for playback."""
        if self._closed:
            return
        async with self._send_lock:
            try:
                await self.ws.send_text(json.dumps({"event": "clearAudio"}))
            except Exception:
                self._closed = True

    # ---------------------------------------------------------- cleanup
    async def _cleanup(self) -> None:
        self._closed = True
        for task in (self.current_task, self.dg_task):
            if task is not None and not task.done():
                task.cancel()
        await self.stt.close()
        await db.end_call(self.db_call_id, status="completed")
        try:
            await self.ws.close()
        except Exception:
            pass

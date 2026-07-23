"""Supabase client + structured latency logging.

supabase-py is synchronous, so every call is pushed to a worker thread with
asyncio.to_thread to avoid blocking the audio event loop. If Supabase isn't
configured the functions degrade to no-ops (latency is still logged locally),
so the pipeline runs end-to-end without a database during local testing.
"""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from app.config import settings

logger = logging.getLogger("repliex.db")

_client = None


def _get_client():
    global _client
    if _client is None and settings.SUPABASE_URL and settings.SUPABASE_SERVICE_KEY:
        from supabase import create_client

        _client = create_client(
            settings.SUPABASE_URL, settings.SUPABASE_SERVICE_KEY
        )
    return _client


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


async def create_call(plivo_call_uuid: str, caller_number: str) -> Optional[str]:
    """Insert the initial call record; return its id (or None if no DB)."""
    client = _get_client()
    if client is None:
        return None

    def _insert():
        res = (
            client.table("calls")
            .insert(
                {
                    "plivo_call_uuid": plivo_call_uuid or None,
                    "caller_number": caller_number or None,
                    "status": "in-progress",
                }
            )
            .execute()
        )
        return res.data[0]["id"] if res.data else None

    try:
        return await asyncio.to_thread(_insert)
    except Exception as exc:  # noqa: BLE001
        logger.error("create_call failed: %s", exc)
        return None


async def end_call(call_id: Optional[str], status: str = "completed") -> None:
    client = _get_client()
    if client is None or not call_id:
        return

    def _update():
        client.table("calls").update(
            {"ended_at": _iso(datetime.now(timezone.utc)), "status": status}
        ).eq("id", call_id).execute()

    try:
        await asyncio.to_thread(_update)
    except Exception as exc:  # noqa: BLE001
        logger.error("end_call failed: %s", exc)


async def log_turn(
    call_id: Optional[str],
    turn_number: int,
    caller_speech_end_at: Optional[datetime],
    bot_response_start_at: Optional[datetime],
    transcript_text: str,
    bot_response_text: str,
    was_interrupted: bool,
) -> None:
    """Persist one conversational turn, including its measured latency."""
    latency_ms: Optional[int] = None
    if caller_speech_end_at and bot_response_start_at:
        latency_ms = int(
            (bot_response_start_at - caller_speech_end_at).total_seconds() * 1000
        )

    # Always surface the number in logs so "is it fast enough" is answerable
    # even before Supabase is wired up.
    logger.info(
        "turn %d | latency_ms=%s | interrupted=%s | caller=%r | bot=%r",
        turn_number,
        latency_ms,
        was_interrupted,
        transcript_text,
        bot_response_text,
    )

    client = _get_client()
    if client is None or not call_id:
        return

    def _insert():
        client.table("call_turns").insert(
            {
                "call_id": call_id,
                "turn_number": turn_number,
                "caller_speech_end_at": _iso(caller_speech_end_at),
                "bot_response_start_at": _iso(bot_response_start_at),
                "latency_ms": latency_ms,
                "transcript_text": transcript_text or None,
                "bot_response_text": bot_response_text or None,
                "was_interrupted": was_interrupted,
            }
        ).execute()

    try:
        await asyncio.to_thread(_insert)
    except Exception as exc:  # noqa: BLE001
        logger.error("log_turn failed: %s", exc)

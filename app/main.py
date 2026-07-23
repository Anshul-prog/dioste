"""FastAPI app + route registration for the Repliex voice receptionist."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import tts
from app.telephony import router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Render the greeting once at startup and cache the bytes in memory, so the
    # very first call plays it with zero generation latency.
    await tts.prewarm_greeting()
    yield


app = FastAPI(title="Repliex AI Voice Receptionist", lifespan=lifespan)
app.include_router(router)


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "greeting_cached": bool(tts.get_greeting_audio()),
        "greeting_bytes": len(tts.get_greeting_audio()),
    }

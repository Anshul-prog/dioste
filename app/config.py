"""Environment variable loading and static configuration for Repliex.

All secrets come from the environment (.env locally, real env vars in
production). Nothing here assumes any project other than Repliex exists.
"""
import os

from dotenv import load_dotenv

load_dotenv()


class Settings:
    # --- Telephony (Plivo) ---
    PLIVO_AUTH_ID: str = os.getenv("PLIVO_AUTH_ID", "")
    PLIVO_AUTH_TOKEN: str = os.getenv("PLIVO_AUTH_TOKEN", "")
    PLIVO_PHONE_NUMBER: str = os.getenv("PLIVO_PHONE_NUMBER", "")

    # --- Speech-to-text (Deepgram Flux) ---
    DEEPGRAM_API_KEY: str = os.getenv("DEEPGRAM_API_KEY", "")

    # --- LLM (Anthropic Claude) ---
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")

    # --- Text-to-speech (ElevenLabs) ---
    ELEVENLABS_API_KEY: str = os.getenv("ELEVENLABS_API_KEY", "")
    ELEVENLABS_VOICE_ID: str = os.getenv("ELEVENLABS_VOICE_ID", "")

    # --- Logging / persistence (Supabase) ---
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "")
    SUPABASE_SERVICE_KEY: str = os.getenv("SUPABASE_SERVICE_KEY", "")

    # --- Optional overrides ---
    # If set, used to build the wss:// Stream URL in the /answer XML instead of
    # deriving it from the inbound request Host header (handy behind proxies).
    PUBLIC_HOST: str = os.getenv("PUBLIC_HOST", "")

    # --- Model / provider constants (verified against live docs 2026-07) ---
    # Deepgram Flux is the voice-agent model: Nova-3-grade transcription with
    # native end-of-turn detection. English model string is "flux-general-en";
    # the v2 streaming endpoint is required (v1 will not serve Flux).
    DEEPGRAM_MODEL: str = "flux-general-en"
    DEEPGRAM_URL: str = "wss://api.deepgram.com/v2/listen"
    # End-of-turn confidence threshold (0.5–0.9, default 0.7).
    DEEPGRAM_EOT_THRESHOLD: float = 0.7

    # ElevenLabs Flash v2.5: ~75 ms model latency, supports ulaw_8000 output —
    # telephony-native, so its audio streams straight back to Plivo unconverted.
    ELEVENLABS_MODEL: str = "eleven_flash_v2_5"
    ELEVENLABS_OUTPUT_FORMAT: str = "ulaw_8000"

    # Current Sonnet generation. Thinking is disabled for latency (a phone call
    # cannot wait on a reasoning pause); tools=[] is the empty Phase-2 hook.
    CLAUDE_MODEL: str = "claude-sonnet-5"
    CLAUDE_MAX_TOKENS: int = 200

    # The single line spoken before the LLM is ever consulted. Pre-rendered at
    # startup and cached in memory (see tts.py) to kill dead air on connect.
    GREETING_TEXT: str = (
        "Thank you for calling Repliex, this is the front desk. "
        "How can I help you today?"
    )

    # Telephony audio is 8 kHz mu-law: 8000 bytes/sec, so 160 bytes = 20 ms.
    SAMPLE_RATE: int = 8000


settings = Settings()

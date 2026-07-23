"""Audition ElevenLabs voices for the Repliex receptionist and pick one by ear.

Choosing a natural Indian-business-receptionist voice is a subjective call, so
this renders the same sample line through several candidate voices and saves an
mp3 per voice for you to listen to. Once you've picked one, put its voice_id in
ELEVENLABS_VOICE_ID (.env) and restart the app.

Usage:
    # audition specific voice ids
    python scripts/audition_voices.py <voice_id> <voice_id> ...

    # or auto-discover: your account's voices + a shared-library "indian" search
    python scripts/audition_voices.py

Requires ELEVENLABS_API_KEY in the environment (or .env).
"""
import os
import sys

from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs

load_dotenv()

SAMPLE_LINE = (
    "Thank you for calling Repliex, this is the front desk. "
    "How can I help you today? I can take down your name and a preferred "
    "time, and a team member will follow up to schedule."
)
OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "voice_samples")
MODEL_ID = "eleven_flash_v2_5"
# Render previews as mp3 so they play anywhere. (The live app uses ulaw_8000.)
PREVIEW_FORMAT = "mp3_44100_128"


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text)[:40]


def _discover(client) -> list[tuple[str, str]]:
    """Return (voice_id, label) candidates: account voices + Indian library."""
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()

    # Voices already in the account.
    try:
        for v in client.voices.get_all().voices:
            if v.voice_id not in seen:
                seen.add(v.voice_id)
                candidates.append((v.voice_id, f"account_{v.name}"))
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] could not list account voices: {exc}")

    # Shared voice library, filtered to an Indian accent where supported.
    for kwargs in ({"search": "indian"}, {"language": "en", "search": "indian"}):
        try:
            shared = client.voices.get_shared(page_size=12, **kwargs)
            for v in getattr(shared, "voices", []):
                vid = getattr(v, "voice_id", None)
                if vid and vid not in seen:
                    seen.add(vid)
                    name = getattr(v, "name", "voice")
                    candidates.append((vid, f"library_{name}"))
            break
        except Exception:
            continue

    return candidates


def main() -> None:
    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        sys.exit("Set ELEVENLABS_API_KEY (in .env or the environment) first.")

    client = ElevenLabs(api_key=api_key)

    ids = sys.argv[1:]
    candidates = [(vid, f"arg_{vid[:8]}") for vid in ids] or _discover(client)
    if not candidates:
        sys.exit(
            "No voices to audition. Pass voice ids as arguments, or browse "
            "https://elevenlabs.io/app/voice-library for Indian-English voices."
        )

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    print(f"Auditioning {len(candidates)} voice(s) -> {os.path.abspath(OUTPUT_DIR)}\n")

    for voice_id, label in candidates:
        try:
            audio = client.text_to_speech.convert(
                voice_id=voice_id,
                model_id=MODEL_ID,
                output_format=PREVIEW_FORMAT,
                text=SAMPLE_LINE,
            )
            path = os.path.join(OUTPUT_DIR, f"{_slug(label)}__{voice_id}.mp3")
            with open(path, "wb") as fh:
                for chunk in audio:
                    fh.write(chunk)
            print(f"  OK  {voice_id}  ({label})  ->  {os.path.basename(path)}")
        except Exception as exc:  # noqa: BLE001
            print(f"  SKIP {voice_id}  ({label}): {exc}")

    print(
        "\nListen to the files above, then set ELEVENLABS_VOICE_ID to the "
        "voice_id you like best."
    )


if __name__ == "__main__":
    main()

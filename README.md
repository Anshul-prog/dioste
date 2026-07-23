# Repliex — AI Voice Receptionist (Phase 1)

Core real-time conversation pipeline for inbound calls to Repliex, an AI
automation agency. Phase 1 is the conversation loop and interruption handling
only — no calendar / WhatsApp / CRM tools yet (the LLM call is already shaped
with an empty `tools=[]` list as the Phase-2 hook).

```
Caller ──PSTN──▶ Plivo ──mu-law 8k WS──▶ /stream ──▶ Deepgram Flux (STT + turn detection)
                                              │
                                              ├─▶ Claude Sonnet 5 (streaming)
                                              │        │ clause-by-clause
                                              └◀── ElevenLabs (ulaw_8000) ◀─┘
   ◀──────────────────── mu-law 8k audio back to the caller ───────────────
```

## Pipeline

| Stage | Provider | Notes |
|---|---|---|
| Telephony | **Plivo** | `/answer` returns PlivoXML opening a **bidirectional** `audio/x-mulaw;rate=8000` stream to `/stream`. Inbound `media`/`start`/`stop`; outbound `playAudio` + `clearAudio` (barge-in). |
| STT | **Deepgram Flux** (`flux-general-en`, `/v2/listen`) | Nova-3-grade transcription with native end-of-turn detection. Fed 16-bit PCM at 8 kHz (mu-law decoded locally — Flux takes `linear16`). |
| LLM | **Claude Sonnet 5** | Streaming Messages API, thinking disabled for latency, `tools=[]` Phase-2 hook. Text is re-segmented into clauses so speech starts before generation finishes. |
| TTS | **ElevenLabs Flash v2.5** | `stream-input` WS, `output_format=ulaw_8000` — telephony-native, streamed straight back to Plivo. Greeting is pre-rendered once at startup and cached in memory. |
| Logging | **Supabase** | `calls` + `call_turns` with per-turn latency and `was_interrupted`. |

## Layout

```
dioste/
  app/
    main.py        FastAPI app, routes, startup greeting pre-warm
    telephony.py   Plivo webhook + WS; CallSession; barge-in orchestration
    stt.py         Deepgram Flux connection wrapper
    llm.py         Claude streaming + clause segmentation
    tts.py         ElevenLabs streaming + greeting cache
    db.py          Supabase client + latency logging
    config.py      env loading + constants
    audio.py       pure-Python G.711 mu-law codec (no audioop dependency)
  scripts/audition_voices.py   render sample lines to pick a voice by ear
  sql/schema.sql               calls + call_turns tables
  render.yaml                  paid always-on Render service
  requirements.txt  .env.example
```

## Local run

```bash
python -m venv .venv && source .venv/bin/activate   # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
cp .env.example .env            # fill in the keys
python scripts/audition_voices.py   # pick a voice -> set ELEVENLABS_VOICE_ID
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

`GET /health` reports whether the greeting is cached. The app runs without any
keys — it just degrades (no STT/LLM/TTS, latency still logged to stdout).

## Wiring the phone

1. Create the Supabase tables: run `sql/schema.sql`.
2. Deploy to Render (`render.yaml`, **standard/paid** plan) or expose local via a
   tunnel. Set all env vars.
3. In the Plivo console, point your number's **Answer URL** at
   `https://<host>/answer` (POST). Plivo opens the stream to `/stream` itself.

## Interruption handling (the core of Phase 1)

Per call we track `bot_speaking` and a `generation` counter. Caller audio is
**always** forwarded to Deepgram, even while the bot talks. When Flux reports
caller speech mid-response:

1. stop sending further TTS frames (forwarders bail when `generation` changes),
2. cancel the in-flight Claude + TTS task,
3. `clearAudio` to flush Plivo's playout buffer (discards not-yet-played audio),
4. set `bot_speaking = False` and process the new utterance as the next turn.

The greeting plays through the same interruptible path, so callers can talk over
it too.

---

## Verification status — what needs YOUR live environment

The build is complete and self-checks pass (see below), but four spec
verification items require real credentials, a deployed public HTTPS endpoint,
and a real phone call. **I did not run these and have not fabricated their
results.** Here is exactly how to run each once your keys are in:

1. **Barge-in fires for real.** Place a test call, talk over the bot
   mid-sentence, then:
   ```sql
   select turn_number, latency_ms, was_interrupted, transcript_text
   from call_turns where call_id = '<id>' order by turn_number;
   ```
   Confirm `was_interrupted = true` for that turn. The bot's audio stops because
   we cancel the TTS task *and* send `clearAudio`.
2. **Latency numbers.** Pull ≥5 real turns and report median / worst-case:
   ```sql
   select
     percentile_cont(0.5) within group (order by latency_ms) as median_ms,
     max(latency_ms) as worst_ms
   from call_turns where call_id = '<id>' and latency_ms is not null;
   ```
   `latency_ms` = time from caller end-of-turn to the first audio frame sent
   back (also printed to stdout on every turn).
3. **No dead air on connect.** The greeting is a cached, pre-rendered clip, so
   the first line should play identically on the very first call. `/health`
   shows `greeting_cached: true`.
4. **Natural back-and-forth.** Have a normal, non-interrupted exchange and
   confirm it flows — barge-in only fires on speech *while the bot is talking*,
   so normal pauses in the caller's speech aren't cut off.

### Self-checks that already pass
Run `python -m app.selftest` (see `app/selftest.py`) — verifies the mu-law
codec round-trips and the clause segmenter splits an LLM-style stream correctly,
with no external services.

## Notes on choices verified against live docs (2026-07)
- Plivo bidirectional Stream XML + `clearAudio`/`checkpoint` control events.
- Deepgram **Flux** requires `/v2/listen` and `encoding=linear16` (hence the
  local mu-law → PCM decode; 8 kHz means no resampling).
- ElevenLabs `stream-input` WS supports `ulaw_8000`, so TTS returns telephony
  audio directly — no conversion on the way back to Plivo.
- Claude model string `claude-sonnet-5`, thinking disabled, `tools=[]`.

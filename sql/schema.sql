-- Repliex voice receptionist — Supabase schema (Phase 1).
-- Run this in the Supabase SQL editor (or psql) once per project.

CREATE TABLE calls (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  plivo_call_uuid text,
  caller_number text,
  started_at timestamptz DEFAULT now(),
  ended_at timestamptz,
  status text
);

CREATE TABLE call_turns (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  call_id uuid REFERENCES calls(id),
  turn_number int,
  caller_speech_end_at timestamptz,
  bot_response_start_at timestamptz,
  latency_ms int,
  transcript_text text,
  bot_response_text text,
  was_interrupted boolean DEFAULT false
);

-- Helpful for pulling a single call's turns in order during verification.
CREATE INDEX call_turns_call_id_turn_idx ON call_turns (call_id, turn_number);

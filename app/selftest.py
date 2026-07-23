"""Offline self-checks: no external services, no API keys.

Verifies the two pure pieces of logic that must be correct for the real-time
path to work at all — the G.711 mu-law codec and the LLM clause segmenter.

    python -m app.selftest
"""
import asyncio

from app.audio import mulaw_to_pcm16, pcm16_to_mulaw
from app.llm import iter_clauses


def test_mulaw_codec() -> None:
    # decode expands 1 byte -> 2 bytes (int16 LE)
    assert len(mulaw_to_pcm16(bytes(range(256)))) == 512

    # Both mu-law zero codes decode to linear 0.
    assert mulaw_to_pcm16(bytes([0x7F])) == mulaw_to_pcm16(bytes([0xFF]))
    assert int.from_bytes(mulaw_to_pcm16(bytes([0xFF])), "little", signed=True) == 0

    # encode(decode(u)) == u for every code except negative-zero (0x7F), the
    # standard G.711 dual-zero anomaly — proves the two functions are exact
    # mutual inverses.
    for u in range(256):
        if u == 0x7F:
            continue
        assert pcm16_to_mulaw(mulaw_to_pcm16(bytes([u]))) == bytes([u]), u
    print("mu-law codec: OK")


async def _collect(text_chunks) -> list[str]:
    async def _gen():
        for c in text_chunks:
            yield c

    return [clause async for clause in iter_clauses(_gen())]


def test_clause_segmentation() -> None:
    text = "Hi there! I can help with that. What is your name?"
    # Stream it one character at a time, the hardest case for the segmenter.
    clauses = asyncio.run(_collect(list(text)))
    assert clauses == [
        "Hi there!",
        "I can help with that.",
        "What is your name?",
    ], clauses

    # A trailing fragment with no terminal punctuation must still be flushed
    # (an early comma below the min-clause length is not a break point).
    tail = asyncio.run(_collect(["Sure", ", one moment", " please"]))
    assert "".join(tail).replace(" ", "") == "Sure,onemomentplease", tail
    assert tail[-1].endswith("please"), tail
    print("clause segmentation: OK")


def main() -> None:
    test_mulaw_codec()
    test_clause_segmentation()
    print("\nAll self-checks passed.")


if __name__ == "__main__":
    main()

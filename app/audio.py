"""G.711 mu-law codec and small audio helpers.

Implemented in pure Python on purpose: the stdlib ``audioop`` module was
removed in Python 3.13, and the spec's requirements.txt is a fixed list. This
keeps the dependency surface exactly as specified while working on every
Python version.

Pipeline usage:
  * Plivo sends 8 kHz mu-law -> we decode to 16-bit linear PCM for Deepgram Flux
    (Flux takes ``encoding=linear16``; at 8 kHz no resampling is needed).
  * ElevenLabs returns ``ulaw_8000`` directly, so no encode step is on the hot
    path -- ``pcm16_to_mulaw`` is provided for completeness / tooling only.
"""
import struct
from typing import Iterator

_BIAS = 0x84
_CLIP = 32635


def _ulaw_to_linear(u_val: int) -> int:
    """Expand one mu-law byte to a signed 16-bit PCM sample (Sun G.711)."""
    u_val = ~u_val & 0xFF
    t = ((u_val & 0x0F) << 3) + _BIAS
    t <<= (u_val & 0x70) >> 4
    return (_BIAS - t) if (u_val & 0x80) else (t - _BIAS)


# Precompute the 256 -> little-endian int16 byte pairs once.
_DECODE_TABLE = [struct.pack("<h", _ulaw_to_linear(i)) for i in range(256)]

# Sun exponent lookup for the encoder (indexed by (sample >> 7) & 0xFF).
_EXP_LUT = (
    [0, 0, 1, 1, 2, 2, 2, 2]
    + [3] * 8
    + [4] * 16
    + [5] * 32
    + [6] * 64
    + [7] * 128
)


def mulaw_to_pcm16(data: bytes) -> bytes:
    """Decode 8 kHz mu-law bytes to 16-bit little-endian PCM."""
    return b"".join(_DECODE_TABLE[b] for b in data)


def _linear_to_ulaw(sample: int) -> int:
    """Compress one signed 16-bit PCM sample to a mu-law byte (Sun G.711)."""
    sign = 0x00
    if sample < 0:
        sample = -sample
        sign = 0x80
    if sample > _CLIP:
        sample = _CLIP
    sample += _BIAS
    exponent = _EXP_LUT[(sample >> 7) & 0xFF]
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def pcm16_to_mulaw(data: bytes) -> bytes:
    """Encode 16-bit little-endian PCM to 8 kHz mu-law. Not on the hot path."""
    out = bytearray(len(data) // 2)
    for i, (sample,) in enumerate(struct.iter_unpack("<h", data)):
        out[i] = _linear_to_ulaw(sample)
    return bytes(out)


def chunk_bytes(data: bytes, size: int) -> Iterator[bytes]:
    """Yield ``data`` in fixed-size frames (last frame may be shorter)."""
    for i in range(0, len(data), size):
        yield data[i : i + size]

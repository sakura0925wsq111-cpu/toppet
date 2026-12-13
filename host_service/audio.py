"""Audio framing helpers for the TopPet host protocol."""

from __future__ import annotations



DEFAULT_SAMPLE_RATE = 16_000
DEFAULT_CHANNELS = 1
DEFAULT_BITS_PER_SAMPLE = 16


class AudioPayloadError(ValueError):
    """Raised when an ESP32 audio payload is not supported."""


def validate_audio_parameters(
    sample_rate: int,
    channels: int,
    bits_per_sample: int,
) -> None:
    if sample_rate != DEFAULT_SAMPLE_RATE:
        raise AudioPayloadError("only 16000 Hz audio is supported")
    if channels != DEFAULT_CHANNELS:
        raise AudioPayloadError("only mono audio is supported")
    if bits_per_sample != DEFAULT_BITS_PER_SAMPLE:
        raise AudioPayloadError("only 16-bit audio is supported")

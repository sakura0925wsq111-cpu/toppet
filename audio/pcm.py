"""PCM frames and continuous conversion for the device audio stream."""

import audioop
from dataclasses import dataclass


@dataclass(frozen=True)
class AudioChunk:
    pcm: bytes
    sample_rate: int
    channels: int
    bits_per_sample: int
    sequence: int
    is_final: bool = False


class IncrementalPCMResampler:
    """Stateful PCM converter; chunk boundaries never reset the rate phase."""

    def __init__(
        self,
        source_rate: int,
        *,
        source_channels: int = 1,
        bits_per_sample: int = 16,
        target_rate: int = 16_000,
    ) -> None:
        if source_rate <= 0 or target_rate <= 0:
            raise ValueError("sample rates must be positive")
        if source_channels not in (1, 2):
            raise ValueError("only mono or stereo PCM is supported")
        if bits_per_sample != 16:
            raise ValueError("only signed 16-bit PCM is supported")
        self.source_rate = source_rate
        self.source_channels = source_channels
        self.target_rate = target_rate
        self._width = bits_per_sample // 8
        self._frame_bytes = self._width * source_channels
        self._state = None
        self._remainder = b""

    def feed(self, data: bytes, *, final: bool = False) -> bytes:
        combined = self._remainder + data
        complete = len(combined) - (len(combined) % self._frame_bytes)
        frames = combined[:complete]
        self._remainder = combined[complete:]
        if final and self._remainder:
            raise RuntimeError("stream ended on a partial PCM frame")
        if not frames:
            return b""
        if self.source_channels == 2:
            frames = audioop.tomono(frames, self._width, 0.5, 0.5)
        if self.source_rate == self.target_rate:
            return frames
        converted, self._state = audioop.ratecv(
            frames,
            self._width,
            1,
            self.source_rate,
            self.target_rate,
            self._state,
        )
        return converted

"""Small protocols over existing ASR/TTS engines, independent of the UI."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator, Protocol
import threading


class CandidateUnavailable(RuntimeError):
    """A missing local resource; not a successful benchmark."""


@dataclass(frozen=True)
class CandidateInfo:
    id: str
    task: str
    implementation: str
    parameters: dict = field(default_factory=dict)
    model_version: str = "unreported"
    reference_fingerprint: str | None = None
    identity_attested_by_service: bool = False


class PCMChunk(Protocol):
    pcm: bytes
    sample_rate: int
    channels: int
    bits_per_sample: int
    sequence: int
    is_final: bool


class TTSCandidate(Protocol):
    info: CandidateInfo

    def check(self) -> dict: ...
    def prepare(self) -> None: ...
    def synthesize_stream(self, text: str, cancel_event: threading.Event) -> Iterator[PCMChunk]: ...


class ASRCandidate(Protocol):
    info: CandidateInfo

    def check(self) -> dict: ...
    def prepare(self) -> None: ...
    def transcribe_pcm(self, pcm: bytes, sample_rate: int = 16000) -> str: ...


@dataclass(frozen=True)
class ContractPCM:
    """Test double with the same fields as audio.tts.voxcpm_engine.AudioChunk."""
    pcm: bytes
    sample_rate: int = 16000
    channels: int = 1
    bits_per_sample: int = 16
    sequence: int = 0
    is_final: bool = False

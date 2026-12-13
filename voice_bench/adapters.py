"""Existing local engines remain the baseline. No purchases or service startup."""
from __future__ import annotations

import math
import re
import struct
from pathlib import Path
from urllib.parse import urlsplit

from .contracts import CandidateInfo, CandidateUnavailable, ContractPCM


class ContractTTS:
    info = CandidateInfo("contract-tts", "tts", "scripted tone; not a speech model")
    def check(self):
        return {"ready": True, "evidence": "contract_only"}
    def prepare(self):
        pass
    def synthesize_stream(self, text, cancel_event):
        for sequence in range(8):
            if cancel_event.is_set():
                return
            pcm = b"".join(struct.pack("<h", int(3000 * math.sin(2 * math.pi * 220 * (sequence * 320 + i) / 16000))) for i in range(320))
            yield ContractPCM(pcm, sequence=sequence, is_final=sequence == 7)


class ContractASR:
    info = CandidateInfo("contract-asr", "asr", "scripted transcript; not a recognizer")
    def check(self):
        return {"ready": True, "evidence": "contract_only"}
    def prepare(self):
        pass
    def transcribe_pcm(self, pcm, sample_rate=16000):
        return "合成测试"


class VoxCPMBaseline:
    def __init__(self, *, steps=3, prefix=2, api_url="http://127.0.0.1:9890",
                 model_version="unreported", reference_fingerprint=None):
        parsed = urlsplit(api_url)
        if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("VoxCPM benchmark uses an existing loopback HTTP service only")
        self.url = api_url.rstrip("/")
        self.steps, self.prefix = steps, prefix
        ident = "voxcpm2-baseline" if steps == 3 else "voxcpm2-steps4"
        self.info = CandidateInfo(ident, "tts", "audio.tts.voxcpm_engine.VoxCPMTTSEngine",
                                  {"steps": steps, "prefix": prefix, "adaptive": False,
                                   "output": "16000/mono/s16le", "transport": "existing_loopback_service"},
                                  model_version, reference_fingerprint)
        self.engine = None

    def check(self):
        import requests
        try:
            response = requests.get(self.url + "/health", timeout=(1, 2))
            if response.status_code != 200 or response.json().get("status") != "ready":
                return {"ready": False, "reason": "voxcpm_service_not_ready"}
            return {"ready": True, "identity_attested": False,
                    "reason": "service_has_no_model_or_reference_fingerprint_attestation"}
        except (requests.RequestException, ValueError):
            return {"ready": False, "reason": "voxcpm_service_unavailable"}

    def prepare(self):
        from audio.tts.voxcpm_engine import VoxCPMTTSEngine
        self.engine = VoxCPMTTSEngine(api_url=self.url, inference_steps=self.steps,
                                      adaptive_steps=(self.steps,), timeout=30)

    def synthesize_stream(self, text, cancel_event):
        if self.engine is None:
            raise CandidateUnavailable("candidate_not_prepared")
        yield from self.engine.synthesize_stream(text, cancel_event=cancel_event,
                                                  streaming_prefix_len=self.prefix)


def cached_whisper_path(root: Path, model: str) -> Path | None:
    cache = root / "assets/whisper_models" / f"models--Systran--faster-whisper-{model}"
    main = cache / "refs/main"
    if main.is_file():
        revision = main.read_text(encoding="utf-8").strip()
        paths = [cache / "snapshots" / revision] if re.fullmatch(r"[0-9a-f]{40}", revision) else []
    else:
        paths = list((cache / "snapshots").glob("*"))
    complete = [p for p in paths if all((p / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json"))]
    return complete[0] if len(complete) == 1 else None


class WhisperBaseline:
    def __init__(self, root: Path, model="base"):
        self.path = cached_whisper_path(root, model)
        self.info = CandidateInfo(f"faster-whisper-{model}-cpu", "asr",
                                  "audio.asr.whisper_asr.FasterWhisperEngine",
                                  {"device": "cpu", "compute_type": "int8", "beam": 1,
                                   "language": "zh", "vad": False, "downloads": False},
                                  self.path.name if self.path else "cache_missing")
        self.engine = None

    def check(self):
        return {"ready": self.path is not None,
                "reason": "cached_model_present" if self.path else "local_whisper_cache_missing_or_ambiguous"}

    def prepare(self):
        if self.path is None:
            raise CandidateUnavailable("local_whisper_cache_required")
        from audio.asr.whisper_asr import FasterWhisperEngine
        # Pass an existing directory, never a model nickname that could download.
        self.engine = FasterWhisperEngine(model_size=str(self.path), device="cpu", compute_type="int8")
        self.engine.preload()

    def transcribe_pcm(self, pcm, sample_rate=16000):
        if self.engine is None:
            raise CandidateUnavailable("candidate_not_prepared")
        return self.engine.transcribe_pcm(pcm, sample_rate)


def candidates_for(mode, task, root, *, names=None, api_url="http://127.0.0.1:9890",
                   model_version="unreported", reference_fingerprint=None):
    registry = {"contract-tts": lambda: ContractTTS(), "contract-asr": lambda: ContractASR()}
    if mode == "live":
        registry = {"voxcpm2-baseline": lambda: VoxCPMBaseline(api_url=api_url, model_version=model_version, reference_fingerprint=reference_fingerprint),
                    "voxcpm2-steps4": lambda: VoxCPMBaseline(steps=4, api_url=api_url, model_version=model_version, reference_fingerprint=reference_fingerprint),
                    "faster-whisper-base-cpu": lambda: WhisperBaseline(root),
                    "faster-whisper-small-cpu": lambda: WhisperBaseline(root, "small")}
    defaults = ["contract-tts", "contract-asr"] if mode == "contract" else ["voxcpm2-baseline", "faster-whisper-base-cpu"]
    chosen = []
    for name in names or defaults:
        if name not in registry:
            raise ValueError(f"candidate is not registered for {mode}: {name}")
        candidate = registry[name]()
        if task == "both" or candidate.info.task == task:
            chosen.append(candidate)
    if not chosen:
        raise ValueError("no candidates match the selected task")
    return chosen

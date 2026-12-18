"""Route a physical microphone turn to the bound QQ Bridge session."""
from __future__ import annotations

import asyncio
import json
import os
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from contextlib import asynccontextmanager

import httpx
import numpy as np

from audio.asr.isolated_whisper import IsolatedWhisperEngine
from audio.tts.qwen_engine import QwenTTSEngine, resolve_tts_config
from systems.character_manager import CharacterManager
from common.audio_capture import save_pcm, save_metadata
from .audio import validate_audio_parameters
from .latency import LatencyTracker


@dataclass(frozen=True)
class PipelineResult:
    session_id: str
    device_id: str
    character_id: str
    transcript: str
    emotion: str
    reply: str
    audio: bytes
    audio_format: str


class PipelineCancelled(RuntimeError):
    """Raised when a host request is cancelled before completion."""


class BridgePipeline:
    chat_backend = "qq-bridge"

    def __init__(self, asr_engine, tts_engine, channel_config, *, character_id="personal", character_manager=None,
                 client_factory=None):
        self.asr_engine = asr_engine
        self.tts_engine = tts_engine
        self.character_id = character_id
        self.latency = LatencyTracker()
        self._lock = asyncio.Lock()
        self._active_cancellations: dict[str, threading.Event] = {}
        self._cancellation_lock = threading.Lock()
        self.character_manager = character_manager or CharacterManager()
        self.channel_config = channel_config
        self._ready_inputs = set()
        self.client_factory = client_factory
        self._gateway = None

    @classmethod
    def from_bridge_config(cls, config_path=None, *, character_id="personal", asr_model="small",
                           asr_device="auto", asr_compute_type="int8"):
        path = Path(config_path or os.getenv("TOPPET_BRIDGE_CONFIG", r"D:\dafeiyu\qq-bridge\hardware.channel.local.json"))
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        if not config.get("enabled") or not str(config.get("userQQ", "")).isdigit():
            raise ValueError("qq-bridge hardware channel is not enabled or bound")
        manager = CharacterManager()
        voice = resolve_tts_config(manager.get_profile(character_id), voice_name=config.get("qwenVoice"))
        if voice.get("engine") != "qwen":
            raise ValueError("hardware channel requires the configured Qwen voice")
        tts = QwenTTSEngine(api_url=voice.get("api_url", "http://127.0.0.1:9891"),
                            voice_id=voice.get("voice", "qwen-user-20261028"),
                            runtime=voice.get("qwen_runtime", "fast"),
                            delivery_mode="buffered",
                            timeout=float(voice.get("timeout_seconds", 180)))
        cuda_library_dir = None
        if os.name == "nt" and asr_device == "auto" and voice.get("qwen_runtime") == "fast":
            runtime_root = Path(voice.get("runtime_root", r"D:\Qwen3TTS"))
            cuda_library_dir = runtime_root / ".venv-fast" / "Lib" / "site-packages" / "torch" / "lib"
        asr = IsolatedWhisperEngine(model_size=asr_model, device=asr_device, compute_type=asr_compute_type,
                                    cuda_library_dir=cuda_library_dir)
        return cls(asr, tts, config, character_id=character_id, character_manager=manager)

    @property
    def asr_name(self) -> str:
        return self.asr_engine.engine_name

    @property
    def tts_name(self) -> str:
        return self.tts_engine.engine_name

    def preload(self) -> None:
        preload = getattr(self.asr_engine, "preload", None)
        if callable(preload):
            preload()

    def session_cancel_event(self, session_id: str) -> threading.Event:
        with self._cancellation_lock:
            event = self._active_cancellations.get(session_id)
            if event is None:
                event = threading.Event()
                self._active_cancellations[session_id] = event
        return event

    def cancel_session(self, session_id: str) -> bool:
        with self._cancellation_lock:
            event = self._active_cancellations.get(session_id)
        if event is None:
            return False
        event.set()
        return True

    def _unregister_session(
        self, session_id: str, cancel_event: threading.Event | None = None
    ) -> None:
        with self._cancellation_lock:
            current = self._active_cancellations.get(session_id)
            if cancel_event is None or current is cancel_event:
                self._active_cancellations.pop(session_id, None)

    @staticmethod
    def _check_cancel(cancel_event: threading.Event) -> None:
        if cancel_event.is_set():
            raise PipelineCancelled("session cancelled")

    def input_ready(self, session_id):
        return session_id in self._ready_inputs and not self.session_cancel_event(session_id).is_set()

    def _client(self):
        port = int(self.channel_config["port"])
        if not 1 <= port <= 65535:
            raise ValueError("invalid local qq-bridge port")
        factory = self.client_factory or httpx.AsyncClient
        return factory(base_url=f"http://127.0.0.1:{port}", timeout=6.0, trust_env=False)

    @asynccontextmanager
    async def gateway_connection(self):
        """Keep one HTTP pool per host lifespan, including across button presses."""
        async with self._client() as client:
            self._gateway = client
            try:
                yield
            finally:
                self._gateway = None

    @asynccontextmanager
    async def _turn_client(self):
        if self._gateway is not None:
            yield self._gateway
        else:
            # Standalone callers have no server lifespan to close their client.
            async with self._client() as client:
                yield client

    def _gateway_headers(self):
        token = Path(self.channel_config["gatewayTokenFile"]).read_text(encoding="utf-8").strip()
        return {"authorization": "Bearer " + token}

    async def process_streamed_audio(self, pcm, *, session_id, device_id, sample_rate=16000,
                                     channels=1, bits_per_sample=16, emit=None):
        validate_audio_parameters(sample_rate, channels, bits_per_sample)
        if device_id != self.channel_config["deviceId"]:
            raise ValueError("device is not bound to this qq-bridge user")
        if not pcm or len(pcm) % 2:
            raise ValueError("invalid or empty PCM")
        cancelled = self.session_cancel_event(session_id)
        submitted = False
        complete = False
        request = {"device_id": device_id, "session_id": session_id}
        try:
            async with self._lock:
                self._check_cancel(cancelled)
                samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32)
                logging.getLogger('toppet.bridge_input').info(
                    'input_pcm session=%s duration_ms=%d rms=%.1f peak=%.0f', session_id,
                    len(pcm) * 1000 // 32000, float(np.sqrt(np.mean(samples * samples))),
                    float(np.max(np.abs(samples))))
                await asyncio.to_thread(save_pcm, "microphone", session_id, pcm,
                                        sample_rate=sample_rate, device_id=device_id,
                                        asr=self.asr_name)
                self.latency.record("asr_started", session_id=session_id, device_id=device_id)
                transcript = (await asyncio.to_thread(self.asr_engine.transcribe_pcm, pcm, sample_rate)).strip()
                await asyncio.to_thread(save_metadata, "microphone", session_id,
                                        transcript=transcript)
                self._check_cancel(cancelled)
                if not transcript:
                    raise ValueError("没有听清语音")
                self.latency.record("asr_final", session_id=session_id, device_id=device_id)
                dispatch_started = time.perf_counter()
                if emit:
                    await emit({"type": "stt_final", "session_id": session_id, "text": transcript})
                self._ready_inputs.add(session_id)
                async with self._turn_client() as client:
                    headers = self._gateway_headers()
                    submitted = True  # A timed-out POST may already have been accepted.
                    response = await client.post("/v1/hardware/turn", headers=headers, json={**request, "transcript": transcript})
                    response.raise_for_status()
                    turn = response.json()
                    self.latency.record(
                        "bridge_accepted", session_id=session_id, device_id=device_id,
                        duration_ms=(time.perf_counter() - dispatch_started) * 1000,
                    )
                    deadline = asyncio.get_running_loop().time() + 115
                    while True:
                        self._check_cancel(cancelled)
                        if asyncio.get_running_loop().time() > deadline:
                            raise TimeoutError("qq-bridge hardware turn timed out")
                        response = await client.get("/v1/hardware/turn/" + turn["turn_id"], headers=headers)
                        response.raise_for_status()
                        result = response.json()
                        if result["state"] == "completed" and result.get("playback_confirmed") is True:
                            complete = True
                            return PipelineResult(session_id, device_id, self.character_id, transcript,
                                                  "NEUTRAL", result.get("reply") or "", b"", "pcm_s16le")
                        if result["state"] == "cancelled":
                            raise PipelineCancelled("hardware turn cancelled")
                        if result["state"] == "failed":
                            raise RuntimeError("qq-bridge hardware turn failed: " + str(result.get("error")))
                        await asyncio.sleep(.2)
        finally:
            self._ready_inputs.discard(session_id)
            if submitted and not complete:
                try:
                    async with self._turn_client() as client:
                        await client.post("/v1/hardware/cancel", headers=self._gateway_headers(), json=request)
                except (httpx.HTTPError, OSError):
                    pass
            self._unregister_session(session_id, cancelled)

    def close(self):
        with self._cancellation_lock:
            for event in self._active_cancellations.values():
                event.set()
        close = getattr(self.asr_engine, 'close', None)
        if callable(close):
            close()

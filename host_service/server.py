"""HTTP/WebSocket server for the TopPet ESP32 host link.

Run from the repository root:

    python -m host_service.server --host 0.0.0.0 --port 8765
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket
import uvicorn

from .bridge_pipeline import BridgePipeline, PipelineCancelled
from .hardware_control import DeviceLink, HardwareControl, install_control_routes
from .qwen_service import QwenServiceController
from audio.asr.isolated_whisper import MAX_RECORDING_BYTES
from audio.tts.qwen_engine import QwenTTSEngine, resolve_tts_config

logger = logging.getLogger("toppet.host_service")


def _new_session_id() -> str:
    return uuid.uuid4().hex


def create_app(pipeline: BridgePipeline | None = None) -> FastAPI:
    service = pipeline or BridgePipeline.from_bridge_config()
    hardware = HardwareControl(service.tts_engine, token_file=service.channel_config.get("hostTokenFile"),
                               latency=service.latency)
    voice_service = None
    if isinstance(service.tts_engine, QwenTTSEngine):
        profile = service.character_manager.get_profile(service.character_id)
        voice_config = resolve_tts_config(profile, voice_name=service.channel_config.get("qwenVoice"))
        voice_service = QwenServiceController(voice_config)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            if voice_service is not None:
                await asyncio.to_thread(voice_service.start_and_wait)
            await asyncio.to_thread(service.preload)
            async with service.gateway_connection():
                engine = service.tts_engine
                warm = None
                if isinstance(engine, QwenTTSEngine) and service.channel_config.get("quickReplies", True):
                    warm = asyncio.create_task(asyncio.to_thread(engine.prefetch))
                try:
                    yield
                finally:
                    if warm is not None:
                        engine.stop_prefetch()
                        await warm
        finally:
            await hardware.close()
            service.close()
            if voice_service is not None:
                await asyncio.to_thread(voice_service.stop)

    app = FastAPI(
        title="TopPet Host Service",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.pipeline = service
    app.state.hardware = hardware
    install_control_routes(app, hardware)

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ready",
            "service": "toppet-host",
            "version": app.version,
            "character_id": service.character_id,
            "asr": service.asr_name,
            "tts": service.tts_name,
            "ready_phrases": getattr(service.tts_engine, "ready_phrases", 0),
            "tts_voice": getattr(service.tts_engine, "voice_id", None),
            "chat_backend": service.chat_backend,
            "speaker_gain_db": hardware.speaker_gain_db,
            "tts_delivery_mode": getattr(service.tts_engine, 'delivery_mode', None),
        }

    @app.get("/api/v2/info")
    async def info_v2() -> dict[str, object]:
        return {
            "protocol": "toppet-host/v2",
            "websocket": "/ws",
            "audio": {
                "format": "pcm_s16le",
                "sample_rate": 16_000,
                "channels": 1,
                "bits_per_sample": 16,
                "frame_ms": 20,
                "pcm_bytes_per_frame": 640,
            },
        }

    @app.get("/api/v2/latency")
    async def latency() -> dict[str, object]:
        return {
            "summary": service.latency.summary(),
            "records": service.latency.records(),
        }

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            first = await websocket.receive()
            if first.get("type") == "websocket.disconnect":
                return
            command = (
                _json_message(first["text"])
                if first.get("text") is not None
                else {}
            )
            if (
                command.get("type") == "hello"
                and command.get("protocol") == "toppet-host/v2"
            ):
                await _handle_v2_websocket(websocket, service, command, hardware)
            else:
                await websocket.close(code=1002, reason="toppet-host/v2 is required")
        except Exception as exc:
            logger.exception("WebSocket pipeline failed")
            await _try_send(websocket, {
                "type": "error",
                "session_id": "connection",
                "code": "HOST_PIPELINE_ERROR",
                "message": str(exc),
            })

    return app


async def _handle_v2_websocket(
    websocket: WebSocket,
    service: BridgePipeline,
    hello: dict[str, Any],
    hardware: HardwareControl | None = None,
) -> None:
    """Long-lived v2 connection with framed microphone and TTS PCM."""
    device_id = str(hello.get("device_id", "top-pet-unknown"))[:128]
    audio = hello.get("audio")
    if not isinstance(audio, dict):
        raise ValueError("v2 hello.audio is required")
    expected_audio = {
        "format": "pcm_s16le",
        "sample_rate": 16_000,
        "channels": 1,
        "bits_per_sample": 16,
        "frame_ms": 20,
    }
    for key, expected in expected_audio.items():
        if audio.get(key) != expected:
            raise ValueError(f"unsupported hello.audio.{key}")

    send_lock = asyncio.Lock()
    active_session: str | None = None
    pcm_chunks: list[bytes] = []
    pending_frame: dict[str, object] | None = None
    expected_sequence = 0
    processing_tasks: set[asyncio.Task] = set()

    async def send_json(message: dict[str, object]) -> None:
        async with send_lock:
            await websocket.send_json(message)

    def activate_control(session_id):
        nonlocal active_session
        if active_session is not None:
            return False
        active_session = session_id
        return True

    def release_control(session_id):
        nonlocal active_session
        if active_session == session_id:
            active_session = None

    async def send_control_audio(session_id, chunk):
        async with send_lock:
            if active_session != session_id:
                raise InterruptedError("device session changed")
            await websocket.send_json({
                "type": "tts_audio", "session_id": session_id,
                "sequence": chunk.sequence, "bytes": len(chunk.pcm),
                "is_final": chunk.is_final, "buffer_bytes": 0,
            })
            await websocket.send_bytes(chunk.pcm)

    control_link = DeviceLink(
        device_id, "remote_control_v1" in hello.get("capabilities", []),
        send_json, send_control_audio, activate_control, release_control,
        resume_input=lambda session_id: active_session == session_id
            and service.input_ready(session_id),
    )
    if hardware is not None:
        hardware.attach(control_link)

    await send_json({
        "type": "hello_ack",
        "protocol": "toppet-host/v2",
        "device_id": device_id,
        "character_id": service.character_id,
        "connection_id": _new_session_id(),
    })

    def cancel_active() -> str | None:
        nonlocal active_session, pending_frame
        old_session = active_session
        if old_session is not None:
            service.cancel_session(old_session)
        active_session = None
        pending_frame = None
        return old_session

    async def run_pipeline(session_id: str, pcm: bytes) -> None:
        nonlocal active_session
        pipeline_ok = False

        async def emit(event: dict[str, object]) -> None:
            if active_session != session_id:
                return
            await send_json(event)

        try:
            await service.process_streamed_audio(
                pcm,
                session_id=session_id,
                device_id=device_id,
                emit=emit,
            )
            pipeline_ok = True
        except PipelineCancelled:
            if active_session == session_id:
                await send_json({"type": "cancelled", "session_id": session_id})
        except ValueError as exc:
            if active_session == session_id:
                await send_json({
                    "type": "error",
                    "session_id": session_id,
                    "code": "INVALID_AUDIO_OR_TRANSCRIPT",
                    "message": str(exc),
                })
        except Exception as exc:
            logger.exception("v2 pipeline failed session=%s", session_id)
            if active_session == session_id:
                await send_json({
                    "type": "error",
                    "session_id": session_id,
                    "code": "HOST_PIPELINE_ERROR",
                    "message": str(exc),
                })
        finally:
            if active_session == session_id:
                if not pipeline_ok:
                    control_link.legacy_busy = False
                    control_link.legacy_session = None
                active_session = None

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                cancel_active()
                return
            binary = message.get("bytes")
            if binary is not None:
                if pending_frame is None:
                    await send_json({
                        "type": "error",
                        "session_id": active_session or "none",
                        "code": "UNFRAMED_PCM",
                        "message": "binary PCM must follow a mic_frame event",
                    })
                    continue
                meta = pending_frame
                pending_frame = None
                session_id = str(meta["session_id"])
                sequence = int(meta["sequence"])
                accept = bool(meta["accept"])
                if session_id != active_session or not accept:
                    continue
                if len(binary) != 640:
                    await send_json({
                        "type": "error",
                        "session_id": session_id,
                        "code": "INVALID_PCM_FRAME_SIZE",
                        "message": f"expected 640 bytes, got {len(binary)}",
                    })
                    continue
                if not pcm_chunks:
                    service.latency.record(
                        "first_audio_frame_received",
                        session_id=session_id,
                        device_id=device_id,
                        sequence=sequence,
                        buffer_bytes=len(binary),
                    )
                pcm_chunks.append(binary)
                continue

            if message.get("text") is None:
                continue
            command = _json_message(message["text"])
            command_type = command.get("type")
            if hardware is not None:
                hardware.event(control_link, command)
            if command_type == "control_ready":
                continue
            if command_type == "listen_start":
                old_session = cancel_active()
                if old_session is not None:
                    await send_json({"type": "cancelled", "session_id": old_session})
                session_id = str(command.get("session_id", "")).strip()[:128]
                if not session_id:
                    raise ValueError("listen_start.session_id is required")
                active_session = session_id
                pcm_chunks.clear()
                expected_sequence = 0
                service.latency.record(
                    "session_created", session_id=session_id, device_id=device_id
                )
                await send_json({
                    "type": "state",
                    "session_id": session_id,
                    "state": "LISTENING",
                })
            elif command_type == "mic_frame":
                session_id = str(command.get("session_id", ""))
                sequence = int(command.get("sequence", -1))
                frame_bytes = int(command.get("bytes", -1))
                if pending_frame is not None:
                    await send_json({
                        "type": "error",
                        "session_id": session_id,
                        "code": "MISSING_PCM_PAYLOAD",
                        "message": "previous mic_frame had no binary payload",
                    })
                accept = session_id == active_session and frame_bytes == 640
                if accept and sequence >= MAX_RECORDING_BYTES // 640:
                    # Check before filling sequence gaps or forwarding a truncated turn.
                    cancel_active()
                    pcm_chunks.clear()
                    control_link.legacy_busy = False
                    control_link.legacy_session = None
                    accept = False
                    await send_json({"type": "error", "session_id": session_id,
                                     "code": "RECORDING_TOO_LONG"})
                if accept and sequence != expected_sequence:
                    await send_json({
                        "type": "error",
                        "session_id": session_id,
                        "code": "PCM_SEQUENCE_MISMATCH",
                        "expected_sequence": expected_sequence,
                        "actual_sequence": sequence,
                    })
                    if sequence > expected_sequence:
                        missing = sequence - expected_sequence
                        pcm_chunks.extend([bytes(640)] * missing)
                    else:
                        accept = False
                if accept:
                    expected_sequence = sequence + 1
                pending_frame = {
                    "session_id": session_id,
                    "sequence": sequence,
                    "accept": accept,
                }
            elif command_type == "listen_stop":
                session_id = str(command.get("session_id", ""))
                if session_id != active_session:
                    continue
                if pending_frame is not None:
                    await send_json({
                        "type": "error",
                        "session_id": session_id,
                        "code": "MISSING_PCM_PAYLOAD",
                        "message": "listen_stop arrived before binary PCM",
                    })
                    pending_frame = None
                pcm = b"".join(pcm_chunks)
                service.latency.record(
                    "audio_end_received",
                    session_id=session_id,
                    device_id=device_id,
                    sequence=max(0, expected_sequence - 1),
                    buffer_bytes=len(pcm),
                )
                # Register before scheduling so an immediate interrupt is observed.
                # Aborted recordings that never reach ASR need no persistent event.
                service.session_cancel_event(session_id)
                task = asyncio.create_task(run_pipeline(session_id, pcm))
                processing_tasks.add(task)
                task.add_done_callback(processing_tasks.discard)
            elif command_type == "abort":
                session_id = str(command.get("session_id", active_session or ""))
                service.cancel_session(session_id)
                if active_session == session_id:
                    active_session = None
                    pcm_chunks.clear()
                    pending_frame = None
                await send_json({"type": "cancelled", "session_id": session_id})
            elif command_type == "latency":
                session_id = str(command.get("session_id", "")).strip()[:128]
                node = str(command.get("node", "")).strip()[:64]
                allowed_nodes = {
                    "button_pressed",
                    "button_released",
                    "first_mic_frame_sent",
                    "last_mic_frame_sent",
                    "first_tts_frame_received",
                    "first_i2s_write",
                    "playback_underrun",
                    "playback_rebuffer_started",
                    "playback_rebuffer_finished",
                    "playback_finished",
                }
                if session_id and node in allowed_nodes:
                    raw_duration = int(command.get("duration_ms", 0))
                    service.latency.record(
                        node,
                        session_id=session_id,
                        device_id=device_id,
                        duration_ms=raw_duration if raw_duration > 0 else None,
                        sequence=max(0, int(command.get("sequence", 0))),
                        buffer_bytes=int(command.get("buffer_bytes", 0)),
                    )
            elif command_type == "ping":
                await send_json({"type": "pong", "session_id": active_session or ""})
            elif command_type != "hello":
                await send_json({
                    "type": "error",
                    "session_id": active_session or "none",
                    "code": "UNKNOWN_EVENT",
                    "message": str(command_type),
                })
    finally:
        if hardware is not None:
            hardware.detach(control_link)
        cancel_active()
        if processing_tasks:
            await asyncio.gather(*processing_tasks, return_exceptions=True)


def _json_message(text: str) -> dict[str, Any]:
    import json

    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("WebSocket command must be a JSON object")
    return value


async def _try_send(websocket: WebSocket, message: dict[str, object]) -> None:
    try:
        await websocket.send_json(message)
    except Exception:
        logger.debug("WebSocket closed before error event could be sent")


def main() -> None:
    parser = argparse.ArgumentParser(description="TopPet host HTTP/WebSocket service")
    parser.add_argument("--host", default=os.getenv("TOPPET_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("TOPPET_PORT", "8765")))
    parser.add_argument("--character", default="personal")
    parser.add_argument("--asr-model", default=os.getenv("TOPPET_ASR_MODEL", "small"))
    parser.add_argument("--asr-device", choices=("auto", "cpu", "cuda"), default=os.getenv("TOPPET_ASR_DEVICE", "auto"))
    parser.add_argument("--asr-compute-type", default="int8")
    parser.add_argument("--bridge-config", default=os.getenv("TOPPET_BRIDGE_CONFIG"))
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    pipeline = BridgePipeline.from_bridge_config(
        args.bridge_config,
        character_id=args.character,
        asr_model=args.asr_model,
        asr_device=args.asr_device,
        asr_compute_type=args.asr_compute_type,
    )
    app = create_app(pipeline)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()

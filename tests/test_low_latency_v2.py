"""Exercise the remaining WebSocket protocol through the QQ Bridge pipeline."""
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from host_service.bridge_pipeline import BridgePipeline
from host_service.server import create_app


@pytest.fixture
def host(tmp_path):
    token = tmp_path / "gateway-token"
    token.write_text("fixture", encoding="utf-8")
    calls = []

    def gateway(request):
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(202, json={"turn_id": "test-turn"})
        return httpx.Response(200, json={"state": "completed", "playback_confirmed": True})

    asr = SimpleNamespace(engine_name="test", transcribe_pcm=lambda pcm, rate: "你好")
    tts = SimpleNamespace(engine_name="test")
    config = {"deviceId": "test-device", "port": 8781, "gatewayTokenFile": str(token)}
    pipeline = BridgePipeline(
        asr, tts, config,
        client_factory=lambda **options: httpx.AsyncClient(transport=httpx.MockTransport(gateway), **options),
    )
    with TestClient(create_app(pipeline)) as client:
        yield client, calls


def hello(websocket):
    websocket.send_json({
        "type": "hello",
        "protocol": "toppet-host/v2",
        "device_id": "test-device",
        "audio": {"format": "pcm_s16le", "sample_rate": 16000, "channels": 1,
                  "bits_per_sample": 16, "frame_ms": 20},
    })
    assert websocket.receive_json()["protocol"] == "toppet-host/v2"


def test_microphone_frame_reaches_bridge_and_device_reconnects(host):
    client, calls = host
    with client.websocket_connect("/ws") as websocket:
        hello(websocket)
        websocket.send_json({"type": "listen_start", "session_id": "ws-1"})
        assert websocket.receive_json()["state"] == "LISTENING"
        websocket.send_json({"type": "mic_frame", "session_id": "ws-1", "sequence": 0, "bytes": 640})
        websocket.send_bytes(bytes(640))
        websocket.send_json({"type": "listen_stop", "session_id": "ws-1"})
        assert websocket.receive_json() == {"type": "stt_final", "session_id": "ws-1", "text": "你好"}

    with client.websocket_connect("/ws") as websocket:
        hello(websocket)
    microphone_request = next(request for request in calls if request.url.path == "/v1/hardware/turn")
    assert json.loads(microphone_request.content) == {
        "device_id": "test-device", "session_id": "ws-1", "transcript": "你好"
    }


def test_detects_missing_sequence_and_aborts_only_the_current_turn(host):
    client, calls = host
    with client.websocket_connect("/ws") as websocket:
        hello(websocket)
        websocket.send_json({"type": "listen_start", "session_id": "gap"})
        assert websocket.receive_json()["state"] == "LISTENING"
        websocket.send_json({"type": "mic_frame", "session_id": "gap", "sequence": 1, "bytes": 640})
        assert websocket.receive_json()["code"] == "PCM_SEQUENCE_MISMATCH"
        websocket.send_bytes(bytes(640))
        websocket.send_json({"type": "abort", "session_id": "gap"})
        assert websocket.receive_json() == {"type": "cancelled", "session_id": "gap"}
    assert not calls


def test_accepts_device_playback_metrics(host):
    client, _ = host
    with client.websocket_connect("/ws") as websocket:
        hello(websocket)
        websocket.send_json({"type": "latency", "session_id": "device-metric",
                             "node": "playback_rebuffer_finished", "duration_ms": 420,
                             "sequence": 7, "buffer_bytes": 16384})
        websocket.send_json({"type": "ping"})
        assert websocket.receive_json()["type"] == "pong"
    records = client.get("/api/v2/latency").json()["records"]
    metric = next(item for item in records if item["session_id"] == "device-metric")
    assert metric["duration_ms"] == 420
    assert metric["buffer_bytes"] == 16384


def test_legacy_voice_interfaces_are_removed(host):
    client, _ = host
    assert client.post("/api/v1/voice", content=bytes(640)).status_code == 404
    assert client.get("/api/v2/info").json()["protocol"] == "toppet-host/v2"
    with client.websocket_connect("/ws") as websocket:
        websocket.send_json({"type": "hello", "protocol": "toppet-host/v1"})
        with pytest.raises(WebSocketDisconnect) as error:
            websocket.receive_json()
    assert error.value.code == 1002


def test_long_turn_transport_and_overflow(host):
    client, _ = host
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        for session in ("overflow", "long"):
            ws.send_json({"type": "listen_start", "session_id": session})
            assert ws.receive_json()["state"] == "LISTENING"
            for seq in range(1501 if session == "overflow" else 1500):
                ws.send_json({"type": "mic_frame", "session_id": session, "sequence": seq, "bytes": 640})
                ws.send_bytes(bytes(640))
            if session == "overflow":
                assert ws.receive_json()["code"] == "RECORDING_TOO_LONG"
                assert not client.app.state.hardware.status()["devices"][0]["busy"]
                assert not client.app.state.pipeline._active_cancellations
            else:
                ws.send_json({"type": "listen_stop", "session_id": session})
                assert ws.receive_json()["type"] == "stt_final"

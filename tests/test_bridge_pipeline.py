"""Contracts for microphone routing: no local LLM, no duplicate TTS path."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from host_service.bridge_pipeline import BridgePipeline, PipelineCancelled
from host_service.hardware_control import HardwareControl, DeviceLink, SpeakRequest
from audio.pcm import AudioChunk


class NoLocalTTS:
    engine_name = 'test'
    def synthesize(self, *args, **kwargs):
        raise AssertionError('input path cannot synthesize an independent reply')


def pipeline_fixture(tmp_path, handler):
    token = tmp_path / 'gateway-token'
    token.write_text('fixture-secret', encoding='utf-8')
    config = {'enabled': True, 'userQQ': '12345', 'deviceId': 'pet-1', 'port': 8781,
              'gatewayTokenFile': str(token)}
    factory = lambda **kwargs: httpx.AsyncClient(**kwargs, transport=httpx.MockTransport(handler))
    asr = SimpleNamespace(engine_name='fake-asr', transcribe_pcm=lambda *_: '你记得我准备的课程吗')
    return BridgePipeline(asr, NoLocalTTS(), config, client_factory=factory)


def test_asr_text_enters_gateway_without_brain_or_local_tts(tmp_path):
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path))
        assert request.headers['authorization'] == 'Bearer fixture-secret'
        if request.method == 'POST':
            body = json.loads(request.content)
            assert body['transcript'] == '你记得我准备的课程吗'
            assert body['session_id'] == 'mic-1'
            assert 'user_id' not in body
            assert pipeline.input_ready('mic-1')
            return httpx.Response(202, json={'turn_id': 'hw-1'})
        return httpx.Response(200, json={'state': 'completed', 'playback_confirmed': True, 'reply': '交通课程。'})
    pipeline = pipeline_fixture(tmp_path, handler)
    result = asyncio.run(pipeline.process_streamed_audio(bytes(640), session_id='mic-1', device_id='pet-1'))
    assert result.reply == '交通课程。'
    assert calls == [('POST', '/v1/hardware/turn'), ('GET', '/v1/hardware/turn/hw-1')]
    assert not pipeline.input_ready('mic-1')


def test_local_abort_cancels_only_corresponding_gateway_turn(tmp_path):
    calls = []
    def handler(request):
        calls.append((request.url.path, json.loads(request.content) if request.content else {}))
        if request.url.path == '/v1/hardware/turn':
            return httpx.Response(202, json={'turn_id': 'hw-old'})
        if request.method == 'GET':
            pipeline.cancel_session('old-mic')
            return httpx.Response(200, json={'state': 'model'})
        return httpx.Response(200, json={'state': 'cancelled'})
    pipeline = pipeline_fixture(tmp_path, handler)
    with pytest.raises(PipelineCancelled):
        asyncio.run(pipeline.process_streamed_audio(bytes(640), session_id='old-mic', device_id='pet-1'))
    assert calls[-1] == ('/v1/hardware/cancel', {'device_id': 'pet-1', 'session_id': 'old-mic'})


def test_gateway_unavailable_never_falls_back_to_petbrain(tmp_path):
    def handler(request):
        raise httpx.ConnectError('offline')
    pipeline = pipeline_fixture(tmp_path, handler)
    with pytest.raises(httpx.ConnectError):
        asyncio.run(pipeline.process_streamed_audio(bytes(640), session_id='offline', device_id='pet-1'))


def test_factory_selects_buffered_qwen_voice(tmp_path):
    token = tmp_path / 'token'; token.write_text('fixture', encoding='utf-8')
    config = tmp_path / 'channel.json'
    config.write_text(json.dumps({'enabled': True, 'userQQ': '12345', 'deviceId': 'pet-1',
                                 'port': 8781, 'gatewayTokenFile': str(token)}), encoding='utf-8')
    manager = SimpleNamespace(get_profile=lambda _: {'tts': {'engine': 'qwen', 'voice': 'test-voice'}})
    with patch('host_service.bridge_pipeline.CharacterManager', return_value=manager), \
            patch('host_service.bridge_pipeline.IsolatedWhisperEngine'):
        pipeline = BridgePipeline.from_bridge_config(config)
        assert pipeline.tts_engine.voice_id == 'test-voice'
        assert pipeline.tts_engine.delivery_mode == 'buffered'


def test_reply_resumes_physical_wire_session_without_new_control_start():
    async def run():
        class TTS:
            def synthesize_stream(self, *args, **kwargs):
                yield AudioChunk(bytes(32000), 16000, 1, 16, 0, True)
        control = HardwareControl(TTS(), token='test')
        events = []
        async def send_json(message):
            events.append(message)
            assert message['session_id'] == 'physical-input'
            if message['type'] == 'tts_stop':
                control.event(link, {'type': 'latency', 'session_id': 'physical-input', 'node': 'playback_finished'})
        async def send_audio(session, chunk):
            assert session == 'physical-input'
        def no_activate(_):
            raise AssertionError('must not replace physical session with a new control session')
        link = DeviceLink('pet', True, send_json, send_audio, no_activate, lambda _: None,
                          legacy_busy=True, legacy_session='physical-input',
                          resume_input=lambda session: session == 'physical-input')
        control.attach(link)
        response = control.speak(SpeakRequest(device_id='pet', text='回复', request_id='bridge-turn',
                                               input_session_id='physical-input'))
        await control.actions[response['action_id']].task
        assert not any(event['type'] == 'control_start' for event in events)
        assert control.get(response['action_id'])['playback_confirmed']
        assert not link.legacy_busy
    asyncio.run(run())

def test_gateway_reuses_pool_and_refreshes_credentials_between_turns(tmp_path):
    headers = []
    def handle(request):
        headers.append(request.headers["authorization"])
        if request.method == "POST":
            return httpx.Response(202, json={"turn_id": "test-turn"})
        return httpx.Response(200, json={"state": "completed", "playback_confirmed": True})

    async def run():
        pipeline = pipeline_fixture(tmp_path, handle)
        with patch.object(pipeline, "_client", wraps=pipeline._client) as factory:
            async with pipeline.gateway_connection():
                for index in (1, 2):
                    (tmp_path / "gateway-token").write_text(f"fixture-{index}", encoding="utf-8")
                    await pipeline.process_streamed_audio(bytes(640), session_id=str(index), device_id="pet-1")
                assert factory.call_count == 1
                client = pipeline._gateway
            assert client.is_closed
            marks = [r for r in pipeline.latency.records() if r["node"] == "bridge_accepted"]
            assert len(marks) == 2 and all(r["duration_ms"] >= 0 for r in marks)

    asyncio.run(run())
    assert headers == ["Bearer fixture-1"] * 2 + ["Bearer fixture-2"] * 2

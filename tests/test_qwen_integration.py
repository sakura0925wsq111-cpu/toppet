import audioop
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from audio.tts.qwen_engine import QwenTTSEngine, resolve_tts_config
from host_service.qwen_service import QwenServiceController


class Response:
    status_code = 200
    headers = {'X-Sample-Rate': '24000', 'X-Channels': '1', 'X-Bits-Per-Sample': '16',
               'X-PCM-Format': 'pcm_s16le', 'X-Voice-Id': 'qwen-user-20261028'}

    def __init__(self, pcm, gate=None):
        self.pcm, self.gate, self.closed = pcm, gate, False

    def iter_content(self, chunk_size):
        if self.gate:
            self.gate.wait(2)
        for start in range(0, len(self.pcm), 257):
            yield self.pcm[start:start+257]

    def close(self):
        self.closed = True


def engine(response):
    return QwenTTSEngine(session=SimpleNamespace(post=lambda *a, **kw: response))


def test_qwen_pcm_resampling_is_continuous_and_final_marker_is_unique():
    pcm = b''.join(int(i % 4000).to_bytes(2, 'little', signed=True) for i in range(24000))
    response = Response(pcm)
    chunks = list(engine(response).synthesize_stream('测试'))
    expected, _ = audioop.ratecv(pcm, 2, 1, 24000, 16000, None)
    assert b''.join(c.pcm for c in chunks) == expected
    assert [c.sequence for c in chunks] == list(range(len(chunks)))
    assert sum(c.is_final for c in chunks) == 1 and chunks[-1].is_final
    assert all((c.sample_rate, c.channels, c.bits_per_sample) == (16000, 1, 16) for c in chunks)
    assert response.closed


def test_cancel_while_waiting_for_sentence_returns_without_late_pcm():
    gate, cancel = threading.Event(), threading.Event()
    response = Response(bytes(4096), gate)
    received = []
    worker = threading.Thread(target=lambda: received.extend(engine(response).synthesize_stream('测试', cancel)))
    worker.start()
    time.sleep(0.05)
    cancel.set()
    worker.join(0.5)
    assert not worker.is_alive() and received == []
    gate.set()
    deadline = time.monotonic()+1
    while not response.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert response.closed


def test_wrong_voice_is_rejected_and_connection_is_closed():
    response = Response(bytes(10))
    response.headers = {**response.headers, 'X-Voice-Id': 'wrong-voice'}
    with pytest.raises(RuntimeError, match='voice does not match'):
        list(engine(response).synthesize_stream('你好'))
    assert response.closed


def test_empty_stream_is_an_error():
    with pytest.raises(RuntimeError, match='no PCM'):
        list(engine(Response(b'')).synthesize_stream('你好'))


def test_existing_matching_qwen_service_is_reused_without_ownership():
    controller = QwenServiceController()
    with patch.object(controller, 'is_ready', return_value=True), patch('subprocess.Popen') as popen:
        controller.start_and_wait()
        controller.stop()
    popen.assert_not_called()


def test_remote_companion_address_is_rejected():
    with pytest.raises(ValueError, match='localhost'):
        QwenServiceController({'api_url': 'http://example.com:9891'})


def test_ready_service_must_match_selected_runtime():
    controller = QwenServiceController({'qwen_runtime': 'fast'})
    payload = {'status': 'ready', 'service': 'toppet-qwen-tts', 'voice_id': controller.voice_id,
               'inference_backend': 'baseline'}
    with patch('host_service.qwen_service.requests.get', return_value=SimpleNamespace(status_code=200,json=lambda:payload)):
        assert not controller.is_ready()
        payload['inference_backend']='fast'
        assert not controller.is_ready()
        payload['decoder_mode']='full-context-prefix'
        assert controller.is_ready()


def test_runtime_switch_does_not_change_voice_identity(monkeypatch):
    monkeypatch.setenv('TOPPET_QWEN_RUNTIME', 'fast')
    profile={'tts':{'engine':'qwen','voice':'qwen-user-20261028','api_url':'http://127.0.0.1:9891'}}
    config=resolve_tts_config(profile)
    assert config['qwen_runtime']=='fast' and config['voice']=='qwen-user-20261028'
    assert 'qwen_runtime' not in profile['tts']


@pytest.mark.parametrize('voice_name', ['audio-20261214', 'user-20261028'])
def test_selecting_a_voice_updates_the_id_and_directory(tmp_path, voice_name):
    profile = {'tts': {'engine': 'qwen', 'voice': 'qwen-user-20261028', 'runtime_root': str(tmp_path)}}
    config = resolve_tts_config(profile, voice_name=voice_name)
    controller = QwenServiceController(config)
    assert controller.voice_id == f'qwen-{voice_name}'
    assert controller.voice_dir == tmp_path / 'voices' / voice_name
    assert profile['tts']['voice'] == 'qwen-user-20261028'


def test_abandoned_stream_cancels_only_its_request_id():
    response=Response(bytes(20000))
    response.headers={**response.headers,'X-Request-Id':'cancel-only-this-turn'}
    gen=engine(response).synthesize_stream('测试')
    next(gen)
    with patch('audio.tts.qwen_engine.requests.post') as cancel:
        gen.close()
    cancel.assert_called_once_with('http://127.0.0.1:9891/tts/cancel',
        json={'request_id':'cancel-only-this-turn'},timeout=1)


def test_successful_stream_does_not_send_cancel_request():
    response=Response(bytes(20000))
    response.headers={**response.headers,'X-Request-Id':'successful-turn'}
    with patch('audio.tts.qwen_engine.requests.post') as cancel:
        assert list(engine(response).synthesize_stream('测试'))[-1].is_final
    cancel.assert_not_called()


def test_first_pcm_is_forwarded_without_waiting_for_next_codec_chunk():
    gate=threading.Event()
    response=Response(b'')
    def body(chunk_size):
        yield bytes(4096)
        gate.wait(2)
        yield bytes(4096)
    response.iter_content=body
    received=[]
    source=engine(response).synthesize_stream('测试')
    worker=threading.Thread(target=lambda:received.append(next(source)))
    worker.start()
    worker.join(0.5)
    assert not worker.is_alive() and received and received[0].pcm
    gate.set()
    source.close()


def test_fixed_phrases_are_voice_local_complete_and_interruptible():
    from audio.pcm import AudioChunk
    engine = QwenTTSEngine(runtime='fast', delivery_mode='buffered')
    chunks = [AudioChunk(b'aa', 16000, 1, 16, 0), AudioChunk(b'', 16000, 1, 16, 1, True)]
    with patch.object(engine, '_generate', return_value=chunks) as generate:
        engine.prefetch()
        assert engine.ready_phrases == generate.call_count == 8
        assert list(engine.synthesize_stream('在呢，你说。')) == chunks
        stop = threading.Event()
        stream = engine.synthesize_stream('今天是星期五。', stop)
        assert next(stream) == chunks[0]
        stop.set()
        assert list(stream) == []
        assert generate.call_count == 8
        for _ in range(2):
            assert list(engine.synthesize_stream('其他对话')) == chunks
        assert generate.call_count == 10
        assert QwenTTSEngine(voice_id='another').ready_phrases == 0
    fresh = QwenTTSEngine(runtime='fast', delivery_mode='buffered')
    with patch.object(fresh, '_generate', return_value=chunks[:1]):
        fresh.prefetch()
        assert fresh.ready_phrases == 0

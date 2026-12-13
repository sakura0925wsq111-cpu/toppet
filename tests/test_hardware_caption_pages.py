import asyncio
import threading
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw

from audio.asr.whisper_asr import FasterWhisperEngine
from audio.pcm import AudioChunk
from audio.tts.qwen_engine import QwenTTSEngine
from host_service.subtitle import paginate_subtitle_text, _wrap_all_lines, MAX_LINES, build_response_ui_event
from host_service.hardware_control import HardwareControl, DeviceLink, SpeakRequest


def test_long_reply_has_complete_readable_pages_instead_of_ellipsis():
    text = '我记得你之前提到的事情。我们可以慢慢聊，不着急一次把所有内容说完。DeepSeek 和 QQ 的聊天背景也会保留，每一页字幕都应该能读到。'
    pages = paginate_subtitle_text(text)
    assert len(pages) > 1
    assert ''.join(pages) == text
    draw = ImageDraw.Draw(Image.new('1', (1, 1)))
    for index, page in enumerate(pages):
        assert len(_wrap_all_lines(page, draw)) <= MAX_LINES
        assert '…' not in page
        assert build_response_ui_event(page, 'HAPPY', index)['data']


def test_paged_reply_preserves_one_tts_request_and_exact_pcm():
    async def run():
        text = '这是一段需要分页显示的完整回复，不能只显示开头和省略号。声音仍然只合成一次，字幕按音频位置切换。'
        pcm = np.arange(16000, dtype='<i2').tobytes()
        class TTS:
            calls = []
            def synthesize_stream(self, value, **kwargs):
                self.calls.append(value)
                yield AudioChunk(pcm[:16000], 16000, 1, 16, 0, False)
                yield AudioChunk(pcm[16000:], 16000, 1, 16, 1, True)
        tts = TTS()
        control = HardwareControl(tts, token='fixture')
        subtitles, chunks, events = [], [], []
        async def send_json(message):
            events.append(message)
            if message['type'] == 'tts_sentence_start':
                subtitles.append(message['text'])
            if message['type'] == 'tts_stop':
                control.event(link, {'type': 'latency', 'session_id': 'mic-1', 'node': 'playback_finished'})
        async def send_audio(session, chunk):
            assert session == 'mic-1'
            chunks.append(chunk.pcm)
        link = DeviceLink('pet', True, send_json, send_audio, lambda _: False, lambda _: None,
                          legacy_busy=True, legacy_session='mic-1', resume_input=lambda sid: sid == 'mic-1')
        control.attach(link)
        accepted = control.speak(SpeakRequest(device_id='pet', input_session_id='mic-1',
                                              text=text, request_id='caption-test'))
        await control.actions[accepted['action_id']].task
        assert tts.calls == [text]
        assert b''.join(chunks) == pcm
        assert ''.join(subtitles) == text
        assert len(subtitles) > 1
        assert control.get(accepted['action_id'])['playback_confirmed']
    asyncio.run(run())


def test_short_voice_reaches_decoder_with_context_without_vad_erasure():
    seen = {}
    class Model:
        def transcribe(self, source, **options):
            seen.update({'source': source, **options})
            return iter([SimpleNamespace(text='在吗')]), None
    engine = FasterWhisperEngine(model_size='base')
    engine._model = Model()
    original = np.arange(6400, dtype='<i2').tobytes()  # 400ms, not discarded.
    assert engine.transcribe_pcm(original) == '在吗'
    assert seen['source'].size == 6400 + 1280 + 5120
    assert np.any(seen['source'][1280:1280+6400])
    assert seen['vad_filter'] is False
    assert seen['max_new_tokens'] == 32
    assert seen['condition_on_previous_text'] is False


def test_long_voice_keeps_all_samples():
    seen = {}
    class Model:
        def transcribe(self, source, **kwargs):
            seen['samples'] = source.size
            return iter([SimpleNamespace(text='完整长句')]), None
    engine = FasterWhisperEngine(model_size='base'); engine._model = Model()
    # Use a bounded non-silent waveform. Pure digital silence is now rejected
    # before decoding rather than relying on a model to invent a transcript.
    original = (1000 * np.sin(2 * np.pi * 400 * np.arange(64000) / 16000)).astype('<i2').tobytes()
    assert engine.transcribe_pcm(original) == '完整长句'
    assert seen['samples'] == 64000


def test_progressive_single_page_can_start_before_qwen_finishes(monkeypatch):
    monkeypatch.setenv("TOPPET_PROGRESSIVE_REPLY", "1")
    monkeypatch.setenv("TOPPET_SPEAKER_GAIN_DB", "0")
    first_pcm = bytes(40960)
    tail = b"\x01\x00" * 320
    started_playback = threading.Event()

    class TTS(QwenTTSEngine):
        def synthesize_stream(self, text, cancel_event=None, *, delivery_mode=None):
            assert delivery_mode == "progressive"
            yield AudioChunk(first_pcm, 16000, 1, 16, 0)
            if not started_playback.wait(timeout=2):
                raise AssertionError("first playable window was not sent during synthesis")
            yield AudioChunk(tail, 16000, 1, 16, 1, True)

    async def run():
        text = "好啊，那就这么定了。有时间我们再慢慢把这件事聊完。"
        assert len(paginate_subtitle_text(text)) == 1
        control = HardwareControl(TTS(runtime="fast", delivery_mode="buffered"), token="test")
        delivered = []
        ready = []

        async def send_json(message):
            if message["type"] == "tts_sentence_ready":
                ready.append(message["bytes"])
            if message["type"] == "tts_stop":
                control.event(link, {"type": "latency", "session_id": "input", "node": "playback_finished"})

        async def send_audio(_session, chunk):
            delivered.append(chunk.pcm)
            if sum(map(len, delivered)) >= len(first_pcm):
                started_playback.set()

        link = DeviceLink("pet", True, send_json, send_audio, lambda _: False, lambda _: None,
                          legacy_busy=True, legacy_session="input", resume_input=lambda _: True)
        control.attach(link)
        result = control.speak(SpeakRequest(device_id="pet", input_session_id="input", text=text,
                                            request_id="progressive-test"))
        await control.actions[result["action_id"]].task
        action = control.get(result["action_id"])
        assert action["playback_confirmed"]
        assert action["speech_mode"] == "progressive-full-context"
        assert ready == [len(first_pcm), len(tail)]
        assert b"".join(delivered) == first_pcm + tail

    asyncio.run(run())

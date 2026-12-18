import asyncio

import numpy as np
import pytest

from audio.pcm import AudioChunk
from host_service.latency import LatencyTracker
from host_service.hardware_control import HardwareControl, DeviceLink, SpeakRequest


def test_compensates_codec_boost_without_changing_audio_length(monkeypatch):
    monkeypatch.setenv('TOPPET_SPEAKER_GAIN_DB', '-12.5')
    source = np.full(16000, 30000, dtype='<i2').tobytes()
    class TTS:
        def synthesize_stream(self, *args, **kwargs):
            yield AudioChunk(source, 16000, 1, 16, 0, True)
    async def run():
        control = HardwareControl(TTS(), token='test', latency=LatencyTracker())
        output = bytearray()
        async def event(message):
            if message['type'] == 'tts_stop':
                control.event(link, {'type':'latency', 'node':'playback_finished', 'session_id':'input'})
        async def audio(session, chunk):
            output.extend(chunk.pcm)
        link = DeviceLink('pet', True, event, audio, lambda _: False, lambda _: None,
                          legacy_busy=True, legacy_session='input', resume_input=lambda _: True)
        control.attach(link)
        accepted = control.speak(SpeakRequest(device_id='pet', input_session_id='input', text='你好',request_id='gain-test'))
        await control.actions[accepted['action_id']].task
        marks = control.latency.records()
        assert [m["node"] for m in marks] == ["bridge_reply_received", "reply_pcm_ready"]
        assert all(m["session_id"] == "input" for m in marks)
        assert marks[-1]["buffer_bytes"] == len(source)
        assert len(output) == len(source)
        samples = np.frombuffer(output, dtype='<i2')
        assert np.all(np.abs(samples) <= 7115)
        # +12.5 dB at the existing codec recovers the source with rounding error.
        assert abs(float(samples.mean()) * 10 ** (12.5 / 20) - 30000) < 3
        assert control.get(accepted['action_id'])['playback_confirmed']
        timing = control.get(accepted['action_id'])['timings_ms']
        assert timing['synthesis_started'] <= timing['first_tts_pcm'] <= timing['synthesis_complete']
        assert timing['synthesis_complete'] <= timing['first_audio_sent'] <= timing['device_playback_finished']
    asyncio.run(run())


@pytest.mark.parametrize('value', ['nan', 'inf', '10', '-50'])
def test_invalid_gain_is_rejected(monkeypatch, value):
    monkeypatch.setenv('TOPPET_SPEAKER_GAIN_DB', value)
    with pytest.raises(ValueError):
        HardwareControl(None)


def test_quiet_lead_preserves_onset_internal_silence_and_tail():
    from host_service.hardware_control import trim_quiet_lead
    pause = bytes(320 * 30)
    speech = np.array([-32768, 1200, 34, -1200], dtype='<i2').tobytes()
    tail = speech + pause + speech + pause
    assert trim_quiet_lead(pause + tail) == bytes(320 * 10) + tail
    assert trim_quiet_lead(tail) == tail
    assert trim_quiet_lead(pause) == pause
    quiet_voice = np.full(160 * 15, 13, dtype='<i2').tobytes()
    assert trim_quiet_lead(quiet_voice + tail) == quiet_voice + tail
    assert trim_quiet_lead(bytes(320 * 42) + tail) == bytes(320 * 10) + tail

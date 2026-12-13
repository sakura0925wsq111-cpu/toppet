"""Exercise real local ASR and Qwen through TopPet, with a fixed reply and no LLM API call."""
import argparse
import asyncio
import audioop
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['HF_HUB_OFFLINE'] = '1'

from audio.asr.whisper_asr import FasterWhisperEngine
from audio.tts.qwen_engine import QwenTTSEngine
from host_service.pipeline import HostPipeline


class FixedReply:
    def process_stream(self, text, on_emotion=None, on_text_delta=None, cancel_event=None):
        if on_emotion:
            on_emotion('NEUTRAL')
        if on_text_delta:
            on_text_delta('在呢，咋了。')
        return SimpleNamespace(emotion='NEUTRAL', content='在呢，咋了。')

    def close(self, wait=False):
        pass


async def run(args):
    with wave.open(str(args.input), 'rb') as source:
        assert source.getnchannels() == 1 and source.getsampwidth() == 2
        pcm = source.readframes(source.getnframes())
        if source.getframerate() != 16000:
            pcm, _ = audioop.ratecv(pcm, 2, 1, source.getframerate(), 16000, None)
    runtime = os.getenv('TOPPET_QWEN_RUNTIME', 'fast')
    size = 20480 if runtime == 'fast' else 25600
    initial = 20480 if runtime == 'fast' else 40960
    pipeline = HostPipeline(FixedReply(), FasterWhisperEngine(model_size='base'), QwenTTSEngine(runtime=runtime),
        playback_window_bytes=size,initial_playback_window_bytes=initial)
    chunks, events = [], []
    async def event(value):
        events.append(value)
    async def audio(value):
        chunks.append(value)
    started = time.perf_counter()
    result = await asyncio.wait_for(pipeline.process_streamed_audio(pcm, session_id='qwen-software-smoke',
        device_id='software-probe', emit=event, send_audio=audio), timeout=120)
    elapsed = time.perf_counter()-started
    assert chunks and result.transcript
    assert [c.sequence for c in chunks] == list(range(len(chunks)))
    assert all((c.sample_rate, c.channels, c.bits_per_sample) == (16000, 1, 16) for c in chunks)
    ready = [e for e in events if e['type'] == 'tts_sentence_ready']
    output = b''.join(c.pcm for c in chunks)
    assert sum(e['bytes'] for e in ready) == len(output)
    assert any(e['type'] == 'tts_stop' for e in events)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(args.output), 'wb') as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16000)
        target.writeframes(output)
    report = {'status': 'passed', 'scope': 'real local ASR + fixed reply + real Qwen HTTP + TopPet playback windows; no physical device',
              'transcript': result.transcript, 'reply': result.reply, 'elapsed_seconds': elapsed,
              'audio_seconds': len(output)/32000, 'pcm_chunks': len(chunks), 'playback_windows': len(ready),
              'sample_rate': 16000, 'output': str(args.output), 'events': events}
    args.output.with_suffix('.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k != 'events'}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', type=Path, default=Path(r'D:\Qwen3TTS\voices\user-20261028\samples\sample-01.wav'))
    parser.add_argument('--output', type=Path, default=ROOT/'artifacts'/'qwen-integration-20261028'/'pipeline-smoke.wav')
    asyncio.run(run(parser.parse_args()))

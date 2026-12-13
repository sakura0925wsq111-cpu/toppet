"""Probe the local ASR and Qwen HTTP services with a fixed reply."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("HF_HUB_OFFLINE", "1")

from audio.asr.isolated_whisper import IsolatedWhisperEngine
from audio.pcm import IncrementalPCMResampler
from audio.tts.qwen_engine import QwenTTSEngine


def run(args):
    with wave.open(str(args.input), "rb") as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2:
            raise ValueError("input must be a mono signed 16-bit WAV")
        resampler = IncrementalPCMResampler(source.getframerate())
        pcm = resampler.feed(source.readframes(source.getnframes()), final=True)

    started = time.perf_counter()
    asr = IsolatedWhisperEngine(model_size="small")
    try:
        transcript = asr.transcribe_pcm(pcm, 16000).strip()
    finally:
        asr.close()
    if not transcript:
        raise RuntimeError("Whisper did not return a transcript")

    reply = "在呢，咋了。"
    runtime = os.getenv("TOPPET_QWEN_RUNTIME", "fast")
    qwen = QwenTTSEngine(runtime=runtime, delivery_mode="buffered")
    chunks = list(qwen.synthesize_stream(reply))
    if not chunks or not chunks[-1].is_final:
        raise RuntimeError("Qwen output did not finish")
    if any((chunk.sample_rate, chunk.channels, chunk.bits_per_sample) != (16000, 1, 16) for chunk in chunks):
        raise RuntimeError("Qwen output does not match the device PCM format")
    output = b"".join(chunk.pcm for chunk in chunks)
    if not output:
        raise RuntimeError("Qwen returned no PCM")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(args.output), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16000)
        target.writeframes(output)
    report = {
        "status": "passed",
        "scope": "local isolated Whisper and buffered Qwen HTTP",
        "transcript": transcript,
        "reply": reply,
        "elapsed_seconds": time.perf_counter() - started,
        "audio_seconds": len(output) / 32000,
        "pcm_chunks": len(chunks),
        "sample_rate": 16000,
        "output": str(args.output),
    }
    result = json.dumps(report, ensure_ascii=False, indent=2)
    args.output.with_suffix(".json").write_text(result + "\n", encoding="utf-8")
    print(result, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=Path("D:/Qwen3TTS/voices/user-20261028/samples/sample-01.wav"))
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/qwen-smoke/reply.wav")
    run(parser.parse_args())

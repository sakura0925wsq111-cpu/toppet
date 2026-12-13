"""Measurements of client PCM arrival; no claims about a physical loudspeaker."""
from __future__ import annotations

import array
import hashlib
import math
import re
import sys
import threading
import time
import wave
from pathlib import Path


def percentile(values, quantile):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]


def normalize(text):
    return re.sub(r"[^0-9a-z\u3400-\u9fff]", "", text.lower())


def character_error(expected, actual):
    left, right = normalize(expected), normalize(actual)
    row = list(range(len(right) + 1))
    for index, char in enumerate(left, 1):
        following = [index]
        for offset, other in enumerate(right, 1):
            following.append(min(following[-1] + 1, row[offset] + 1,
                                 row[offset - 1] + (char != other)))
        row = following
    return {"reference_chars": len(left), "errors": row[-1],
            "cer": row[-1] / len(left) if left else None,
            "false_positive_chars": len(right) if not left else None}


def simulated_starvation(arrivals, durations, prebuffer_ms, finished_ms):
    """Idealized arrival trace, not ESP32's rebuffer/UI/network/I2S algorithm."""
    if not arrivals:
        return {"start_ms": None, "gaps_ms": []}
    total = 0.0
    start = finished_ms
    for arrival, duration in zip(arrivals, durations):
        total += duration
        if total * 1000 >= prebuffer_ms:
            start = arrival
            break
    end = start
    gaps = []
    for arrival, duration in zip(arrivals, durations):
        if arrival > end:
            gaps.append(round(arrival - end, 3))
            end = arrival
        end += duration * 1000
    return {"start_ms": round(start, 3), "gaps_ms": gaps}


def measure_tts(candidate, text, *, clock=time.perf_counter, prebuffer_ms=160,
                cancel_after_chunks=None, audio_path: Path | None = None):
    event = threading.Event()
    started = clock()
    source = iter(candidate.synthesize_stream(text, event))
    arrivals, durations = [], []
    digest = hashlib.sha256()
    byte_count = sample_count = clipped = energy = peak = 0
    expected_sequence = 0
    final_seen = False
    cancelled = False
    close_ms = None
    writer = None
    try:
        if audio_path is not None:
            writer = wave.open(str(audio_path), "wb")
            writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for chunk in source:
            arrived = (clock() - started) * 1000
            if (chunk.sample_rate, chunk.channels, chunk.bits_per_sample) != (16000, 1, 16):
                raise ValueError("candidate must adapt PCM to 16000 Hz mono signed 16-bit")
            if not chunk.pcm:
                continue
            if len(chunk.pcm) % 2 or chunk.sequence != expected_sequence or final_seen:
                raise ValueError("invalid PCM boundary, sequence, or data after final marker")
            expected_sequence += 1
            final_seen = chunk.is_final
            digest.update(chunk.pcm)
            byte_count += len(chunk.pcm)
            if byte_count > 16000 * 2 * 120 or len(arrivals) >= 10000:
                raise ValueError("benchmark audio limit exceeded")
            arrivals.append(arrived)
            durations.append(len(chunk.pcm) / 32000)
            samples = array.array("h", chunk.pcm)
            if sys.byteorder != "little":
                samples.byteswap()
            sample_count += len(samples)
            energy += sum(value * value for value in samples)
            clipped += sum(value in (-32768, 32767) for value in samples)
            peak = max(peak, max(abs(value) for value in samples))
            if writer:
                writer.writeframesraw(chunk.pcm)
            if cancel_after_chunks is not None and len(arrivals) >= cancel_after_chunks:
                cancelled = True
                event.set()
                closed_at = clock()
                close = getattr(source, "close", None)
                if callable(close):
                    close()
                close_ms = (clock() - closed_at) * 1000
                break
        finished_ms = (clock() - started) * 1000
        if not arrivals:
            raise ValueError("candidate produced empty audio")
        if not cancelled and not final_seen:
            raise ValueError("candidate ended without final PCM marker")
        seconds = byte_count / 32000
        remaining_audio = seconds - durations[0]
        simulation = simulated_starvation(arrivals, durations, prebuffer_ms, finished_ms)
        return {
            "status": "cancelled" if cancelled else "measured",
            "first_pcm_ms": round(arrivals[0], 3), "elapsed_ms": round(finished_ms, 3),
            "audio_seconds": round(seconds, 6), "pcm_bytes": byte_count,
            "pcm_sha256": digest.hexdigest(), "chunks": len(arrivals),
            "total_rtf": finished_ms / 1000 / seconds if not cancelled else None,
            "steady_rtf": (finished_ms - arrivals[0]) / 1000 / remaining_audio
                if not cancelled and remaining_audio > 0 else None,
            "max_arrival_gap_ms": max((b - a for a, b in zip(arrivals, arrivals[1:])), default=0.0),
            "peak": peak / 32768, "rms": math.sqrt(energy / sample_count) / 32768,
            "clipped_fraction": clipped / sample_count,
            "simulation": {"prebuffer_ms": prebuffer_ms, **simulation,
                           "assumptions": "ideal PCM arrival and continuous consumption; not device playback"},
            "client_close_ms": round(close_ms, 3) if close_ms is not None else None,
            "backend_cancel_ms": None, "device_cancel_ms": None,
            "first_device_sound_ms": None, "device_underruns": None,
            "human_similarity": None, "human_naturalness": None,
        }
    finally:
        close = getattr(source, "close", None)
        if callable(close):
            close()
        if writer:
            writer.close()


def measure_asr(candidate, pcm, expected, *, clock=time.perf_counter, include_transcripts=False):
    started = clock()
    actual = candidate.transcribe_pcm(pcm, sample_rate=16000)
    elapsed = (clock() - started) * 1000
    if not isinstance(actual, str):
        raise ValueError("ASR must return a transcript string")
    result = {"status": "measured", "latency_ms": round(elapsed, 3),
              "input_audio_seconds": len(pcm) / 32000,
              "input_sha256": hashlib.sha256(pcm).hexdigest(),
              "reference_sha256": hashlib.sha256(expected.encode()).hexdigest(),
              "transcript_sha256": hashlib.sha256(actual.encode()).hexdigest(),
              **character_error(expected, actual), "normalization": "zh_char_alnum_v1",
              "acoustic_acceptance": "not_verified"}
    if include_transcripts:
        result.update(expected=expected, actual=actual)
    return result

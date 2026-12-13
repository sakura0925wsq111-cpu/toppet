"""Offline audio-quality report for TTS output and device-bound PCM.

This tool answers one question: *where* in the playback chain does the sound
degrade?  It only measures the samples it is given; it never claims to have
measured a physical loudspeaker.

Metrics per file
----------------
level      peak / RMS / crest factor in dBFS, clipping and DC offset
spectrum   energy share per band, 95% energy roll-off
resample   (opt-in) linear-interpolation downsampling compared against a
           band-limited reference, reported as in-band SNR and per-band droop

Usage
-----
    python tools/audio_quality_report.py <wav> [<wav> ...]
    python tools/audio_quality_report.py <wav> --reference <ref.wav>
    python tools/audio_quality_report.py <wav> --resample-check --json out.json

Exit code is 0 when the report is produced.  Thresholds in ``diagnose`` are
reporting heuristics, not acceptance criteria.
"""

from __future__ import annotations

import argparse
import json
import sys
import wave
from pathlib import Path

import numpy as np

BANDS = (
    (0, 1000),
    (1000, 2000),
    (2000, 4000),
    (4000, 6000),
    (6000, 8000),
    (8000, 10000),
    (10000, 12000),
)

FULL_SCALE = 32767.0


def _db(value: float, floor: float = 1e-20) -> float:
    return 20.0 * np.log10(max(value, floor))


def load_wav(path: Path) -> tuple[np.ndarray, int, int]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    if width != 2:
        raise SystemExit(f"{path}: only 16-bit PCM WAV is supported")
    data = np.frombuffer(frames, dtype="<i2").astype(np.float64)
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate, channels


def band_power(samples: np.ndarray, rate: int, low: float, high: float) -> float:
    windowed = samples * np.hanning(len(samples))
    power = np.abs(np.fft.rfft(windowed)) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1.0 / rate)
    return float(power[(freqs >= low) & (freqs < high)].sum())


def rolloff_hz(samples: np.ndarray, rate: int, fraction: float = 0.95) -> float:
    windowed = samples * np.hanning(len(samples))
    power = np.abs(np.fft.rfft(windowed)) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1.0 / rate)
    cumulative = np.cumsum(power)
    if cumulative[-1] <= 0:
        return 0.0
    return float(freqs[np.searchsorted(cumulative, cumulative[-1] * fraction)])


def band_table(samples: np.ndarray, rate: int) -> dict[str, float]:
    total = band_power(samples, rate, 0, rate / 2)
    table = {}
    for low, high in BANDS:
        if low >= rate / 2:
            continue
        share = band_power(samples, rate, low, high) / total if total > 0 else 0.0
        table[f"{low // 1000}-{high // 1000}k"] = round(10 * np.log10(max(share, 1e-20)), 1)
    return table


def level_stats(samples: np.ndarray) -> dict[str, float]:
    peak = float(np.abs(samples).max()) if samples.size else 0.0
    rms = float(np.sqrt((samples ** 2).mean())) if samples.size else 0.0
    clipped = int((np.abs(samples) >= FULL_SCALE).sum())
    return {
        "peak_dbfs": round(_db(peak / FULL_SCALE), 1),
        "rms_dbfs": round(_db(rms / FULL_SCALE), 1),
        "crest_db": round(_db(peak / rms) if rms > 0 else 0.0, 1),
        "clipped_samples": clipped,
        "clipped_fraction": round(clipped / samples.size, 6) if samples.size else 0.0,
        "dc_offset": round(float(samples.mean() / FULL_SCALE), 6) if samples.size else 0.0,
        "unused_headroom_db": round(-_db(peak / FULL_SCALE), 1),
    }


def fft_resample(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Band-limited reference resampler: truncate the spectrum at Nyquist."""
    length = len(samples)
    spectrum = np.fft.rfft(samples)
    new_length = int(round(length * target_rate / source_rate))
    trimmed = np.zeros(new_length // 2 + 1, dtype=complex)
    keep = min(len(spectrum), len(trimmed))
    trimmed[:keep] = spectrum[:keep]
    return np.fft.irfft(trimmed, new_length) * (new_length / length)


def resample_check(samples: np.ndarray, source_rate: int, target_rate: int = 16000) -> dict:
    """Compare the pipeline's audioop.ratecv against a band-limited reference."""
    import audioop

    pcm = np.clip(samples, -32768, 32767).astype("<i2").tobytes()
    converted, _state = audioop.ratecv(pcm, 2, 1, source_rate, target_rate, None)
    actual = np.frombuffer(converted, dtype="<i2").astype(np.float64)
    reference = fft_resample(samples, source_rate, target_rate)
    length = min(len(actual), len(reference))
    actual, reference = actual[:length], reference[:length]
    signal = float(np.mean(reference ** 2))
    error = float(np.mean((actual - reference) ** 2))
    # A band where the reference holds almost no energy cannot express droop:
    # dividing by that near-zero floor produces meaningless positive ratios.
    # Such bands are reported as null instead of a fabricated number.
    total_reference = band_power(reference, target_rate, 0, target_rate / 2)
    floor = max(total_reference * 1e-6, 1e-9)
    droop = {}
    for low, high in BANDS:
        if high > target_rate / 2:
            continue
        a = band_power(actual, target_rate, low, high)
        b = band_power(reference, target_rate, low, high)
        key = f"{low // 1000}-{high // 1000}k"
        droop[key] = None if b < floor else round(10 * np.log10(max(a, 1e-20) / b), 2)
    return {
        "source_rate": source_rate,
        "target_rate": target_rate,
        "in_band_snr_db": round(10 * np.log10(max(signal, 1e-20) / max(error, 1e-20)), 2),
        "band_droop_db": droop,
    }


def diagnose(report: dict) -> list[str]:
    notes = []
    level = report["level"]
    bands = report["spectrum"]
    if level["clipped_samples"]:
        notes.append(f"削波 {level['clipped_samples']} 个采样（{level['clipped_fraction']:.4%}）")
    if level["peak_dbfs"] < -6:
        notes.append(f"峰值仅 {level['peak_dbfs']} dBFS，浪费 {level['unused_headroom_db']} dB 余量")
    if level["rms_dbfs"] < -24:
        notes.append(f"RMS {level['rms_dbfs']} dBFS，整体偏轻")
    if abs(level["dc_offset"]) > 0.01:
        notes.append(f"直流偏移 {level['dc_offset']:+.3f}，可能带来咔嗒声")
    mid = bands.get("4000-6000k")
    if mid is not None and mid < -30:
        notes.append(f"4-6 kHz 仅 {mid} dB，齿音与存在感不足")
    if not notes:
        notes.append("未发现电平或频谱层面的明显缺陷")
    return notes


def analyse(path: Path) -> dict:
    samples, rate, channels = load_wav(path)
    return {
        "path": str(path),
        "sample_rate": rate,
        "channels": channels,
        "duration_s": round(len(samples) / rate, 2),
        "level": level_stats(samples),
        "spectrum": band_table(samples, rate),
        "rolloff_95_hz": round(rolloff_hz(samples, rate)),
        "_samples": samples,
    }


def compare(report: dict, reference: dict) -> dict:
    deltas = {}
    for key, value in report["spectrum"].items():
        other = reference["spectrum"].get(key)
        if other is not None:
            deltas[key] = round(value - other, 1)
    return {
        "reference": reference["path"],
        "band_delta_db": deltas,
        "peak_delta_db": round(report["level"]["peak_dbfs"] - reference["level"]["peak_dbfs"], 1),
        "rms_delta_db": round(report["level"]["rms_dbfs"] - reference["level"]["rms_dbfs"], 1),
        "rolloff_delta_hz": report["rolloff_95_hz"] - reference["rolloff_95_hz"],
    }


def print_report(report: dict, comparison: dict | None, resampled: dict | None) -> None:
    level = report["level"]
    print(f"\n=== {report['path']}")
    print(f"  {report['sample_rate']} Hz / {report['channels']} ch / {report['duration_s']} s")
    print(
        f"  峰值 {level['peak_dbfs']:>6.1f} dBFS | RMS {level['rms_dbfs']:>6.1f} dBFS"
        f" | 峰值因数 {level['crest_db']:>5.1f} dB | 直流 {level['dc_offset']:+.4f}"
    )
    print("  频段能量（相对全带）: " + "  ".join(f"{k} {v:>6.1f}" for k, v in report["spectrum"].items()))
    print(f"  95% 能量滚降点 {report['rolloff_95_hz']} Hz")
    if comparison:
        print(f"  相对 {Path(comparison['reference']).name}: "
              f"峰值 {comparison['peak_delta_db']:+.1f} dB, RMS {comparison['rms_delta_db']:+.1f} dB")
        print("  频段差: " + "  ".join(f"{k} {v:+.1f}" for k, v in comparison["band_delta_db"].items()))
    if resampled:
        print(f"  重采样检查 ({resampled['source_rate']}→{resampled['target_rate']} Hz): "
              f"带内 SNR {resampled['in_band_snr_db']} dB")
        print("  逐段衰减: " + "  ".join(
            f"{k} {'n/a' if v is None else format(v, '+.2f')}"
            for k, v in resampled["band_droop_db"].items()))
    for note in diagnose(report):
        print(f"  · {note}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline audio-quality report")
    parser.add_argument("wav", nargs="+", type=Path, help="WAV files to analyse")
    parser.add_argument("--reference", type=Path, help="compare every file against this WAV")
    parser.add_argument("--resample-check", action="store_true",
                        help="compare audioop.ratecv against a band-limited reference")
    parser.add_argument("--json", type=Path, help="write the full report as JSON")
    args = parser.parse_args(argv)

    reference = analyse(args.reference) if args.reference else None
    results = []
    for path in args.wav:
        report = analyse(path)
        samples = report.pop("_samples")
        comparison = compare(report, reference) if reference else None
        resampled = None
        if args.resample_check and report["sample_rate"] > 16000:
            resampled = resample_check(samples, report["sample_rate"])
        report["comparison"] = comparison
        report["resample_check"] = resampled
        report["notes"] = diagnose(report)
        results.append(report)
        print_report(report, comparison, resampled)

    if args.json:
        payload = {"files": results}
        if reference:
            reference_copy = {k: v for k, v in reference.items() if k != "_samples"}
            payload["reference"] = reference_copy
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON 报告已写入 {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Contract tests for the offline audio-quality report."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
import pytest

from tools.audio_quality_report import (
    analyse,
    band_table,
    diagnose,
    level_stats,
    resample_check,
    rolloff_hz,
)


def write_wav(path: Path, samples: np.ndarray, rate: int) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.clip(samples, -32768, 32767).astype("<i2").tobytes())
    return path


def sine(frequency: float, rate: int, seconds: float, amplitude: float) -> np.ndarray:
    times = np.arange(int(rate * seconds)) / rate
    return amplitude * 32767 * np.sin(2 * math.pi * frequency * times)


def multitone(frequencies: tuple[float, ...], rate: int, seconds: float = 1.0,
              amplitude: float = 0.3) -> np.ndarray:
    times = np.arange(int(rate * seconds)) / rate
    signal = np.zeros_like(times)
    for frequency in frequencies:
        signal += np.sin(2 * math.pi * frequency * times)
    return amplitude * 32767 * signal / len(frequencies)


class TestLevelStats:
    def test_half_scale_sine_peaks_at_minus_six_dbfs(self):
        stats = level_stats(sine(1000, 16000, 0.5, 0.5))
        assert stats["peak_dbfs"] == pytest.approx(-6.0, abs=0.2)
        # A pure sine has a 3 dB crest factor.
        assert stats["crest_db"] == pytest.approx(3.0, abs=0.2)
        assert stats["clipped_samples"] == 0
        assert stats["unused_headroom_db"] == pytest.approx(6.0, abs=0.2)

    def test_quiet_signal_reports_unused_headroom(self):
        stats = level_stats(sine(1000, 16000, 0.5, 0.1))
        assert stats["peak_dbfs"] < -6
        assert stats["unused_headroom_db"] > 6

    def test_full_scale_square_is_reported_as_clipped(self):
        square = np.sign(sine(200, 16000, 0.5, 1.0)) * 32767
        stats = level_stats(square)
        assert stats["clipped_samples"] > 0
        assert stats["clipped_fraction"] > 0

    def test_dc_offset_is_detected(self):
        samples = sine(1000, 16000, 0.5, 0.2) + 3000
        assert level_stats(samples)["dc_offset"] > 0.05


class TestSpectrum:
    def test_tone_lands_in_its_own_band(self):
        table = band_table(sine(1000, 24000, 1.0, 0.5), 24000)
        assert table["0-1k"] > table["2-4k"] + 40
        assert table["1-2k"] > table["2-4k"] + 20

    def test_rolloff_tracks_bandwidth(self):
        low = rolloff_hz(sine(500, 24000, 1.0, 0.5), 24000)
        high = rolloff_hz(sine(6000, 24000, 1.0, 0.5), 24000)
        assert low < 2000 < high

    def test_bands_above_nyquist_are_omitted(self):
        table = band_table(sine(1000, 16000, 1.0, 0.5), 16000)
        assert "8000-10000k" not in table
        assert "6-8k" in table


class TestResampleCheck:
    def test_in_band_tone_survives_downsampling(self):
        report = resample_check(sine(1000, 24000, 1.0, 0.5), 24000)
        assert report["target_rate"] == 16000
        # Linear interpolation is not ideal, but a 1 kHz tone must survive it.
        assert report["in_band_snr_db"] > 30
        assert report["band_droop_db"]["0-1k"] > -1.0

    def test_droop_increases_with_frequency(self):
        # Band-limited content is what the resample check is designed for:
        # a 7 kHz tone must lose more than a 500 Hz tone.
        droop = resample_check(multitone((500, 7000), 24000), 24000)["band_droop_db"]
        assert droop["6-8k"] < droop["0-1k"] - 0.5
        assert droop["0-1k"] > -0.5

    def test_broadband_input_aliases_back_into_passband(self):
        # White noise carries energy above 8 kHz. Linear interpolation folds it
        # back instead of removing it, so the high band can gain energy rather
        # than droop. The metric must stay honest about that.
        rng = np.random.default_rng(7)
        noise = rng.normal(0, 0.3 * 32767, 24000)
        report = resample_check(noise, 24000)
        assert report["in_band_snr_db"] < 15
        assert report["band_droop_db"]["6-8k"] > 0

    def test_bands_without_reference_energy_are_null(self):
        # A pure 1 kHz tone leaves 6-8 kHz empty; droop there is undefined.
        droop = resample_check(sine(1000, 24000, 1.0, 0.5), 24000)["band_droop_db"]
        assert droop["6-8k"] is None


class TestReport:
    def test_analyse_reports_file_facts(self, tmp_path):
        path = write_wav(tmp_path / "tone.wav", sine(1000, 24000, 0.5, 0.5), 24000)
        report = analyse(path)
        assert report["sample_rate"] == 24000
        assert report["channels"] == 1
        assert report["duration_s"] == pytest.approx(0.5, abs=0.01)
        assert report["rolloff_95_hz"] > 0

    def test_diagnose_flags_quiet_output(self, tmp_path):
        path = write_wav(tmp_path / "quiet.wav", sine(1000, 24000, 0.5, 0.05), 24000)
        report = analyse(path)
        report.pop("_samples")
        notes = diagnose(report)
        assert any("峰值" in note for note in notes)
        assert any("偏轻" in note for note in notes)

    def test_diagnose_accepts_healthy_signal(self, tmp_path):
        path = write_wav(tmp_path / "loud.wav", sine(1000, 24000, 0.5, 0.9), 24000)
        report = analyse(path)
        report.pop("_samples")
        notes = diagnose(report)
        assert notes == ["未发现电平或频谱层面的明显缺陷"]

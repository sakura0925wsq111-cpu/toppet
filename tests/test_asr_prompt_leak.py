"""Regression tests for the hardware ASR path.

The 2026-10-29 device capture produced "语语对话。专有词：Q。" repeated nine
times. That string is the decoder echoing ``initial_prompt``; the same output
is reproduced byte-for-byte by feeding pure noise with the same prompt, and the
same noise returns an empty string without it. These tests pin the fix so the
prompt cannot silently come back.
"""

from __future__ import annotations

import numpy as np
import pytest

from audio.asr.whisper_asr import FasterWhisperEngine


class RecordingModel:
    """Minimal stand-in that records the decoder arguments."""

    def __init__(self, text: str = "你好") -> None:
        self.text = text
        self.calls: list[dict] = []

    def transcribe(self, source, **kwargs):
        self.calls.append(kwargs)

        class Segment:
            def __init__(self, text: str) -> None:
                self.text = text

        return [Segment(self.text)], None


@pytest.fixture()
def engine() -> FasterWhisperEngine:
    instance = FasterWhisperEngine(model_size="base")
    instance._model = RecordingModel()
    return instance


def pcm(seconds: float = 1.0, amplitude: float = 8000) -> bytes:
    samples = (np.sin(np.linspace(0, 400, int(16000 * seconds))) * amplitude).astype("<i2")
    return samples.tobytes()


class TestPromptLeak:
    def test_initial_prompt_is_never_sent(self, engine):
        engine.transcribe_pcm(pcm())
        assert engine._model.calls, "the decoder must have been called"
        for call in engine._model.calls:
            assert "initial_prompt" not in call, (
                "initial_prompt leaks into the transcript when the microphone "
                "delivers no intelligible speech"
            )

    @pytest.mark.parametrize("seconds", [1.0, 3.0])
    def test_clip_keeps_calibrated_decoder_settings(self, engine, seconds):
        engine.transcribe_pcm(pcm(seconds=seconds))
        call = engine._model.calls[-1]
        assert call["beam_size"] == 5
        assert call["vad_filter"] is False
        assert call["condition_on_previous_text"] is False
        assert "initial_prompt" not in call


class TestEmptyInput:
    def test_empty_pcm_is_rejected_before_decoding(self, engine):
        with pytest.raises(ValueError):
            engine.transcribe_pcm(b"")
        assert engine._model.calls == []

    def test_odd_length_pcm_is_rejected(self, engine):
        with pytest.raises(ValueError):
            engine.transcribe_pcm(b"\x00\x01\x02")

    def test_empty_model_output_stays_empty(self):
        instance = FasterWhisperEngine(model_size="base")
        instance._model = RecordingModel(text="")
        assert instance.transcribe_pcm(pcm()) == ""


@pytest.mark.parametrize("seconds, budget", [(1, 32), (10, 160), (13, 384), (30, 384)])
def test_transcription_budget_tracks_clip_duration(engine, seconds, budget):
    engine.transcribe_pcm(pcm(seconds))
    assert engine._model.calls[-1]["max_new_tokens"] == budget

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from host_service.pipeline import HostPipeline, PipelineCancelled
from audio.tts.voxcpm_engine import AudioChunk
from voice_bench.adapters import ContractASR, ContractTTS, VoxCPMBaseline, WhisperBaseline, candidates_for
from voice_bench.contracts import CandidateInfo, ContractPCM
from voice_bench.metrics import character_error, measure_tts, simulated_starvation
from voice_bench.runner import load_manifest, read_asr_pcm, run_suite, summarize

ROOT = Path(__file__).resolve().parents[1]


class StreamingSource:
    engine_name = "contract-stream"
    def __init__(self, chunks=(640, 640, 640, 640)):
        self.chunks = chunks
        self.generated = 0
        self.closed = False
        self.info = CandidateInfo("contract-custom", "tts", "explicit test double")

    def synthesize_stream(self, text, cancel_event=None):
        try:
            for index, size in enumerate(self.chunks):
                self.generated += 1
                yield AudioChunk(bytes([index + 1, 0]) * (size // 2), 16000, 1, 16, index, index == len(self.chunks) - 1)
        finally:
            self.closed = True


def stream_to_sink(tts, prefix=None, *, ready=None, cancel_on_send=False):
    pipeline = HostPipeline(None, None, tts, safe_tts_prefix_bytes=prefix)
    event = threading.Event()
    received, pulls = [], []
    async def run():
        loop = asyncio.get_running_loop()
        async def sink(chunk):
            pulls.append(tts.generated)
            received.append(chunk)
            if cancel_on_send:
                event.set()
        await asyncio.to_thread(pipeline._stream_sentence_to_sink, "合成测试", event, loop, sink,
                                "contract", "contract", [0], [False], time.monotonic(), ready)
    return run, received, pulls


def test_prefix_streams_without_materializing_the_rest_and_preserves_pcm_order():
    tts = StreamingSource()
    run, received, pulls = stream_to_sink(tts, 1280)
    asyncio.run(run())
    assert pulls == [2, 2, 3, 4]
    assert [c.sequence for c in received] == [0, 1, 2, 3]
    assert b"".join(c.pcm for c in received) == b"".join(bytes([i + 1, 0]) * 320 for i in range(4))
    assert received[-1].is_final
    assert tts.closed


def test_default_complete_sentence_preserves_exact_manifest_before_any_pcm():
    tts = StreamingSource((640, 1280, 640))
    manifests = []
    run, received, pulls = stream_to_sink(tts, ready=lambda count: manifests.append((count, tts.generated, len(received))))
    asyncio.run(run())
    assert manifests == [(2560, 3, 0)]
    assert pulls == [3, 3, 3]
    assert len(received) == 3


@pytest.mark.parametrize("prefix", [0, -2, 1, 3, True, 1.5])
def test_prefix_requires_a_valid_pcm_byte_threshold(prefix):
    with pytest.raises(ValueError):
        HostPipeline(None, None, StreamingSource(), safe_tts_prefix_bytes=prefix)


def test_prefix_short_sentence_flushes_at_end_without_waiting_forever():
    tts = StreamingSource((640,))
    run, received, pulls = stream_to_sink(tts, 4096)
    asyncio.run(run())
    assert pulls == [1]
    assert received[0].is_final


def test_cancel_after_first_forward_does_not_pull_a_later_chunk_and_closes_source():
    tts = StreamingSource()
    run, _, _ = stream_to_sink(tts, 640, cancel_on_send=True)
    with pytest.raises(PipelineCancelled):
        asyncio.run(run())
    assert tts.generated == 1
    assert tts.closed


def test_cancellation_during_prefix_collection_forwards_no_old_pcm():
    class CancelDuringPrefix(StreamingSource):
        def synthesize_stream(self, text, cancel_event=None):
            try:
                self.generated = 1
                cancel_event.set()
                yield AudioChunk(bytes(640), 16000, 1, 16, 0, True)
            finally:
                self.closed = True
    tts = CancelDuringPrefix()
    run, received, _ = stream_to_sink(tts, 640)
    with pytest.raises(PipelineCancelled):
        asyncio.run(run())
    assert not received
    assert tts.closed


def test_mid_stream_failure_closes_source_and_is_not_reported_as_completed():
    class Failing(StreamingSource):
        def synthesize_stream(self, text, cancel_event=None):
            try:
                self.generated = 1
                yield AudioChunk(bytes(640), 16000, 1, 16, 0)
                raise RuntimeError("synthetic provider failure")
            finally:
                self.closed = True
    tts = Failing()
    run, received, _ = stream_to_sink(tts, 640)
    with pytest.raises(RuntimeError, match="synthetic"):
        asyncio.run(run())
    assert len(received) == 1
    assert tts.closed


def test_prefix_cannot_claim_full_sentence_length_or_enter_device_event_transport():
    tts = StreamingSource()
    run, _, _ = stream_to_sink(tts, 640, ready=lambda count: None)
    with pytest.raises(ValueError, match="complete-sentence"):
        asyncio.run(run())
    assert tts.generated == 0
    pipeline = HostPipeline(None, None, tts, safe_tts_prefix_bytes=640)
    async def emit(message):
        pytest.fail("device events must not begin")
    with pytest.raises(ValueError, match="PCM-only"):
        asyncio.run(pipeline.process_streamed_audio(bytes(640), session_id="x", device_id="x", emit=emit))


def test_empty_tts_is_a_failure_not_successful_silence():
    run, _, _ = stream_to_sink(StreamingSource(()), 640)
    with pytest.raises(RuntimeError, match="no PCM"):
        asyncio.run(run())


def test_tts_metrics_use_actual_pcm_and_keep_device_and_human_measurements_null():
    tts = StreamingSource((640, 640))
    times = iter([0.0, .1, .5, .6])
    result = measure_tts(tts, "测试", clock=lambda: next(times))
    assert result["first_pcm_ms"] == 100
    assert result["elapsed_ms"] == 600
    assert result["audio_seconds"] == .04
    assert result["total_rtf"] == 15
    assert result["steady_rtf"] == 25
    assert result["first_device_sound_ms"] is None
    assert result["device_underruns"] is None
    assert result["human_similarity"] is None
    assert tts.closed


def test_pcm_sequence_errors_close_the_iterator():
    class Bad(StreamingSource):
        def synthesize_stream(self, text, cancel_event=None):
            try:
                yield AudioChunk(bytes(640), 16000, 1, 16, 4, True)
            finally:
                self.closed = True
    tts = Bad()
    with pytest.raises(ValueError, match="sequence"):
        measure_tts(tts, "测试")
    assert tts.closed


@pytest.mark.parametrize("block", [ContractPCM(b"x", is_final=True),
                                    ContractPCM(bytes(640), sample_rate=48000, is_final=True),
                                    ContractPCM(bytes(640), is_final=False)])
def test_invalid_pcm_or_missing_final_marker_is_not_a_success(block):
    class Invalid:
        def synthesize_stream(self, text, cancel_event=None):
            yield block
    with pytest.raises(ValueError):
        measure_tts(Invalid(), "合成测试")


def test_client_close_measurement_does_not_become_backend_or_hardware_cancel():
    result = measure_tts(ContractTTS(), "测试", cancel_after_chunks=2)
    assert result["status"] == "cancelled"
    assert result["client_close_ms"] is not None
    assert result["backend_cancel_ms"] is None
    assert result["device_cancel_ms"] is None
    assert result["total_rtf"] is None


def test_starvation_simulation_is_separate_from_device_underrun():
    result = simulated_starvation([0, 10, 250], [.1, .1, .1], 100, 250)
    assert result["gaps_ms"] == [50]


def test_cer_counts_substitution_and_empty_reference_false_positives_separately():
    assert character_error("你好，世界！", "你好事件")["cer"] == .5
    assert character_error("", "谢谢观看")["cer"] is None
    assert character_error("", "谢谢观看")["false_positive_chars"] == 4


def test_corpus_cer_is_weighted_not_mean_of_clip_percentages():
    rows = [{"candidate": "x", "task": "asr", "source_type": "real_microphone", "warm_state": "x", "status": "measured", "reference_chars": 10, "errors": 1},
            {"candidate": "x", "task": "asr", "source_type": "real_microphone", "warm_state": "x", "status": "measured", "reference_chars": 1, "errors": 1}]
    assert summarize(rows)[0]["corpus_cer"] == pytest.approx(2 / 11)


def test_cancelled_stream_summary_keeps_client_close_measurement():
    rows = [{"candidate": "x", "task": "tts", "source_type": "synthetic", "warm_state": "x",
             "status": "cancelled", "client_close_ms": 2.0, "total_rtf": None}]
    result = summarize(rows)[0]
    assert result["client_close_ms"]["p50"] == 2
    assert result["total_rtf"]["p50"] is None


def test_asr_summary_does_not_mix_synthetic_and_real_microphone_accuracy():
    rows = [{"candidate": "x", "task": "asr", "source_type": source, "warm_state": "x",
             "status": "measured", "reference_chars": 2, "errors": errors}
            for source, errors in [("synthetic", 0), ("real_microphone", 2)]]
    summaries = {row["source_type"]: row for row in summarize(rows)}
    assert summaries["synthetic"]["corpus_cer"] == 0
    assert summaries["real_microphone"]["corpus_cer"] == 1


def test_no_manifest_or_unapproved_asr_never_loads_a_model(tmp_path):
    class MustNotLoad(ContractASR):
        def check(self):
            pytest.fail("unapproved input must not touch the backend")
    report = run_suite([MustNotLoad()], {"asr": [{"id": "private", "audio": "nonexistent", "expected": "私密", "source": "real_microphone", "approved": False}]}, tmp_path / "out", mode="contract")
    assert report["results"][0]["status"] == "blocked"
    assert "私密" not in json.dumps(report, ensure_ascii=False)


def test_blocked_service_produces_no_zero_latency_or_fake_pass(tmp_path):
    class Missing(ContractTTS):
        def check(self):
            return {"ready": False, "reason": "service_unavailable"}
        def prepare(self):
            pytest.fail("must not start missing services")
    report = run_suite([Missing()], {"tts": [{"id": "case", "text": "合成测试", "source": "synthetic"}]}, tmp_path / "out", mode="contract")
    assert report["summary"][0]["measured"] == 0
    assert report["summary"][0]["first_pcm_ms"]["p50"] is None
    assert report["product_accepted"] is False


def test_blind_review_is_unscored_and_candidate_key_is_separate(tmp_path):
    report = run_suite([ContractTTS()], {"tts": [{"id": "case", "text": "合成测试", "source": "synthetic"}]}, tmp_path / "out", mode="contract", save_audio=True)
    blind = json.loads((tmp_path / "out/blind-review.json").read_text(encoding="utf-8"))
    key = json.loads((tmp_path / "out/review-key-private.json").read_text(encoding="utf-8"))
    assert blind["samples"][0]["similarity"] is None
    assert "candidate" not in blind["samples"][0]
    assert key[0]["candidate"] == "contract-tts"
    assert report["product_accepted"] is False


def test_benchmark_refuses_source_controlled_output_and_existing_directory(tmp_path):
    cases = {"tts": [{"id": "case", "text": "合成测试", "source": "synthetic"}]}
    with pytest.raises(ValueError, match="ignored"):
        run_suite([ContractTTS()], cases, ROOT / "private-voice-result", mode="contract")
    with pytest.raises(FileExistsError):
        run_suite([ContractTTS()], cases, tmp_path, mode="contract")


def test_live_candidates_preserve_voxcpm_settings_and_require_local_cached_asr(tmp_path):
    baseline = VoxCPMBaseline()
    assert baseline.info.parameters["steps"] == 3
    assert baseline.info.parameters["prefix"] == 2
    assert baseline.info.parameters["adaptive"] is False
    assert not baseline.info.identity_attested_by_service
    whisper = WhisperBaseline(tmp_path)
    assert not whisper.check()["ready"]
    with pytest.raises(ValueError, match="not registered"):
        candidates_for("live", "tts", ROOT, names=["contract-tts"])
    with pytest.raises(ValueError, match="loopback"):
        VoxCPMBaseline(api_url="https://paid.example.invalid")


def test_manifest_requires_source_and_wav_format(tmp_path):
    path = tmp_path / "in.json"
    path.write_text(json.dumps({"schema_version": 1, "asr": [{"id": "sample", "audio": "s.wav", "expected": "", "source": "synthetic", "approved": True}]}), encoding="utf-8")
    case = load_manifest(path)["asr"][0]
    with wave.open(str(tmp_path / "s.wav"), "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        output.writeframes(bytes(160))
    with pytest.raises(ValueError, match="16kHz"):
        read_asr_pcm(case)


def test_harness_and_live_engine_imports_do_not_load_qt_recorder_or_gpu():
    code = "import tools.benchmark_voice; from audio.asr.whisper_asr import FasterWhisperEngine; from audio.tts.voxcpm_engine import VoxCPMTTSEngine; import sys; print([n for n in sys.modules if n.startswith(('PyQt6','torch','pyaudio','pygame','faster_whisper'))])"
    process = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert process.stdout.strip() == "[]"


def test_desktop_audio_exports_still_resolve_to_the_existing_classes():
    from audio import TTSManager, ASRManager, VoxCPMTTSEngine
    from audio.tts.tts_manager import TTSManager as ExistingTTSManager
    from audio.asr.asr_manager import ASRManager as ExistingASRManager
    from audio.tts.voxcpm_engine import VoxCPMTTSEngine as ExistingEngine
    assert (TTSManager, ASRManager, VoxCPMTTSEngine) == (ExistingTTSManager, ExistingASRManager, ExistingEngine)

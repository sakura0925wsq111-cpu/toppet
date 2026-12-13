"""Shared records, manifests, privacy defaults and candidate comparisons."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
import random
import re
import subprocess
import time
import uuid
import wave
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .metrics import measure_asr, measure_tts, percentile


def reserve_output(path: Path) -> Path:
    path = path.resolve()
    # Real transcripts and voice samples must never accidentally become source files.
    for parent in (path, *path.parents):
        if (parent / ".git").exists():
            ignored = subprocess.run(["git", "-C", str(parent), "check-ignore", "-q", "--", str(path)], capture_output=True).returncode == 0
            if not ignored:
                raise ValueError("benchmark output inside a Git checkout must be ignored")
            break
    path.mkdir(parents=True, exist_ok=False)
    return path


def load_manifest(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("voice manifest must use schema_version 1")
    result = {"tts": [], "asr": []}
    for task in result:
        rows = raw.get(task, [])
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("manifest entries must be lists with at most 100 cases")
        ids = set()
        for row in rows:
            if not isinstance(row, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(row.get("id", ""))) or row["id"] in ids:
                raise ValueError("case IDs must be unique safe ASCII identifiers")
            ids.add(row["id"])
            entry = dict(row)
            if task == "tts":
                if not isinstance(row.get("text"), str) or not row["text"].strip() or len(row["text"]) > 400:
                    raise ValueError("TTS cases require 1-400 text characters")
                entry["source"] = row.get("source", "unreported_script")
            else:
                if not isinstance(row.get("expected"), str) or len(row["expected"]) > 4000:
                    raise ValueError("ASR cases require an expected transcript (empty for silence)")
                if row.get("source") not in {"synthetic", "injected_pcm", "real_microphone"}:
                    raise ValueError("ASR source must distinguish synthetic/injected PCM/real microphone")
                if not isinstance(row.get("audio"), str) or not row["audio"]:
                    raise ValueError("ASR case requires a local WAV path")
                entry["audio"] = str((path.parent / row["audio"]).resolve())
            result[task].append(entry)
    return result


def read_asr_pcm(case):
    if case.get("approved") is not True:
        raise PermissionError("asr_case_requires_explicit_approval")
    if "pcm" in case:  # only the explicit contract fixture uses in-memory data
        return case["pcm"]
    with wave.open(case["audio"], "rb") as handle:
        if (handle.getframerate(), handle.getnchannels(), handle.getsampwidth(), handle.getcomptype()) != (16000, 1, 2, "NONE"):
            raise ValueError("ASR WAV must be uncompressed 16kHz mono signed 16-bit")
        if not 0 < handle.getnframes() <= 16000 * 30:
            raise ValueError("ASR test clips must be between 0 and 30 seconds")
        expected_bytes = handle.getnframes() * 2
        pcm = handle.readframes(handle.getnframes())
        if len(pcm) != expected_bytes:
            raise ValueError("truncated ASR WAV")
        return pcm


def summarize(results):
    groups = {}
    for row in results:
        key = (row["candidate"], row["task"], row["source_type"], row["warm_state"])
        groups.setdefault(key, []).append(row)
    summaries = []
    for (candidate, task, source, warm), rows in groups.items():
        measured = [r for r in rows if r["status"] == "measured"]
        summary = {"candidate": candidate, "task": task, "source_type": source,
                   "warm_state": warm, "attempts": len(rows), "measured": len(measured),
                   "blocked": sum(r["status"] == "blocked" for r in rows),
                   "errors": sum(r["status"] == "error" for r in rows),
                   "cancelled": sum(r["status"] == "cancelled" for r in rows)}
        for metric in ("first_pcm_ms", "latency_ms", "total_rtf", "steady_rtf", "client_close_ms"):
            metric_rows = [r for r in rows if r["status"] == "cancelled"] if metric == "client_close_ms" else measured
            values = [r[metric] for r in metric_rows if r.get(metric) is not None]
            summary[metric] = {"p50": percentile(values, .5), "p95": percentile(values, .95)}
        if task == "asr":
            chars = sum(r.get("reference_chars", 0) for r in measured)
            errors = sum(r.get("errors", 0) for r in measured if r.get("reference_chars", 0))
            summary.update(reference_chars=chars, corpus_cer=errors / chars if chars else None,
                           silence_false_positive_chars=sum(r.get("false_positive_chars") or 0 for r in measured))
        summaries.append(summary)
    return summaries


def environment():
    versions = {}
    for package in ("faster-whisper", "ctranslate2", "requests", "numpy"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = "not_installed"
    return {"python": platform.python_version(), "system": platform.system(),
            "machine": platform.machine(), "processor": platform.processor(), "packages": versions}


def run_suite(candidates, cases, output, *, mode, repeats=1, warmups=0,
              save_audio=False, include_transcripts=False, prebuffer_ms=160,
              cancel_after_chunks=None):
    if mode not in {"contract", "live"} or not 1 <= repeats <= 10 or not 0 <= warmups <= 3:
        raise ValueError("invalid benchmark mode, repeat count, or warmup count")
    if not 0 <= prebuffer_ms <= 8192 or (cancel_after_chunks is not None and cancel_after_chunks <= 0):
        raise ValueError("invalid prebuffer or cancellation threshold")
    output = reserve_output(output)
    report = {"schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
              "mode": mode, "evidence": "scripted_contract_only" if mode == "contract" else "local_engine_client_measurements",
              "environment": environment(), "candidates": [asdict(c.info) for c in candidates],
              "settings": {"repeats": repeats, "warmups": warmups, "save_audio": save_audio,
                           "include_transcripts": include_transcripts, "prebuffer_ms": prebuffer_ms,
                           "cancel_after_chunks": cancel_after_chunks},
              "preflight": [], "results": [], "human_review": "not_run", "device_acceptance": "not_run",
              "product_accepted": False}
    blind, key = [], []

    def persist():
        report["summary"] = summarize(report["results"])
        temporary = output / "report.tmp"
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(output / "report.json")

    persist()
    for candidate in candidates:
        task = candidate.info.task
        candidate_cases = cases.get(task, [])
        warm_state = "after_client_warmup" if warmups else "uncontrolled_no_warmup"
        def base(case):
            return {"candidate": candidate.info.id, "task": task, "case_id": case["id"],
                    "source_type": case.get("source", "unknown"), "warm_state": warm_state}
        if not candidate_cases:
            report["results"].append({**base({"id": "no_inputs"}), "status": "blocked", "reason": "approved_input_manifest_required"})
            persist()
            continue
        valid = []
        for case in candidate_cases:
            try:
                if task == "asr":
                    case = {**case, "pcm": read_asr_pcm(case)}
                valid.append(case)
            except Exception as exc:
                report["results"].append({**base(case), "status": "blocked" if isinstance(exc, PermissionError) else "error",
                                           "reason": "asr_input_not_approved_or_inaccessible" if isinstance(exc, PermissionError) else "invalid_input",
                                           "error_type": type(exc).__name__})
        if not valid:
            persist()
            continue
        try:
            check = candidate.check()
            report["preflight"].append({"candidate": candidate.info.id, **check})
            if not check["ready"]:
                for case in valid:
                    report["results"].append({**base(case), "status": "blocked", "reason": check.get("reason", "candidate_unavailable")})
                persist()
                continue
            preparation = time.perf_counter()
            candidate.prepare()
            report["preflight"][-1]["prepare_ms"] = round((time.perf_counter() - preparation) * 1000, 3)
            for _ in range(warmups):
                if task == "tts":
                    measure_tts(candidate, valid[0]["text"])
                else:
                    measure_asr(candidate, valid[0]["pcm"], valid[0]["expected"])
        except Exception as exc:
            for case in valid:
                report["results"].append({**base(case), "status": "error", "reason": "prepare_or_warmup_failed", "error_type": type(exc).__name__})
            persist()
            continue
        for case in valid:
            for repeat in range(repeats):
                row = {**base(case), "repeat": repeat + 1}
                sample_id = uuid.uuid4().hex
                audio_path = None
                if task == "tts" and save_audio:
                    (output / "audio").mkdir(exist_ok=True)
                    audio_path = output / "audio" / (sample_id + ".wav")
                try:
                    if task == "tts":
                        row.update(input_sha256=hashlib.sha256(case["text"].encode()).hexdigest(), text_chars=len(case["text"]))
                        row.update(measure_tts(candidate, case["text"], audio_path=audio_path,
                                               prebuffer_ms=prebuffer_ms, cancel_after_chunks=cancel_after_chunks))
                        if audio_path:
                            row["audio_file"] = f"audio/{sample_id}.wav"
                            if row["status"] == "measured":
                                blind.append({"sample_id": sample_id, "audio": row["audio_file"],
                                              "similarity": None, "naturalness": None,
                                              "pronunciation": None, "comments": ""})
                                key.append({"sample_id": sample_id, "candidate": candidate.info.id,
                                            "case_id": case["id"], "repeat": repeat + 1})
                    else:
                        row.update(measure_asr(candidate, case["pcm"], case["expected"],
                                               include_transcripts=include_transcripts))
                        row["conditions"] = case.get("conditions", {})
                except Exception as exc:
                    row.update(status="error", reason="measurement_failed", error_type=type(exc).__name__)
                    if audio_path and audio_path.exists():
                        audio_path.rename(audio_path.with_suffix(".partial.wav"))
                report["results"].append(row)
                persist()
    random.SystemRandom().shuffle(blind)
    (output / "blind-review.json").write_text(json.dumps({"status": "not_reviewed", "mode": mode, "samples": blind}, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "review-key-private.json").write_text(json.dumps(key, ensure_ascii=False, indent=2), encoding="utf-8")
    persist()
    return report

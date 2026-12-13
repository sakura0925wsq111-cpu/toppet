"""Unified local ASR/TTS benchmark. Defaults to explicitly scripted contract mode."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from voice_bench.adapters import candidates_for
from voice_bench.runner import load_manifest, run_suite


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("contract", "live"), default="contract")
    parser.add_argument("--task", choices=("tts", "asr", "both"), default="both")
    parser.add_argument("--candidates", nargs="+")
    parser.add_argument("--manifest", type=Path, help="approved ASR WAVs and/or TTS scripts")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--warmups", type=int, default=0)
    parser.add_argument("--simulate-prebuffer-ms", type=int, default=160)
    parser.add_argument("--cancel-after-chunks", type=int)
    parser.add_argument("--save-audio", action="store_true", help="explicitly save voice samples for later blind review")
    parser.add_argument("--include-transcripts", action="store_true", help="explicitly retain private ASR text in the report")
    parser.add_argument("--tts-url", default="http://127.0.0.1:9890")
    parser.add_argument("--model-version", default="unreported", help="operator-supplied version, not attested by the service")
    parser.add_argument("--reference-audio", type=Path, help="fingerprint only; never changes service voice or uploads this file")
    parser.add_argument("--doctor", action="store_true", help="inspect readiness without loading a model or starting any service")
    args = parser.parse_args(argv)
    if not 1 <= args.repeats <= 10 or not 0 <= args.warmups <= 3:
        parser.error("repeats must be 1-10 and warmups 0-3")
    try:
        fingerprint = hashlib.sha256(args.reference_audio.read_bytes()).hexdigest() if args.reference_audio else None
        candidates = candidates_for(args.mode, args.task, ROOT, names=args.candidates,
                                     api_url=args.tts_url, model_version=args.model_version,
                                     reference_fingerprint=fingerprint)
        if args.doctor:
            checks = [{"candidate": c.info.id, **c.check()} for c in candidates]
            print(json.dumps({"mode": args.mode, "checks": checks, "models_started": False,
                              "device_test": "not_run", "human_review": "not_run"}, ensure_ascii=False))
            return 0 if all(c["ready"] for c in checks) else 2
        cases = load_manifest(args.manifest or ROOT / "config/voice-benchmark-manifest.json")
        if args.mode == "contract":
            cases["asr"] = [{"id": "scripted_asr", "pcm": bytes(6400), "expected": "合成测试",
                              "source": "synthetic", "approved": True}]
        base = Path(os.getenv("LOCALAPPDATA", str(Path.home() / ".local/share"))) / "TopPet/v2/voice-bench"
        output = args.output_dir or base / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        report = run_suite(candidates, cases, output, mode=args.mode,
                           repeats=args.repeats, warmups=args.warmups,
                           save_audio=args.save_audio, include_transcripts=args.include_transcripts,
                           prebuffer_ms=args.simulate_prebuffer_ms,
                           cancel_after_chunks=args.cancel_after_chunks)
        print(json.dumps({"report": str((output / "report.json").resolve()), "mode": args.mode,
                          "summary": report["summary"], "human_review": "not_run",
                          "device_acceptance": "not_run", "product_accepted": False}, ensure_ascii=False))
        return 0 if report["results"] and all(r["status"] in {"measured", "cancelled"} for r in report["results"]) else 2
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "not_run", "error_type": type(exc).__name__,
                          "reason": "invalid_local_configuration_or_output", "product_accepted": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

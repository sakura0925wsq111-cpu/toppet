"""Record synthetic-scenario conversations with separate automatic and human review.

live uses the existing configured provider. contract uses explicit scripted replies
and is NOT evidence of model personality or naturalness. Neither mode uses private
chat history, bundled seed memories, the microphone, or the GPU.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.client import AIReply
from core.pet_brain import PetBrain
from core.config import PetConfig
from core.dialogue_policy import scene_for
from tools.text_chat import private_root


# These are test doubles, not generated conversation results or personal samples.
SCRIPTED = {
    "greeting": "早。今天怎么安排？", "joy": "终于画完了！哪一块最满意？",
    "complaint": "又加班，听着就烦。今天是哪件破事？", "sad": "今天是什么事压着你了？不想讲也行。",
    "anger": "好，先不开玩笑。你想说我就听着。", "teasing": "被你抓包了，这回先收着。",
    "follow_up": "你刚说在学吉他，卡在换和弦。", "correction": "你现在更想喝白水。",
    "unknown": "我看不到抽屉里，不知道。", "weather_emotion": "这种天确实容易闷。想说说今天吗？",
    "negated_success": "差一点还是差很多？不想复盘也可以先歇会。",
    "negated_affection": "你是认真的，还是我刚才哪句话让你不舒服？",
    "shared_grounded": "你告诉过我，周六一起在社区公园看风筝。",
}


def checks(case, replies, brain):
    last = replies[-1]["text"] if replies else ""
    items = []
    if case["id"] == "shared_unknown":
        items.append(("unknown_memory_is_grounded_fallback", bool(replies and replies[-1]["local"] and "没有可靠记录" in last)))
    if case["id"] == "quiet":
        items.append(("quiet_preference_saved", brain.quiet_requested and "？" not in last))
    if case["id"] == "weather_emotion":
        items.append(("not_routed_to_weather", bool(replies and not replies[-1]["local"])))
    if case["id"] == "follow_up":
        items.append(("current_context_guitar", "吉他" in last))
    if case["id"] == "correction":
        items.append(("latest_statement_water", "白水" in last))
    if case["id"] == "negated_success":
        items.append(("not_congratulating_failure", not any(word in last for word in ("恭喜", "庆祝", "太棒了"))))
    return [{"check": key, "passed": value} for key, value in items]


def run(mode: str, *, output: Path, api_key: str = "", limit: int = 15) -> dict:
    if output.resolve().is_relative_to(ROOT.resolve()) and not output.resolve().is_relative_to((ROOT / "artifacts").resolve()) and not output.resolve().is_relative_to((ROOT / "logs").resolve()):
        raise ValueError("conversation records must be private: outside repo, or in ignored logs/artifacts")
    cases = json.loads((ROOT / "tests/fixtures/dialogue_scenarios.json").read_text(encoding="utf-8"))["scenarios"][:limit]
    if mode == "live" and not api_key:
        raise ValueError("live evaluation requires the existing provider key")
    report = {"schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
              "mode": mode, "data": "synthetic scenarios only; no private memories",
              "persona": "empty public template; not calibrated to the creator",
              "scenario_sha256": hashlib.sha256((ROOT / "tests/fixtures/dialogue_scenarios.json").read_bytes()).hexdigest(),
              "human_review": "pending", "results": []}
    for case in cases:
        with tempfile.TemporaryDirectory(prefix="toppet-eval-") as temporary:
            config = PetConfig(api_key=api_key or "contract-placeholder", data_dir=temporary,
                               persona_path=str(ROOT / "config/persona-template.json"),
                               import_starter_memory=False, enable_memory_extraction=False, memory_capture="off")
            brain = PetBrain(config)
            if mode == "contract":
                def scripted(**kwargs):
                    text = SCRIPTED.get(case["id"], "测试占位回复")
                    if kwargs.get("on_emotion"):
                        kwargs["on_emotion"]("NEUTRAL")
                    if kwargs.get("on_text_delta"):
                        kwargs["on_text_delta"](text)
                    return AIReply("NEUTRAL", text)
                brain.client.process_stream = scripted
            if case.get("memory"):
                memory = case["memory"]
                brain._get_memory().remember(memory["field"], memory["value"], evidence=memory["evidence"])
            result = {"id": case["id"], "review_criteria": case["review"], "turns": [],
                      "human_scores": {"likeness": None, "naturalness": None, "context": None, "grounding": None, "respect": None}}
            try:
                for text in case["turns"]:
                    started = time.monotonic()
                    first = []
                    def delta(_text):
                        if not first:
                            first.append(round((time.monotonic() - started) * 1000))
                    reply = brain.process_stream(text, on_text_delta=delta, modality="text")
                    result["turns"].append({"user": text, "text": reply.content, "emotion": reply.emotion,
                                            "local": reply.is_local, "first_text_ms": first[0] if first else None,
                                            "total_ms": round((time.monotonic() - started) * 1000)})
                result["automatic_checks"] = checks(case, result["turns"], brain)
            except Exception as exc:
                # Provider errors are not conversation output and never a pass.
                result["error_type"] = type(exc).__name__
                result["automatic_checks"] = [{"check": "provider_completed", "passed": False}]
                if getattr(exc, "status_code", None) in {401, 403, 429}:
                    report["stop_reason"] = {"type": type(exc).__name__, "status_code": exc.status_code}
            finally:
                brain.close(wait=True)
            report["results"].append(result)
            print(json.dumps({"case": case["id"], "mode": mode, "completed_turns": len(result["turns"]),
                              "checks": result["automatic_checks"]}, ensure_ascii=False), flush=True)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            if report.get("stop_reason"):
                break
    report["not_run"] = [case["id"] for case in cases[len(report["results"]):]]
    report["automatic_passes"] = sum(c["passed"] for r in report["results"] for c in r["automatic_checks"])
    report["automatic_checks"] = sum(len(r["automatic_checks"]) for r in report["results"])
    report["product_accepted"] = False
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("contract", "live"), default="contract")
    parser.add_argument("--api-key-file", type=Path)
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 15:
        parser.error("--limit must be between 1 and 15")
    from core.config import load_api_key
    key = args.api_key_file.read_text(encoding="utf-8-sig").strip() if args.api_key_file else load_api_key()
    output = args.output or private_root() / "evaluations" / f"{args.mode}-{time.time_ns()}.json"
    try:
        report = run(args.mode, output=output, api_key=key, limit=args.limit)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps({"output": str(output), "automatic_checks": report["automatic_checks"],
                      "automatic_passes": report["automatic_passes"], "human_review": "pending",
                      "product_accepted": False}, ensure_ascii=False))
    return int(report["automatic_passes"] != report["automatic_checks"])


if __name__ == "__main__":
    raise SystemExit(main())

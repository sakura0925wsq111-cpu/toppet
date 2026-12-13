"""Validate selected real chat examples and save a private profile + style statistics."""
from __future__ import annotations
import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.persona import PersonaProfile
from tools.text_chat import private_root


def import_profile(source: Path, destination: Path) -> dict:
    resolved = destination.resolve()
    if any((parent / ".git").exists() for parent in (resolved.parent, *resolved.parents)):
        raise ValueError("private persona output must be outside the repository")
    if destination.exists():
        raise ValueError("destination already exists; choose a new private profile path")
    profile = PersonaProfile.load(source)
    raw = json.loads(source.read_text(encoding="utf-8-sig"))
    # Persist the validated source, not derived personality guesses.
    raw["observed_statistics"] = profile.statistics
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as handle:
        json.dump(raw, handle, ensure_ascii=False, indent=2)
    return profile.statistics


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, default=private_root() / "persona.json")
    args = parser.parse_args(argv)
    try:
        stats = import_profile(args.source, args.output)
        print(json.dumps({"output": str(args.output), "observed_statistics": stats,
                          "status": "资料已校验；是否像本人仍需真人评审"}, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        print(f"未导入：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

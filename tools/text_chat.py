"""Text-only TopPet: no audio, Qt, GPU, or ESP32 imports.

Private data defaults to LOCALAPPDATA/TopPet/v2, outside the checkout.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.config import PetConfig
from core.pet_brain import PetBrain


def private_root() -> Path:
    return Path(os.getenv("LOCALAPPDATA", str(Path.home() / ".local/share"))) / "TopPet" / "v2"


def make_config(args) -> PetConfig:
    key = Path(args.api_key_file).read_text(encoding="utf-8-sig").strip() if args.api_key_file else ""
    return PetConfig(api_key=key, data_dir=str(args.data_dir),
                     persona_path=str(args.persona), import_starter_memory=False,
                     memory_capture=args.memory_capture,
                     enable_memory_extraction=args.memory_capture != "off")


def command(brain: PetBrain, text: str) -> str | None:
    if text in {"/memory", "/memory sensitive"}:
        reveal = text.endswith(" sensitive")
        return json.dumps([{"id": item.id, "field": item.memory_key,
                            "value": item.value if reveal or not item.sensitive else "[敏感内容已隐藏]",
                            "source": item.source_turn_id, "sensitive": item.sensitive}
                           for item in brain._get_memory().list_items()], ensure_ascii=False, indent=2)
    if text.startswith("/remember "):
        data = json.loads(text.partition(" ")[2])
        ident = brain._get_memory().remember(data["field"], data["value"], evidence=data["evidence"], sensitive=data.get("sensitive") is True)
        return f"已保存，条目 ID：{ident}。"
    if text.startswith("/correct "):
        data = json.loads(text.partition(" ")[2])
        ident = brain.correct_memory_item(int(data["id"]), data["value"], evidence=data["evidence"])
        return f"已纠正，当前条目 ID：{ident}。"
    if text.startswith("/forget "):
        return "已删除该条目并清空临时上下文。" if brain.forget_memory_item(int(text.partition(" ")[2])) else "该范围内没有这个条目。"
    if text == "/history clear":
        brain.clear_memory()
        return "临时对话已清空。"
    if text == "/quiet":
        return brain.process("先安静一下").content
    if text == "/resume":
        return brain.process("可以说话了").content
    if text.startswith("/"):
        return "命令：/memory、/memory sensitive、/remember JSON、/correct JSON、/forget ID、/history clear、/quiet、/resume、/quit"
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--persona", type=Path, default=ROOT / "config/persona-template.json")
    parser.add_argument("--data-dir", type=Path, default=private_root())
    parser.add_argument("--api-key-file", type=Path, help="read an existing key without copying it into this worktree")
    parser.add_argument("--memory-capture", choices=("off", "explicit", "selective"), default="off")
    parser.add_argument("--prompt", help="one turn or a local command, then exit")
    args = parser.parse_args(argv)
    brain = PetBrain(make_config(args))
    try:
        if not args.prompt:
            print("TopPet 文本入口。默认不提取长期记忆；/memory 查看，/quit 退出。")
        while True:
            text = args.prompt if args.prompt is not None else input("你：").strip()
            if text == "/quit":
                break
            handled = command(brain, text)
            if handled is not None:
                print(handled)
            elif text:
                if not brain.can_chat():
                    print("尚未配置现有聊天服务密钥；本地记忆和安静命令可用。", file=sys.stderr)
                    return 2
                brain.process_stream(text, on_text_delta=lambda delta: print(delta, end="", flush=True), modality="text")
                print()
            if args.prompt is not None:
                break
        return 0
    except (ValueError, KeyError, OSError) as exc:
        print(f"未执行：{exc}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        return 0
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        print(f"聊天服务暂不可用（{status or type(exc).__name__}），请由制作者检查服务配置。", file=sys.stderr)
        return 3
    finally:
        brain.close(wait=True)


if __name__ == "__main__":
    raise SystemExit(main())

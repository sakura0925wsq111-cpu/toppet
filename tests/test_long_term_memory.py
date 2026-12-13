from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.long_term_memory import LongTermMemory


class _ExtractionClient:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls: list[tuple[list[dict], dict]] = []

    def chat_simple(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return json.dumps(self.payload, ensure_ascii=False)


class LongTermMemoryP0P1Tests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)
        self.database_path = self.root / "memory.db"

    def tearDown(self):
        self._temporary.cleanup()

    def _write_memory(self, character_id: str, data: dict) -> Path:
        path = self.root / f"memory_{character_id}.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def _memory(self, character_id: str = "personal") -> LongTermMemory:
        return LongTermMemory(
            file_path=str(self.root / f"memory_{character_id}.json"),
            database_path=str(self.database_path),
            character_id=character_id,
        )

    @staticmethod
    def _client(operation: dict) -> _ExtractionClient:
        return _ExtractionClient({"operations": [operation]})

    def test_collection_continues_after_legacy_round_ten(self):
        self._write_memory("personal", {"collection_round": 10})
        memory = self._memory()
        client = self._client({
            "op": "upsert",
            "field": "hobbies",
            "value": "画画",
            "confidence": 0.98,
            "evidence": "我喜欢画画",
        })

        memory.extract_from_conversation("我喜欢画画", "太好了", client)

        self.assertEqual(memory.memory.collection_round, 11)
        self.assertEqual(memory.memory.hobbies, ["画画"])

    def test_greetings_time_and_weather_do_not_create_extraction_jobs(self):
        memory = self._memory()

        for text in ("你好", "现在几点了", "今天上海天气怎么样"):
            self.assertIsNone(memory.enqueue_conversation(text))
        self.assertEqual(memory.pending_turn_ids(), [])

    def test_scalar_correction_supersedes_old_value_and_keeps_audit(self):
        self._write_memory("personal", {"real_name": "旧名字"})
        memory = self._memory()
        client = self._client({
            "op": "upsert",
            "field": "real_name",
            "value": "新名字",
            "confidence": 0.99,
            "evidence": "我现在叫新名字",
        })

        memory.extract_from_conversation("我现在叫新名字", "知道了", client)

        self.assertEqual(memory.memory.real_name, "新名字")
        active_names = [
            item for item in memory.get_active_items()
            if item.memory_key == "real_name"
        ]
        self.assertEqual([item.value for item in active_names], ["新名字"])
        self.assertIn("supersede", {row["action"] for row in memory.get_audit_log()})
        snapshot = json.loads(Path(memory.file_path).read_text(encoding="utf-8"))
        self.assertEqual(snapshot["real_name"], "新名字")

    def test_preference_correction_removes_opposite_active_value(self):
        memory = self._memory()
        memory._merge_updates({"favorite_foods": ["奶茶"]})
        client = self._client({
            "op": "upsert",
            "field": "dislike_foods",
            "value": "奶茶",
            "confidence": 0.99,
            "evidence": "我现在不喝奶茶了",
        })

        memory.extract_from_conversation("我现在不喝奶茶了", "好", client)

        self.assertEqual(memory.memory.favorite_foods, [])
        self.assertEqual(memory.memory.dislike_foods, ["奶茶"])

    def test_retract_forgets_a_field(self):
        memory = self._memory()
        memory._merge_updates({"birthday": "01-05"})
        client = self._client({
            "op": "retract",
            "field": "birthday",
            "value": None,
            "confidence": 0.99,
            "evidence": "忘掉我的生日",
        })

        memory.extract_from_conversation("忘掉我的生日", "好", client)

        self.assertEqual(memory.memory.birthday, "")
        self.assertIn("retract", {row["action"] for row in memory.get_audit_log()})

    def test_ai_reply_and_non_exact_evidence_cannot_create_memory(self):
        memory = self._memory()
        client = self._client({
            "op": "upsert",
            "field": "nickname",
            "value": "小可爱",
            "confidence": 0.99,
            "evidence": "以后叫你小可爱",
        })

        memory.extract_from_conversation(
            "记住我喜欢散步",
            "以后叫你小可爱",
            client,
        )

        self.assertEqual(memory.memory.nickname, "")
        extraction_prompt = client.calls[0][0][1]["content"]
        self.assertNotIn("以后叫你小可爱", extraction_prompt)

    def test_low_confidence_and_unknown_fields_are_rejected(self):
        memory = self._memory()
        client = _ExtractionClient({
            "operations": [
                {
                    "op": "upsert",
                    "field": "hobbies",
                    "value": "跑步",
                    "confidence": 0.4,
                    "evidence": "我喜欢跑步",
                },
                {
                    "op": "upsert",
                    "field": "home_address",
                    "value": "某地址",
                    "confidence": 0.99,
                    "evidence": "我喜欢跑步",
                },
            ]
        })

        memory.extract_from_conversation("我喜欢跑步", "好", client)

        self.assertFalse(memory.has_memory())

    def test_recent_events_are_rendered_newest_first(self):
        memory = self._memory()
        memory._merge_updates({
            "recent_events": [
                {"date": "2026-08-01", "summary": "较早事件"},
                {"date": "2026-08-26", "summary": "最新事件"},
                "旧格式事件",
            ]
        })

        prompt = memory.get_prompt_text()

        self.assertLess(prompt.index("最新事件"), prompt.index("较早事件"))

    def test_json_migration_is_idempotent_and_scopes_relationship_memory(self):
        self._write_memory("personal", {
            "nickname": "呆呆",
            "inside_jokes": ["专属暗号"],
        })
        personal = self._memory("personal")
        active_count = len(personal.get_active_items())

        self._write_memory("shinchan", {"nickname": "姐姐"})
        with self.assertLogs("core.long_term_memory", level="WARNING") as captured:
            shinchan = self._memory("shinchan")
        self.assertTrue(any("conflicting legacy" in line for line in captured.output))
        self.assertEqual(shinchan.memory.nickname, "呆呆")
        self.assertEqual(shinchan.memory.inside_jokes, [])
        self.assertNotIn("专属暗号", shinchan.get_prompt_text("还记得我们的暗号吗"))
        self.assertIn("专属暗号", personal.get_prompt_text("还记得我们的暗号吗"))

        reloaded = self._memory("personal")
        self.assertEqual(len(reloaded.get_active_items()), active_count)

    def test_query_retrieval_keeps_relevant_type_and_omits_unrelated_memory(self):
        memory = self._memory()
        memory._merge_updates({
            "favorite_foods": ["无糖乌龙茶"],
            "hobbies": ["画水彩画"],
        })

        prompt = memory.get_prompt_text("下午喝什么比较好")

        self.assertIn("无糖乌龙茶", prompt)
        self.assertNotIn("画水彩画", prompt)
        self.assertTrue(memory.store.fts_enabled)
        self.assertTrue(memory.store.fts_ids("无糖乌龙茶"))

    def test_pending_turn_survives_reopen_and_is_then_processed(self):
        memory = self._memory()
        turn_id = memory.enqueue_conversation("我喜欢散步", "AI回复不保存")
        self.assertIsNotNone(turn_id)

        reopened = self._memory()
        self.assertIn(turn_id, reopened.pending_turn_ids())
        client = self._client({
            "op": "upsert",
            "field": "hobbies",
            "value": "散步",
            "confidence": 0.98,
            "evidence": "我喜欢散步",
        })
        reopened.process_pending_extraction(turn_id, client)

        self.assertNotIn(turn_id, reopened.pending_turn_ids())
        self.assertEqual(reopened.memory.hobbies, ["散步"])

    def test_failed_extraction_remains_pending_for_next_start(self):
        memory = self._memory()
        turn_id = memory.enqueue_conversation("我喜欢游泳")

        class FailingClient:
            def chat_simple(self, _messages, **_kwargs):
                raise RuntimeError("network unavailable")

        with self.assertRaisesRegex(RuntimeError, "network unavailable"):
            memory.process_pending_extraction(turn_id, FailingClient())

        self.assertIn(turn_id, memory.pending_turn_ids())

    def test_invalid_legacy_types_are_ignored_without_crashing(self):
        self._write_memory("personal", {
            "nickname": ["错误类型"],
            "favorite_foods": "不是列表",
            "recent_events": [{"date": 123}, None],
            "collection_round": "10",
        })

        memory = self._memory()

        self.assertFalse(memory.has_memory())
        self.assertEqual(memory.memory.collection_round, 0)

    def test_clear_does_not_reseed_until_restore_is_requested(self):
        starter = self.root / "starter_memory.json"
        starter.write_text(
            json.dumps({"nickname": "初始称呼"}, ensure_ascii=False),
            encoding="utf-8",
        )
        runtime = self.root / "memory_personal.json"
        memory = LongTermMemory(
            file_path=str(runtime),
            starter_memory_path=str(starter),
            database_path=str(self.database_path),
            character_id="personal",
        )
        self.assertEqual(memory.memory.nickname, "初始称呼")

        memory.clear()
        reopened = LongTermMemory(
            file_path=str(runtime),
            starter_memory_path=str(starter),
            database_path=str(self.database_path),
            character_id="personal",
        )
        self.assertEqual(reopened.memory.nickname, "")

        reopened.clear(restore_starter=True)
        self.assertEqual(reopened.memory.nickname, "初始称呼")


if __name__ == "__main__":
    unittest.main()

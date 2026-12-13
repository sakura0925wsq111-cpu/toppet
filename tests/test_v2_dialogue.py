from __future__ import annotations
import json
import random
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from core.client import AIClient, AIReply, StreamCancelled
from core.config import PetConfig
from core.conversation import ConversationHistory
from core.dialogue_policy import is_weather_request, is_time_request, scene_for
from core.long_term_memory import LongTermMemory
from core.persona import PersonaProfile
from core.pet_brain import PetBrain
from systems.emotion_resolver import EmotionResolver
from tools.text_chat import command
from tools.import_persona import import_profile

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def brain(tmp_path):
    value = PetBrain(PetConfig(api_key="test-key", data_dir=str(tmp_path),
                              import_starter_memory=False, enable_memory_extraction=False,
                              persona_path=str(ROOT / "config/persona-template.json")))
    yield value
    value.close(wait=True)


@pytest.mark.parametrize("text", ["下雨让我心情很差，安慰我一下", "你喜欢什么天气", "心里像在下雨", "不管现在几点了，我都睡不着"])
def test_emotional_weather_and_time_mentions_remain_dialogue(text):
    assert not is_weather_request(text)
    assert not is_time_request(text)


@pytest.mark.parametrize("text", ["今天天气怎么样", "上海天气", "明天北京会下雨吗", "帮我查一下上海天气"])
def test_direct_weather_requests_still_work(text):
    assert is_weather_request(text)


@pytest.mark.parametrize("text", ["现在几点了", "今天星期几", "几号"])
def test_direct_time_requests_still_work(text):
    assert is_time_request(text)


@pytest.mark.parametrize("text", ["没有通过", "我不喜欢你"])
def test_negation_cannot_be_celebration_or_affection(text):
    resolver = EmotionResolver(random.Random(0))
    resolver.observe_user_input(text, datetime(2026, 10, 22, 14))
    decision = resolver.resolve(text, "我认真听你说。", "SAD", datetime(2026, 10, 22, 14))
    assert decision.emotion == "SAD"
    assert resolver.praise_streak == 0


def test_scenarios_cover_required_product_cases():
    cases = json.loads((ROOT / "tests/fixtures/dialogue_scenarios.json").read_text(encoding="utf-8"))["scenarios"]
    for case in cases:
        # Scene assertions target a useful response policy, not literal output.
        first_scene = scene_for(case["turns"][0]).name
        if case["id"] not in {"correction", "follow_up"}:
            assert first_scene == case["scene"], case["id"]
    assert len(cases) >= 15


def test_persona_requires_selected_examples_and_extracts_observed_style(tmp_path):
    path = tmp_path / "selected.json"
    data = {"schema_version": 1, "display_name": "测试分身", "addresses": ["测试称呼"],
            "examples": [{"approved": True, "user": "合成问题", "assistant": "合成答复。"}]}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    profile = PersonaProfile.load(path)
    assert profile.statistics["sample_count"] == 1
    assert profile.statistics["median_reply_chars"] == 5
    assert "不证明" in profile.prompt()
    data["examples"][0]["approved"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="approved"):
        PersonaProfile.load(path)


def test_private_import_cannot_write_inside_repository(tmp_path):
    with pytest.raises(ValueError, match="outside"):
        import_profile(ROOT / "config/persona-template.json", ROOT / "persona-private.json")


def test_private_import_rejects_other_git_checkouts(tmp_path):
    other = tmp_path / "other-public-repo"
    (other / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="outside"):
        import_profile(ROOT / "config/persona-template.json", other / "private.json")


def test_context_is_a_copy_and_zero_rounds_store_nothing():
    history = ConversationHistory(max_rounds=1)
    history.append_turn("一", "二")
    history.to_list()[0]["content"] = "污染"
    assert history.to_list()[0]["content"] == "一"
    history.append_turn("三", "四")
    assert history.to_list() == [{"role": "user", "content": "三"}, {"role": "assistant", "content": "四"}]
    history.max_rounds = 0
    history.append_turn("五", "六")
    assert not history.to_list()


def test_character_switch_keeps_each_context_separate(brain):
    brain.history.append_turn("personal 的问题", "personal 的回答")
    brain.current_character = "shinchan"
    assert not brain.history.to_list()
    brain.history.append_turn("另一个角色", "收到")
    brain.current_character = "personal"
    assert brain.history.to_list()[0]["content"] == "personal 的问题"


def test_reply_finishes_in_the_context_that_started_the_request(brain):
    def delayed(**kwargs):
        brain.current_character = "shinchan"
        return AIReply("NEUTRAL", "原角色回答")
    brain.client.process_stream = delayed
    brain.process_stream("原角色问题")
    assert not brain.history.to_list()
    brain.current_character = "personal"
    assert brain.history.to_list() == [{"role": "user", "content": "原角色问题"},
                                       {"role": "assistant", "content": "原角色回答"}]


def test_text_mode_uses_text_budget_and_scene_policy(brain):
    seen = []
    def fake(**kwargs):
        seen.append(kwargs)
        return AIReply("SAD", "换和弦卡在哪儿了？")
    brain.client.process_stream = fake
    brain.process_stream("我最近在学吉他，换和弦好难", modality="text")
    brain.process_stream("刚才说在学什么？", modality="text")
    assert "吉他" in seen[-1]["conversation_history"][0]["content"]
    assert seen[-1]["max_tokens"] > brain.config.voice_max_tokens
    assert "不要每次都叫昵称" in seen[-1]["system_prompt"]
    assert "不证明" in seen[-1]["system_prompt"]


def test_unknown_shared_memory_has_no_fabricated_details_or_provider_call(brain):
    brain.client.process_stream = lambda **kwargs: pytest.fail("unknown memory must not require a model guess")
    deltas = []
    reply = brain.process_stream("你记得我们第一次一起看海穿的什么衣服吗？", on_text_delta=deltas.append)
    assert reply.is_local
    assert "没有可靠记录" in reply.content
    assert "".join(deltas) == reply.content
    # Repeating a question does not turn it into evidence of an event.
    repeated = brain.process_stream("你还记得我们第一次一起看海穿的什么衣服吗？")
    assert repeated.is_local
    assert "没有可靠记录" in repeated.content


def test_unrelated_shared_record_does_not_ground_a_new_story(brain):
    brain._get_memory().remember("shared_experiences", "周六在社区公园看风筝", evidence="用户确认周六在社区公园看风筝")
    brain.client.process_stream = lambda **kwargs: pytest.fail("an unrelated event is not evidence")
    reply = brain.process_stream("你记得我们第一次一起看海穿的什么衣服吗？")
    assert reply.is_local


def test_shared_statement_in_current_context_can_be_recalled(brain):
    brain.history.append_turn("我们周六在社区公园看风筝", "收到")
    brain.client.process_stream = lambda **kwargs: AIReply("HAPPY", "你刚说周六在社区公园看风筝。")
    reply = brain.process_stream("你记得我们在社区公园做什么吗？")
    assert not reply.is_local


def test_quiet_is_persisted_and_does_not_enable_proactive_chat(brain):
    assert "安静" in brain.process("先安静一下").content
    assert brain.quiet_requested
    preference = json.loads(brain._preference_path().read_text(encoding="utf-8"))
    assert preference == {"quiet": True, "proactive_enabled": False}
    assert brain._load_quiet_preference()
    brain.process("可以说话了")
    assert not brain.quiet_requested


def test_cancelled_turn_never_commits_partial_history(brain):
    event = threading.Event()
    def cancelled(**kwargs):
        event.set()
        return AIReply("HAPPY", "过时内容")
    brain.client.process_stream = cancelled
    with pytest.raises(StreamCancelled):
        brain.process_stream("来聊聊", cancel_event=event)
    assert not brain.history.to_list()


@pytest.fixture
def memory(tmp_path):
    return LongTermMemory(file_path=str(tmp_path / "memory.json"), database_path=str(tmp_path / "memory.db"), character_id="personal")


@pytest.mark.parametrize("text", ["你好", "今天心情不错", "你真逗", "假如我喜欢游泳", "不要记住我喜欢奶茶", "我的银行卡密码是测试内容"])
def test_nonfacts_hypotheticals_and_sensitive_text_are_not_queued(memory, text):
    assert memory.enqueue_conversation(text) is None
    assert not memory.pending_turn_ids()


def test_explicit_capture_is_opt_in_and_selective_capture_keeps_real_facts(memory):
    assert memory.enqueue_conversation("我喜欢画画")
    memory.capture_mode = "explicit"
    assert memory.enqueue_conversation("我喜欢游泳") is None
    assert memory.enqueue_conversation("记住我喜欢游泳")


def test_model_value_must_be_grounded_not_just_its_evidence(memory):
    data = {"operations": [{"op": "upsert", "field": "hobbies", "value": "赌博", "confidence": .99, "evidence": "我喜欢画画"}]}
    assert not memory._apply_extraction(data, user_text="我喜欢画画", source_turn_id="synthetic")
    assert not memory.has_memory()


def test_negative_preference_cannot_become_positive_memory(memory):
    data = {"operations": [{"op": "upsert", "field": "favorite_foods", "value": "奶茶", "confidence": .99, "evidence": "我不喜欢奶茶"}]}
    assert not memory._apply_extraction(data, user_text="我不喜欢奶茶", source_turn_id="synthetic")
    assert not memory.has_memory()


def test_sensitive_memory_is_visible_on_request_but_not_in_prompts(memory):
    ident = memory.remember("habits", "测试敏感习惯", evidence="测试用户确认的敏感内容", sensitive=True)
    assert memory.list_items()[0].id == ident
    assert memory.list_items()[0].sensitive
    assert "测试敏感习惯" not in memory.get_prompt_text("我平时有什么习惯")
    assert "测试敏感习惯" not in memory.get_prompt_text()


def test_recent_events_have_expiry_but_shared_experiences_do_not(memory):
    memory.remember("recent_events", "本周测试事件", evidence="本周测试事件")
    memory.remember("shared_experiences", "共同测试经历", evidence="共同测试经历")
    items = {item.memory_key: item for item in memory.list_items()}
    assert items["recent_events"].expires_at is not None
    assert items["shared_experiences"].expires_at is None


def test_correction_supersedes_old_and_clears_stale_context(brain):
    ident = brain._get_memory().remember("nickname", "旧测试称呼", evidence="我以前叫旧测试称呼")
    brain.history.append_turn("我叫旧测试称呼", "知道了")
    new_id = brain.correct_memory_item(ident, "新测试称呼", evidence="我现在叫新测试称呼")
    assert new_id != ident
    assert not brain.history.to_list()
    assert "新测试称呼" in brain._get_memory().get_prompt_text("你怎么叫我")
    assert "旧测试称呼" not in brain._get_memory().get_prompt_text("你怎么叫我")
    reply = brain.process("现在几点了")
    assert "新测试称呼" in reply.content
    assert "旧测试称呼" not in reply.content


def test_delete_removes_value_audits_fts_pending_and_context(brain):
    memory = brain._get_memory()
    ident = memory.remember("hobbies", "合成秘密标记", evidence="测试用户确认合成秘密标记")
    memory.enqueue_conversation("我喜欢合成秘密标记")
    brain.history.append_turn("合成秘密标记", "收到")
    assert brain.forget_memory_item(ident)
    assert not brain.history.to_list()
    assert not memory.list_items()
    assert not memory.pending_turn_ids()
    assert not memory.store.fts_ids("合成秘密标记")
    assert "合成秘密标记" not in json.dumps(memory.get_audit_log(), ensure_ascii=False)


def test_background_result_cannot_resurrect_deleted_memory(memory):
    ident = memory.remember("hobbies", "画画", evidence="我喜欢画画")
    turn = memory.enqueue_conversation("我喜欢画画")
    class LateClient:
        def chat_simple(self, *args, **kwargs):
            memory.delete_item(ident)
            return json.dumps({"operations": [{"op": "upsert", "field": "hobbies", "value": "画画", "confidence": .99, "evidence": "我喜欢画画"}]})
    memory.process_pending_extraction(turn, LateClient())
    assert not memory.list_items()


def test_memory_cli_is_operable_without_a_model(brain):
    assert command(brain, '/remember {"field":"hobbies","value":"测试绘画","evidence":"用户确认测试绘画"}')
    listed = json.loads(command(brain, "/memory"))
    ident = listed[0]["id"]
    command(brain, '/correct ' + json.dumps({"id": ident, "value": "测试散步", "evidence": "改为测试散步"}))
    current = json.loads(command(brain, "/memory"))[0]
    assert current["value"] == "测试散步"
    assert "已删除" in command(brain, f'/forget {current["id"]}')


def test_text_entry_has_no_audio_qt_or_hardware_imports():
    import subprocess, sys
    code = "import tools.text_chat,sys; print(any(x.startswith(('PyQt6','audio.','torch','host_service')) for x in sys.modules))"
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"


def test_forgetting_corrected_fact_removes_both_versions_and_audits(memory):
    original = memory.remember("hobbies", "旧合成偏好", evidence="用户确认旧合成偏好")
    replacement = memory.correct_item(original, "新合成偏好", evidence="改成新合成偏好")
    assert memory.delete_item(replacement)
    with memory.store._connection() as connection:
        assert connection.execute("SELECT count(*) FROM memory_items").fetchone()[0] == 0
    assert not memory.store.fts_ids("旧合成偏好")
    assert not memory.store.fts_ids("新合成偏好")
    assert "合成偏好" not in json.dumps(memory.get_audit_log(), ensure_ascii=False)


def test_authentication_failure_does_not_make_a_format_fallback_request():
    class Unavailable(Exception):
        status_code = 401
    calls = []
    def create(**kwargs):
        calls.append(kwargs)
        raise Unavailable("synthetic authentication failure")
    client = AIClient(api_key="test-key")
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    with pytest.raises(Unavailable):
        client.process_stream("合成问题")
    assert len(calls) == 1


def test_live_evaluator_stops_on_auth_failure_and_keeps_review_pending(tmp_path):
    from tools.evaluate_dialogue import run
    class Unavailable(Exception):
        status_code = 401
    with patch.object(AIClient, "process_stream", side_effect=Unavailable()):
        report = run("live", api_key="test-key", output=tmp_path / "result.json")
    assert len(report["results"]) == 1
    assert len(report["not_run"]) == 14
    assert report["stop_reason"]["status_code"] == 401
    assert report["human_review"] == "pending"
    assert report["product_accepted"] is False

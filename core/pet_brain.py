# -*- coding: utf-8 -*-
"""
PetBrain —— 宠物交互中枢

这是整个宠物的"大脑"，负责协调：
1. 对话记忆（ConversationHistory）
2. API 调用（AIClient）
3. 性格设定（System Prompt）

对 UI 层只暴露一个接口：process(user_text) → AIReply。
UI 层不需要关心内部如何调度、如何拼接 prompt、如何管理记忆。

未来扩展语音时，只需要在此处增加音频相关的方法即可：
    - process_voice(audio_bytes) → AIReply
    - speak(text) → audio_bytes
    - interrupt() → 打断当前 AI 生成的回复
"""

from __future__ import annotations

import logging
import json
import os
import re
import threading
import time
from pathlib import Path
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable

from common.paths import LOGS_DIR

from .config import PetConfig
from .conversation import ConversationHistory
from .client import AIClient, AIReply
from .long_term_memory import LongTermMemory
from .persona import PersonaProfile, RELATIONSHIP_RULES
from .dialogue_policy import scene_for

# 延迟导入，避免循环依赖
from systems.emotion_resolver import EMOTION_PROMPT
from systems.character_manager import CharacterManager, DEFAULT_CHARACTER

logger = logging.getLogger(__name__)


class PetBrain:
    """宠物大脑 —— 交互中枢。

    纯 Python 类，不依赖任何 GUI 框架。

    用法：
        config = PetConfig()
        brain = PetBrain(config)

        reply = brain.process("今天上海天气怎么样")
        print(reply.emotion)  # "NEUTRAL"
        print(reply.content)  # "呆呆宝宝，上海现在晴天，22°C..."
    """

    def __init__(
        self,
        config: PetConfig | None = None,
        character: str = DEFAULT_CHARACTER,
    ):
        """初始化大脑。

        Args:
            config: 宠物配置。如果为 None，使用默认配置。
            character: 固定运行的人物模式。老勺子入口始终传入 personal。
        """
        if config is None:
            config = PetConfig()
        self.config = config
        self.persona = PersonaProfile.load(config.persona_path) if config.persona_path else None
        self.data_dir = Path(config.data_dir) if config.data_dir else LOGS_DIR

        # ── 角色包与 AI 客户端 ──
        self._char_manager = CharacterManager(current_character=character)
        self._current_character = character
        initial_profile = self._char_manager.get_profile(character)
        self.user_address = str(
            initial_profile.get("user_address", "用户")
        ).strip() or "用户"
        if self.persona:
            self.user_address = self.persona.addresses[0] if self.persona.addresses else "你"
        self.client = AIClient(
            api_key=config.api_key,
            base_url=config.api_base_url,
            model=config.model,
            temperature=config.ai_temperature,
            max_tokens=config.ai_max_tokens,
            user_address=self.user_address,
            request_timeout=config.request_timeout,
        )

        # ── 创建对话记忆 ──
        self.history = ConversationHistory(
            max_rounds=config.max_conversation_rounds,
        )
        self._histories = {character: self.history}
        self.quiet_requested = self._load_quiet_preference()

        # ── 当前角色的独立长期记忆 ──
        self._memories: dict[str, LongTermMemory] = {}
        self._get_or_create_memory(character)
        self._memory_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="long-term-memory",
        )
        self._pending_memory_tasks: set[str] = set()
        self._closed = False
        self._resume_pending_memory_extractions(self._get_memory())

        # ── 默认城市 ──
        self.default_city = config.default_city


    # ═══════════════════════════════════════════════════════════════════
    # 性格设定（System Prompt）
    # ═══════════════════════════════════════════════════════════════════

    @property
    def current_character(self) -> str:
        return self._current_character

    @property
    def character_manager(self) -> CharacterManager:
        """Return the manager shared with the UI for this running mode."""
        return self._char_manager

    @current_character.setter
    def current_character(self, char_id: str) -> None:
        if char_id == self._current_character:
            return
        if not self._char_manager.set_character(char_id):
            raise ValueError(f"Unknown character: {char_id}")
        self._current_character = char_id
        if hasattr(self, "_histories"):
            self.history = self._histories.setdefault(
                char_id, ConversationHistory(max_rounds=self.config.max_conversation_rounds)
            )
            self.quiet_requested = self._load_quiet_preference()
        profile = self._char_manager.get_profile(char_id)
        self.user_address = str(
            profile.get("user_address", "用户")
        ).strip() or "用户"
        if self.persona:
            self.user_address = self.persona.addresses[0] if self.persona.addresses else "你"
        self.client.user_address = self.user_address
        memory = self._get_or_create_memory(char_id)
        refresh_memory = getattr(memory, "refresh", None)
        if callable(refresh_memory):
            refresh_memory()
        if hasattr(self, "_memory_executor"):
            self._resume_pending_memory_extractions(memory)

    def _get_or_create_memory(self, char_id: str) -> LongTermMemory:
        if char_id not in self._memories:
            profile = self._char_manager.get_profile(char_id)
            memory_file = profile.get("memory_file", f"memory_{char_id}.json")
            # Profile paths cannot escape the runtime directory.
            mem_path = str(self.data_dir / Path(memory_file).name)
            starter_memory = self._char_manager.get_pack_file(
                profile.get("starter_memory_file"), char_id
            ) if self.config.import_starter_memory else None
            self._memories[char_id] = LongTermMemory(
                file_path=mem_path,
                starter_memory_path=starter_memory,
                database_path=str(self.data_dir / "memory.db"),
                character_id=char_id,
                capture_mode=self.config.memory_capture,
            )
        return self._memories[char_id]

    def _get_memory(self) -> LongTermMemory:
        return self._get_or_create_memory(self._current_character)

    @property
    def system_prompt(self) -> str:
        return self._build_system_prompt(streaming=False)

    @property
    def stream_system_prompt(self) -> str:
        return self._build_system_prompt(streaming=True)

    def _build_system_prompt(
        self,
        streaming: bool,
        query_text: str | None = None,
        memory_text: str | None = None,
    ) -> str:
        now_str = AIClient.get_system_time()
        profile = self._char_manager.get_profile(self._current_character)
        persona = profile.get("persona", "")
        if self.persona:
            persona = self.persona.prompt()
        if not persona:
            display_name = profile.get("display_name", self._current_character)
            persona = f"你是一个桌面 AI 宠物，名字叫“{display_name}”。"
        if memory_text is None:
            memory_text = self._get_memory().get_prompt_text(query_text)
        example = f"{self.user_address}，今天心情不错呀。"
        output_rule = (
            "你必须严格按以下流式格式输出：第一行只输出一个 emotion 英文标签，"
            "紧接一个换行；从第二行开始只输出对用户说的中文正文。不要输出 JSON、"
            "Markdown、字段名或解释。先接住用户的具体话题，允许一句简短回应；"
            "口语回复通常不超过80个汉字，认真难过时可以稍长。"
            f"示例：\nHAPPY\n{example}"
            if streaming
            else "你必须严格输出 JSON，格式必须是：\n"
            '{"emotion": "...", "content": "..."}'
        )
        return f"""{persona}
{RELATIONSHIP_RULES}
{memory_text}

当前场景：{scene_for(query_text or '').name}。{scene_for(query_text or '').guidance}
长期记忆写入：{'关闭' if not self.config.enable_memory_extraction else self.config.memory_capture}。
没有程序的写入成功回执时，不声称“已保存”“已经永久记住”；关闭时可说明本轮能记住，重启后不会保留。

{output_rule}

规则：
1) emotion 只能从下面这些英文标签里选，必须原样返回英文 key：
{EMOTION_PROMPT}
   标签表达本次说话的情绪，不是对用户输入做关键词分类；NEUTRAL 是正常选择。
   用户说“没有通过”不能庆祝，说“不喜欢”不能当成示爱。
2) content 只写真正对用户说出口的话，简短自然，中文。禁止用任何括号描述
   动作、表情、语气或旁白，例如“（摸摸头）”“(叹气)”。动作只通过 emotion
   标签驱动宠物表情，不得写进 content。
3) 如果聊到当前时间，可参考本机时间：{now_str}
4) 不要编造实时天气；实时天气问题会由程序直接查询处理。
5) 当用户问食物热量，优先用 EATING 或 THINKING。
6) 当用户累、压力大或崩溃时，优先用 TIRED、SAD、LISTENING 或 HEART。
7) 禁止输出任何额外文本（比如 Markdown、解释、前后缀）。
""".strip()

    def process(self, user_text: str) -> AIReply:
        """处理用户输入，返回 AI 回复。

        这是 UI 层唯一需要调用的方法。
        内部自动完成：
        1. 提取城市名称（用于天气查询）
        2. 拼接历史对话 + 系统提示词
        3. 调用 AI API 或本地查询
        4. 更新对话记忆

        Args:
            user_text: 用户输入的文本

        Returns:
            AIReply 结构化回复（emotion + content + is_local）
        """
        turn_history, turn_memory = self.history, self._get_memory()
        self._refresh_address()
        controlled = self._control_reply(user_text)
        if controlled is not None:
            turn_history.append_turn(user_text, controlled.content)
            return controlled
        # 提取城市名称（如果用户提到了）
        city = AIClient.extract_weather_city(user_text, self.default_city)

        # 调用 AI 客户端处理
        reply = self.client.process(
            user_text=user_text,
            weather_city=city,
            conversation_history=turn_history.to_list(),
            system_prompt=self._build_system_prompt(
                streaming=False,
                query_text=user_text,
            ),
        )

        # 更新对话记忆
        turn_history.append_turn(user_text, reply.content)

        self._submit_memory_extraction(
            turn_memory, user_text, reply.content
        )

        return reply

    def process_stream(
        self,
        user_text: str,
        on_emotion: Callable[[str], None] | None = None,
        on_text_delta: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        modality: str = "voice",
    ) -> AIReply:
        """Stream one reply, then atomically commit history and memory work."""
        started_at = time.monotonic()
        turn_history = self.history
        self._refresh_address()
        if cancel_event is not None and cancel_event.is_set():
            from .client import StreamCancelled
            raise StreamCancelled()
        controlled = self._control_reply(user_text)
        if controlled is not None:
            if on_emotion:
                on_emotion(controlled.emotion)
            if on_text_delta:
                on_text_delta(controlled.content)
            turn_history.append_turn(user_text, controlled.content)
            return controlled
        logger.info("voice_latency asr_text_entered")
        city = AIClient.extract_weather_city(user_text, self.default_city)
        memory = self._get_memory()
        history_snapshot = turn_history.to_list()
        history_limit = max(0, int(self.config.voice_history_rounds if modality == "voice"
                                   else self.config.max_conversation_rounds)) * 2
        if history_limit:
            history_snapshot = history_snapshot[-history_limit:]
        else:
            history_snapshot = []
        memory_started_at = time.monotonic()
        memory_text = memory.get_prompt_text(user_text)
        stream_prompt = self._build_system_prompt(
            streaming=True,
            query_text=user_text,
            memory_text=memory_text,
        )
        fallback_prompt = self._build_system_prompt(
            streaming=False,
            query_text=user_text,
            memory_text=memory_text,
        )
        logger.info(
            "voice_latency memory_retrieval=%.3fs",
            time.monotonic() - memory_started_at,
        )

        reply = self.client.process_stream(
            user_text=user_text,
            weather_city=city,
            conversation_history=history_snapshot,
            system_prompt=stream_prompt,
            fallback_system_prompt=fallback_prompt,
            on_emotion=on_emotion,
            on_text_delta=on_text_delta,
            cancel_event=cancel_event,
            max_tokens=max(1, min(int(self.config.voice_max_tokens if modality == "voice"
                                      else self.config.ai_max_tokens), scene_for(user_text).max_tokens)),
        )
        if cancel_event is not None and cancel_event.is_set():
            from .client import StreamCancelled
            raise StreamCancelled()

        turn_history.append_turn(user_text, reply.content)
        self._submit_memory_extraction(memory, user_text, reply.content)
        logger.info(
            "voice_latency llm_complete=%.3fs", time.monotonic() - started_at
        )
        return reply

    def _submit_memory_extraction(
        self,
        memory: LongTermMemory,
        user_text: str,
        reply_content: str,
    ) -> Future | None:
        if self._closed or not self.config.enable_memory_extraction:
            return None
        enqueue = getattr(memory, "enqueue_conversation", None)
        process_pending = getattr(memory, "process_pending_extraction", None)
        if callable(enqueue) and callable(process_pending):
            try:
                turn_id = enqueue(user_text, reply_content)
            except Exception:
                logger.exception("Failed to persist pending memory turn")
                return None
            if turn_id is None:
                return None
            return self._submit_pending_memory_task(memory, turn_id)
        try:
            submitted_at = time.monotonic()
            future = self._memory_executor.submit(
                memory.extract_from_conversation,
                user_text,
                reply_content,
                self.client,
            )
        except RuntimeError:
            logger.info("Memory executor already shut down; skipping extraction")
            return None
        future.add_done_callback(
            lambda completed: self._log_memory_completion(
                completed, submitted_at
            )
        )
        return future

    def _submit_pending_memory_task(
        self,
        memory: LongTermMemory,
        turn_id: str,
    ) -> Future | None:
        if self._closed or turn_id in self._pending_memory_tasks:
            return None
        self._pending_memory_tasks.add(turn_id)
        submitted_at = time.monotonic()
        try:
            future = self._memory_executor.submit(
                memory.process_pending_extraction,
                turn_id,
                self.client,
            )
        except RuntimeError:
            self._pending_memory_tasks.discard(turn_id)
            logger.info("Memory executor already shut down; keeping queued turn")
            return None

        def complete(completed: Future) -> None:
            self._pending_memory_tasks.discard(turn_id)
            self._log_memory_completion(completed, submitted_at)

        future.add_done_callback(complete)
        return future

    def _resume_pending_memory_extractions(self, memory: LongTermMemory) -> None:
        pending = getattr(memory, "pending_turn_ids", None)
        if self._closed or not self.config.enable_memory_extraction or not callable(pending):
            return
        for turn_id in pending():
            self._submit_pending_memory_task(memory, turn_id)

    @staticmethod
    def _log_memory_completion(future: Future, submitted_at: float) -> None:
        if future.cancelled():
            return
        try:
            future.result()
        except Exception:
            logger.exception("Unhandled background memory extraction error")
            return
        logger.info(
            "voice_latency memory_extraction_complete=%.3fs",
            time.monotonic() - submitted_at,
        )

    def close(self, wait: bool = False) -> None:
        """Stop accepting memory work without blocking normal UI shutdown."""
        if self._closed:
            return
        self._closed = True
        self._memory_executor.shutdown(wait=wait, cancel_futures=True)

    # ═══════════════════════════════════════════════════════════════════
    # 记忆管理
    # ═══════════════════════════════════════════════════════════════════

    def clear_memory(self) -> None:
        """清空对话记忆（开始新话题）。"""
        self.history.clear()

    def clear_long_term_memory(self, restore_starter: bool = False) -> None:
        """Clear the active character's persistent memory."""
        self._get_memory().clear(restore_starter=restore_starter)
        for history in self._histories.values():
            history.clear()

    def forget_memory_item(self, memory_id: int) -> bool:
        removed = self._get_memory().delete_item(memory_id)
        if removed:
            for history in self._histories.values():
                history.clear()
        return removed

    def correct_memory_item(self, memory_id: int, value, *, evidence: str) -> int:
        replacement = self._get_memory().correct_item(memory_id, value, evidence=evidence)
        for history in self._histories.values():
            history.clear()
        return replacement

    def get_memory_size(self) -> int:
        """返回当前记忆中的消息条数。"""
        return self.history.count()

    # ═══════════════════════════════════════════════════════════════════
    # 未来扩展接口（语音对话）
    # ═══════════════════════════════════════════════════════════════════

    def process_voice(self, audio_text: str) -> AIReply:
        """处理语音输入（未来接口）。

        当前实现：直接将语音识别结果当作文本输入处理。
        未来可以扩展：
        - 识别用户的语气（开心/生气）并影响情绪选择
        - 识别语速判断用户心情

        Args:
            audio_text: 语音识别（STT）后的文本

        Returns:
            AIReply 结构化回复
        """
        return self.process(audio_text)

    def get_reply_audio(self, text: str) -> bytes | None:
        """将回复文本转为音频（未来接口）。

        当前返回 None，未来接入 TTS 后返回音频数据。

        Args:
            text: 要转语音的文本

        Returns:
            音频 bytes（WAV/MP3），或 None（TTS 未实现）
        """
        # TODO: 接入 TTS 引擎
        # from audio import TTSEngine
        # return TTSEngine().synthesize(text)
        return None

    def can_chat(self) -> bool:
        """检查是否可以进行 AI 对话。

        如果没有配置 API Key，只能进行天气/时间查询。
        """
        return self.client._client is not None

    def _preference_path(self) -> Path:
        return self.data_dir / f"interaction_{self._current_character}.json"

    def _refresh_address(self) -> None:
        profile = self._char_manager.get_profile(self._current_character)
        address = self.persona.addresses[0] if self.persona and self.persona.addresses else (
            "你" if self.persona else str(profile.get("user_address", "用户")))
        snapshot = getattr(self._get_memory(), "memory", None)
        active_items = getattr(self._get_memory(), "get_active_items", lambda: [])()
        confirmed_nickname = any(item.memory_key == "nickname" and not item.source_turn_id.startswith("legacy:")
                                 for item in active_items)
        self.user_address = (getattr(snapshot, "nickname", "") if confirmed_nickname else "") or address
        self.client.user_address = self.user_address

    def _load_quiet_preference(self) -> bool:
        try:
            return json.loads(self._preference_path().read_text(encoding="utf-8")).get("quiet") is True
        except (OSError, ValueError, AttributeError):
            return False

    def _set_quiet(self, quiet: bool) -> None:
        self.quiet_requested = quiet
        target = self._preference_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps({"quiet": quiet, "proactive_enabled": False}), encoding="utf-8")
        os.replace(temporary, target)

    def _control_reply(self, text: str) -> AIReply | None:
        if scene_for(text).name == "quiet":
            self._set_quiet(True)
            return AIReply("NEUTRAL", "好，我先安静。想聊再叫我。", is_local=True)
        if text.strip(" 。！!？?") in {"可以说话了", "继续聊吧", "不用安静了"}:
            self._set_quiet(False)
            return AIReply("NEUTRAL", "好，继续聊。", is_local=True)
        if scene_for(text).name == "shared_recall" and re.search(r"我们|一起|第一次|那次", text):
            memory = self._get_memory()
            shared = [item for item in memory.store.retrieve(
                scopes=(memory.character_scope,), query_text=text,
                character_scope=memory.character_scope, limit=6
            ) if item.memory_key in {"shared_experiences", "relationship_facts", "inside_jokes"}
                and not item.source_turn_id.startswith("legacy:")
                and self._shared_overlap(text, str(item.value))]
            prior_user_evidence = any(
                message["role"] == "user" and re.search(r"我们|一起", message["content"])
                and not re.search(r"你记得|还记得|吗|[？?]|假如|假设|如果|没有|从没", message["content"])
                and self._shared_overlap(text, message["content"])
                for message in self.history.to_list())
            if not shared and not prior_user_evidence:
                return AIReply("NEUTRAL", "这段我没有可靠记录，不敢装记得。你给我一点提示？", is_local=True)
        return None

    @staticmethod
    def _shared_overlap(query: str, evidence: str) -> bool:
        # Generic relationship/question words must not match an unrelated event.
        stripped = re.sub(r"你记得|还记得|我们|一起|第一次|上次|那次|那天|什么时候|哪里|什么|[的了吗呢？?，,。！!\s]", "", query)
        return any(stripped[index:index + 2] in evidence for index in range(len(stripped) - 1))

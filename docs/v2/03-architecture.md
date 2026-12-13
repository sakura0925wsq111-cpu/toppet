# TopPet V2 架构与边界

## 决策

继续使用普通 Python 模块、现有LLM客户端和SQLite。不引入Agent框架、向量服务或新的付费依赖。先让文本闭环可独立验证，再接入有实测依据的声音与设备。

```mermaid
flowchart TD
    Text[文本CLI / 未来维护界面] --> Brain[PetBrain 会话编排]
    Desktop[已有桌面UI] --> Brain
    Host[已有主机语音管线] --> Brain
    Brain --> Policy[DialoguePolicy 场景与明确工具请求]
    Brain --> Persona[PersonaProfile 私有资料与批准样本]
    Brain --> History[角色隔离的临时上下文]
    Brain --> Memory[LongTermMemory / MemoryStore]
    Brain --> Client[现有AIClient]
    Memory --> DB[(本地SQLite)]
    Host --> Voice[现有ASR/TTS与ESP32协议]
```

## 阶段1实际模块

| 模块 | 责任 | 不能承担的责任 |
|---|---|---|
| `core/persona.py` | 校验资料，拒绝未批准聊天样本，提供观测统计和提示词数据 | 编造性格、把示例当真实经历 |
| `core/dialogue_policy.py` | 轻量场景提示、明确时间天气请求、安静请求 | 用固定回复模板替代开放聊天 |
| `core/pet_brain.py` | 合并人格/场景/可信记忆/历史，保留 `process`、流式回调；区分文本和语音预算 | 直接驱动录音、播放或设备UI |
| `core/conversation.py` | 完整轮次裁剪、防外部修改、角色切换隔离 | 默认为原始聊天永久存档 |
| `core/long_term_memory.py` | 选择写入候选、验证来源、手动记忆管理、生成检索提示 | 把LLM置信度当真实性证明 |
| `core/memory_store.py` | SQLite schema v2、检索、敏感隔离、待处理任务版本、条目删除 | 云端多租户权限管理 |
| `tools/text_chat.py` | 可运行的文本入口及查看/写入/纠错/删除/安静命令 | 最终消费者界面 |
| `tools/evaluate_dialogue.py` | 记录合成场景、区分真实服务与脚本替身、保留真人评分栏 | 自动宣布人格自然度合格 |

`systems/__init__.py` 的Qt服务管理器改为按需导出；纯文本进程不导入PyQt6、audio、torch或host_service。依赖现有 `openai` 兼容SDK/requests，但不会因为运行文本测试而需要GPU或设备。

## 私有资料与数据目录

`config/persona-template.json` 是无真实经历的公共空模板。真实资料默认保存在 `%LOCALAPPDATA%/TopPet/v2/`，通过 `tools/import_persona.py` 导入；拒绝把导入产物写进本仓库。样本最多12条、每条显式 approved，只教表达方式。提取的统计只描述样本，不代表自动推断的人格。

PetBrain 的文本入口默认跳过内置初始记忆，并关闭后台抽取。桌面与 PetBrain 硬件主机的 SQLite 记忆使用各自配置的数据目录。QQ Bridge 主机将对话与记忆交给桥接，具体见[共享人格与记忆](../shared-persona.md)。支持通过参数读取现有密钥文件，不复制密钥进工作区。单人数据目录是当前身份边界；多用户部署前必须另做认证、租户隔离和加密方案。

旧桌面入口继续兼容已有角色包和初始资料。这是迁移兼容，不代表已经完成其私有资料清理。新参数均有兼容默认值，硬件网络消息格式不变。

## 写入、读取与遗忘

1. off 不排任务；explicit 只考虑明确要求；selective 再考虑第一人称的稳定事实和事件。问候、闲聊、假设、不保存要求和检测到的敏感原话不入队。
2. 抽取只接收受控 operations；字段、操作名、置信范围、逐字证据和取值必须有效。不能用一句真实证据携带另一项虚构值。旧flat JSON只用于显式兼容迁移。
3. SQLite保留global个人事实与character关系事实。敏感条目可人工显式保存和查看，但默认不进入检索提示或JSON兼容快照。
   `recent_events` 自本次确认起30天过期；关系事实和共同经历不套用短期事件的过期时间。过期是不再检索，不等于擦除存储内容。
4. 人工纠正产生新版本，并清空旧临时上下文；删除指定条目同时删除该条目的内容审计、FTS记录。删除/纠错使旧pending任务失效，防止旧任务回写。
5. 数据库revision在待处理任务中持久化。当前应用内存锁用于同一LongTermMemory实例的写操作串行化；不宣称完成了多进程并发编辑的事务隔离，最终服务只允许单写入者。

V2内发生的人工纠错用revision链关联，删除当前或旧ID会删除该链上的内容及审计。V2之前已经形成且未关联的旧版本、备份和外部导入源仍需单独清理；当前SQL DELETE也不是磁盘取证级擦除。交付前需要历史条目维护界面、备份保留策略及明确用户说明。CLI不会把未实现的删除范围说成全量擦除。

## 阶段2统一语音试验契约（入口已实现，未替换声音方案）

2026-10-23 在 `voice_bench/` 实现测试侧 `TTSCandidate` / `ASRCandidate` 小型协议与现有引擎包装，使用 `tools/benchmark_voice.py` 统一运行。PCM沿用现有 `AudioChunk` 字段，设备协议不变；测量含版本、参数、来源、首PCM、RTF、CER、取消和未评分的人工项目。详见[阶段2实施与测量说明](06-voice-benchmark.md)。下列字段是测量契约，不代表已经获得GPU或设备实测值：

```json
{
  "candidates": [{
    "id": "voxcpm2-baseline",
    "model_version": "unreported",
    "reference_fingerprint": null,
    "identity_attested_by_service": false
  }],
  "results": [{
    "candidate": "voxcpm2-baseline",
    "source_type": "synthetic",
    "warm_state": "uncontrolled_no_warmup",
    "first_pcm_ms": null,
    "first_device_sound_ms": null,
    "total_rtf": null,
    "steady_rtf": null,
    "simulation": {"gaps_ms": []},
    "client_close_ms": null,
    "backend_cancel_ms": null,
    "device_cancel_ms": null,
    "human_similarity": null,
    "human_naturalness": null
  }]
}
```

先保留VoxCPM2基线，对比同音色参数优化与能运行在现有资源上的替代候选。不能只测首块，必须测连续RTF、跨句空隙、声学输出及盲听。候选和费用需要实测后再选，不预先采购，也不默认改为云端或陌生声音。

## 独立交付方案（尚未选型）

| 方案 | 使用与维护成本 | 延迟/稳定性 | 隐私 | 决策前提 |
|---|---|---|---|---|
| 本地常开主机 | 需已有可常开的设备、电力和自动启动；模型更新由制作者维护 | 不依赖公网TTS，但冷启动、GPU负载、本地断网仍会影响 | 原音频可留本地；聊天API仍有出网 | 在目标硬件完成吞吐/温升/断电恢复实测 |
| 云端服务 | 无需她管理GPU；需持续运行预算和远程监控 | 依赖家庭公网、区域距离、服务可用性 | 音频、声音材料和记忆需明确同意、传输与存储保护 | 先测端到端及费用上限，完成认证、密钥隔离和配额 |
| 混合 | 设备负责交互，本地/云按经验证策略承担推理；维护面更大 | 可以降级，但跨端切换不能更换人格/音色或重播旧话 | 明确哪些内容出网，避免隐式上传与双份数据 | 确认单一路径稳定后才增加第二条，测试断网和切换 |

当前决策：不选择新基础设施；先测出指定声音在可承受资源上的质量/吞吐，再以“她只需插电配网”为门槛作选型。

## 主机PCM窗口补充（已实施）

后续阶段2在`host_service/playback_windows.py`实现准确长度的PCM播放单元，文字分句与播放单元独立。首40960字节、后25600字节；仍发既有`tts_sentence_ready/tts_audio`，不猜总句长、不改固件，字幕绑定真实全局包序号。主机固定配置中的3 steps，旧整句调度可显式回退。设计约束、失效候选、实测与设备未验证边界见[主机延迟报告](08-host-latency.md)。

# TopPet V2 现状审查

审查日期：2026-10-22（Asia/Shanghai）。本文件的“旧版”指 `D:\toppet` 的当前工作区快照，不只指 Git HEAD。没有把历史硬件数据当作本次实测。

## 结论与范围

TopPet 已经有真实设备通信、流式协议、角色包和本地记忆，工程积累值得保留。但产品的核心——像制作者一样接话、自然回忆、稳定发声——没有相应的效果验收。当前问题既有明确代码缺陷，也有未验证的产品假设。增加更多表情或换一个模型不足以解决它们。

本轮先完成可独立运行的文本阶段。语音、固件、烧录、部署不做大规模修改。

## 快照与保护

- 原分支 `main`，HEAD `df8eee1d814fa5c31bca6a4149c19cfd64cb3f8c`，最近三次提交为 README 展示、低延迟硬件备份、主机/固件/角色包备份。
- 审查时已有 20 个 tracked 文件修改，另有 `core/memory_store.py`、两个测试文件，以及 `.workbuddy/`、`tmp/` 等未跟踪内容。
- V2 在独立 worktree `D:\toppet-v2-text-20261022`、分支 `codex/toppet-v2-text-20261022` 实施。复制原有 23 个源码/测试 WIP 文件后再开发。
- 原始 patch、逐文件 SHA256 和副本位于原目录忽略提交的 `artifacts/v2-preservation-20261022/`。没有重置、清理或覆盖原工作区；未合并或推送。
- 审查时未发现 8765/9890 监听，也未发现串口。没有启动模型服务、录音或烧录。

## 问题、证据、根因与影响

| 等级 | 判断 | 证据 | 根因及使用影响 |
|---|---|---|---|
| P0，外部阻塞已证实 | 现有聊天凭据不能完成真实对话 | 本轮对既有DeepSeek端点的live评测返回HTTP401；本地 `live-fail-fast-20261022.json` 保存AuthenticationError及未执行场景清单 | 密钥文件存在不代表服务可用。真实自然度/人格评价因此未完成；本轮客户端修复认证失败重复走格式回退，评测器停止后续请求 |
| P0，已证实 | 情绪性表达会误入天气服务 | 旧 `core/client.py::is_weather_question` 为关键词包含匹配；“下雨让我心情很差，安慰我一下”返回天气路由 | 用户求安慰时收到天气，角色与上下文被绕过 |
| P0，已证实 | 情绪规则不能正确处理否定 | `systems/emotion_resolver.py::semantic_candidates`；固定随机种子重放“没有通过”+模型 SAD 得到 CELEBRATE，“我不喜欢你”可能得到 HEART | 高权重关键词覆盖语义，表情冒犯或答非所问 |
| P0，已证实 | 当前硬件主机输出先等整句合成完成 | `host_service/pipeline.py::_stream_sentence_to_sink` 对生成器执行 `list(...)` | 接口是流式，用户首声仍包含整句合成时间。离线探针三块在 0/80/160ms 产生，约 250ms 合成结束后才一起发送；这不是模型性能测试 |
| P0，已证实 | 设备也有整句启动门槛 | `firmware/toppet_pet/toppet_pet.ino` 的 `complete_sentence_ready`；另有最多 250ms UI 同步等待 | 主机与固件共同决定首声，不能只测 HTTP 首块 |
| P0，历史未通过 | 连续生成速度不足、播放断续 | [历史报告](../latency-report.md)：2026-08-23 首声 P50/P95=2549/3535ms，14/30 轮欠载、251次，热态 RTF=1.071 | 基线没有满足自然交流。2026-08-28 日志还有 RTF 1.289/1.212、2.107/4.005/4.002秒再缓冲记录；不是当前固件的新验收 |
| P0，已证实 | 人格描述与效果评价过薄 | `characters/personal/character.json` 几句人设；`core/pet_brain.py` 大段格式/情绪要求，没有筛选聊天样本结构、人格盲评 | 有昵称与角色标签，不等于像真人；缺少共情、玩笑尺度和接话节奏的依据 |
| P0，已证实 | 上下文切换与长期写入边界不完整 | 旧 `PetBrain.current_character` 切记忆却复用 `history`；旧 `_apply_extraction` 支持缺少逐条证据的 flat fallback | 不同角色可能互带短期消息；引用一句真话不代表提取的另一项事实为真 |
| P0，已证实 | 纠错/遗忘没有完整使用入口与后台防回写机制 | `LongTermMemory.clear/retract` 是内部方法；桌面右键菜单只有角色名和退出；pending 任务只按 ID 处理 | 用户不能解释或修复记忆；旧任务可能在删除后写回；软撤回还保留原文审计 |
| P1，已证实 | 桌面与实体端体验分叉 | `audio/tts/tts_manager.py` 使用整句 `engine.synthesize`；桌面思考时禁用麦克风，播放时拒绝录音；实体按键有取消路径 | 桌面顺畅并不能证明设备顺畅；代码支持取消不等于用户能随时打断 |
| P1，已证实 | 表情资源有两个来源 | 桌面优先 `characters/personal/expressions`，固件生成器默认 `assets/characters/personal`；40个同名文件中12个哈希不同 | 同一个表情 ID 在两端可能呈现不同效果，修一边不保证另一边变化 |
| P1，已证实/体验待评 | 动画主要是静态图的四帧变换 | `tools/generate_gifs.py` 使用整图位移/缩放/旋转，抽查GIF为4帧×150ms；固件最多4帧缓存 | 有动作但不能据此称有自然眨眼、口型或情绪演绎；是否可爱需真人看设备 |
| P1，已证实 | 健康检查可能误报 ready | `host_service/server.py` 捕获 VoxCPM 启动失败后继续；`/health` 固定返回 ready | “服务能连上”与“现在能用指定声音回答”混淆，故障难排查 |
| P1，已证实 | 冷启动与运行依赖较重 | `host_service/voxcpm_service.py` 硬编码 `D:\VoxCPM2`、Windows Python；2026-08-29 旧日志 ready 52秒＋参考预热1.434秒、GPU约5.307GiB | 她仍依赖开发者电脑和模型服务。现有配网不等于独立交付 |
| P1，未验证 | 音色相似度与情绪自然度 | 两处参考音频 SHA一致，长度4.78秒；当前请求主要包含 text/steps/prefix，未把 emotion 变为有验证的韵律控制 | 不能凭“克隆成功”判断像本人；未完成相似度/自然度盲听 |
| P1，未验证 | 真实声学、功耗、长稳、故障恢复 | [产品规格](../product-spec.md)、[硬件清单](../hardware-checklist.md)；30轮采用注入PCM | 不能推导真人录音准确率、整机听感、8小时稳定、温升续航或物理打断毫秒数 |

2026-08-28 主机日志三个会话中，收到松键事件至收到首个 I2S 事件间隔约10.6–12.8秒。这包含事件回传与排队，不能冒充精确物理首声测量，但说明后续记录并没有证明旧问题已经解决。

## 测试与文档可信度

本次修改前实际执行 `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`：**89 passed、1 failed、23 subtests**。失败为 `test_slow_clone_prefetches_only_safe_prefix_not_complete_sentence`：测试传 `safe_tts_prefix_bytes`，当前构造器已没有该参数。

README 的71项通过、16KB/160ms缓冲及真正首块下发说明属于旧快照。当前固件是256KB ring、24KB legacy预缓冲，并使用整句就绪机制。`PlaybackRingModel` 的默认参数也不能代表当前固件。固件部分测试只检查源码包含某些符号，不证明时序、帧率或真人听感。

旧桌面测试直接创建真实记忆对象，会初始化运行数据库。V2 增加测试级临时目录隔离，避免后续回归测试接触日常记忆。前一轮检查后只读核对的原数据库，内容记录及审计的最新时间仍为2026-08-26；不能把数据库文件修改时间误认为新增了真实对话。

## 隐私与仓库风险

Git 正在跟踪 `characters/personal/starter_memory.json`、两处参考声音、个性角色配置。2026-10-22 通过 GitHub 连接器读取仓库metadata，确认 `visibility=public`；读取main目录metadata确认初始记忆文件及两处参考声音存在，声音blob SHA为同一值。只读取目录元数据，不把私密正文复制到新文档或测试素材。

建议优先由所有者决定将仓库转为私有，核对既有下载范围；未来公开版本使用匿名空模板与原创角色，真实资料改由私有导入。删除未来版本不能撤回旧下载；历史声音/记忆的清理、旧附件处理与必要的密钥轮换应单独决策。本次不修改远端权限、不重写 Git 历史、不删除现有材料。

在线证据：[仓库](https://github.com/sakura0925wsq111-cpu/toppet)、[角色目录元数据](https://api.github.com/repos/sakura0925wsq111-cpu/toppet/contents/characters/personal)、[声音目录元数据](https://api.github.com/repos/sakura0925wsq111-cpu/toppet/contents/assets/audio)。这些链接用于说明既有风险，不是本轮公开发布行为。

Whisper 工作树中有16个被跟踪模型文件、约712MB；`.gitattributes` 配有LFS规则。是否具备可重复的新机安装仍需验证，不能仅凭本机有模型认定能交付。


# 已移除的旧功能与历史资料

当前使用范围见 [大肥鱼实体桌宠](../README.md)。需要查阅清理前的代码时，可在 Git 中使用 `a4cd073`，例如 `git show a4cd073:laoshaozi.py`。

| 旧功能 | 清理前的实现位置 | 当前链路 |
| --- | --- | --- |
| Windows 桌宠和旧角色 | `laoshaozi.py`、`ui/`、桌面音频和状态管理模块 | 实体设备负责按键、屏幕表情和播放。角色素材文件保留，主机仍读取个人角色的 Qwen 配置。 |
| PetBrain 与 SQLite 记忆 | `core/`、`tools/text_chat.py`、`host_service/start.ps1` | QQ Bridge 与 DSH 管理大肥鱼的对话、人格与记忆。 |
| VoxCPM2、EdgeTTS、SoVITS | `audio/tts/` 下对应引擎及 `voice_bench/` | 硬件回复使用 Qwen3-TTS。PCM 数据类型和连续重采样移至 [audio/pcm.py](../audio/pcm.py)。 |
| PetBrain 分句编排、v1 HTTP 语音和 WebSocket v1 | `host_service/pipeline.py`、`/api/v1/voice`、旧设备协议 | 当前 [WebSocket v2](host-service.md#websocket-v2-流式协议) 用于录音，保留受鉴权保护的本机硬件回放接口。 |
| 旧固件整段录音、上传和 WAV 播放 | `serviceRecording`、`finishRecording`、`uploadRecording` 等 | 设备通过独立的采集、网络和播放任务收发 PCM。 |

[USB 注入、按键与音频诊断](../tools/README.md)仍可用于工程验收。诊断型 USB 命令默认关闭。

## 历史资料

- [2026-08-23 VoxCPM2 实测](latency-report.md)记录了旧链路 30 轮 PCM 注入。30 轮均完整播放，14 轮发生欠载，首声 P50 为 2549 ms、P95 为 3535 ms。
- [V2 审查](v2/01-current-audit.md)、[文本阶段架构](v2/03-architecture.md)、[验收与复现](v2/05-acceptance.md)记录了独立 PetBrain 和文本分身的开发。
- [系统架构旧版](architecture.md)和[早期产品规格](product-spec.md)记录了此前的通用桌宠方案。
- [QQ 陪伴接入方案](v2/10-qq-companion-integration-plan.md)和[共享上下文设计](v2/11-shared-memory-context.md)保留设计过程。当前实现见 [QQ Bridge 硬件接入](qq-bridge-hardware-chat.md)和[共享人格与记忆](shared-persona.md)。

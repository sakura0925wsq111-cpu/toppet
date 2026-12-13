# 旧功能、兼容入口与历史资料

当前使用范围见 [大肥鱼实体桌宠](../README.md)。本页记录源码库里仍可见的其他功能，供维护旧代码和查找历史测试时使用。

| 项目 | 源码或入口 | 与大肥鱼联动的关系 |
| --- | --- | --- |
| Windows 桌宠和旧角色 | [laoshaozi.py](../laoshaozi.py)、[ui/](../ui/)、[角色配置](../config/character_profiles.json) | 图形窗口、文本输入和旧角色对话属于独立应用。实体端仍复用个人角色包里的音色配置和表情素材。 |
| PetBrain 对话和 SQLite 记忆 | [core/pet_brain.py](../core/pet_brain.py)、[core/memory_store.py](../core/memory_store.py)、[tools/text_chat.py](../tools/text_chat.py)、[host_service/start.ps1](../host_service/start.ps1) | 旧桌面、命令行和 PetBrain 主机入口使用这套对话和记忆。大肥鱼的对话与记忆由 QQ Bridge 和 DSH 管理。 |
| VoxCPM2、EdgeTTS 和语音基准 | [VoxCPM2 声音服务](voxcpm2-voice.md)、[语音基准](v2/06-voice-benchmark.md) | 旧角色的声音后端及测试工具。大肥鱼的硬件回复使用 Qwen3-TTS。 |
| PetBrain 分句流式下发 | [播放窗口测试记录](v2/08-host-latency.md) | 属于 PetBrain 主机的播放方案。大肥鱼硬件路径采用 Qwen 整段合成与设备播放回报。两条路径会复用一部分音频和协议代码。 |
| v1 HTTP / WebSocket | [主机协议的 v1 兼容节](host-service.md#v1-兼容) | 主机仍注册兼容协议。大肥鱼实体端使用 WebSocket v2。 |
| 旧固件整段录音和 WAV 上传 | [固件源码](../firmware/toppet_pet/toppet_pet.ino)中的 `serviceRecording`、`finishRecording` 和 `uploadRecording` | 这三个函数当前只剩声明与定义。启动后由独立的采集和网络任务上传 PCM。 |
| USB 注入和性能脚本 | [硬件验收工具](../tools/hardware_acceptance.py)、[固件说明](../firmware/README.md#按键反馈与-usb-日志) | 供工程诊断与回归。USB 注入命令默认关闭，正常交互由实体按键触发。 |

## 历史资料

- [2026-08-23 VoxCPM2 实测](latency-report.md)记录了旧链路 30 轮 PCM 注入。30 轮均完整播放，14 轮发生欠载，首声 P50 为 2549 ms、P95 为 3535 ms。
- [V2 审查](v2/01-current-audit.md)、[文本阶段架构](v2/03-architecture.md)、[验收与复现](v2/05-acceptance.md)记录了独立 PetBrain 和文本分身的开发。
- [系统架构旧版](architecture.md)和[早期产品规格](product-spec.md)记录了此前的通用桌宠方案。
- [QQ 陪伴接入方案](v2/10-qq-companion-integration-plan.md)和[共享上下文设计](v2/11-shared-memory-context.md)保留设计过程；当前实现以 [QQ Bridge 硬件接入](qq-bridge-hardware-chat.md)和[共享人格与记忆](shared-persona.md)为准。

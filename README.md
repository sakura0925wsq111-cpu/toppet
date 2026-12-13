# TopPet

**ESP32-S3 实体 AI 桌宠：一个可打断、可观测、可实测的端到端流式语音系统。**

> **ESP32-S3 → 20 ms PCM → Faster Whisper → PetBrain 或 QQ Bridge → Qwen3-TTS 或 VoxCPM2 → I2S 播放**

![TopPet 实体样机](docs/assets/toppet-prototype.jpg)

TopPet 不是把聊天接口装进屏幕的 Demo。它把实体按键、麦克风、动画状态机、本地 ASR、流式 LLM、个性化 TTS、WebSocket 音频协议和 I2S 播放串成了一条真实硬件链路，并为每个阶段记录延迟、缓冲水位、会话与错误指标。

当前版本支持桌面对话、本地 PetBrain 文本和硬件入口，以及通过 QQ Bridge 接入大肥鱼的实体语音入口。下方 30 轮数据来自旧版 VoxCPM2 链路，供性能回归对照。

## 历史实测基线

测试于 2026-08-23 在 ESP32-S3 实体设备、Windows 主机和本地 VoxCPM2 服务上完成。30 轮分别注入 1、3、5 秒 PCM，覆盖完整的上传、识别、生成、合成和播放完成事件。

| 验收项 | 实测结果 | 判定 |
| --- | ---: | --- |
| 完整播放 | **30/30 轮** | 通过 |
| 崩溃 / 缓冲溢出 / PCM 乱序 / 迟到帧 | **0 / 0 / 0 / 0** | 通过 |
| 首声延迟 | **P50 2549 ms / P95 3535 ms** | 未通过目标 1500 / 2200 ms |
| 播放欠载 | **14/30 轮，共 251 次** | 未通过零欠载目标 |
| VoxCPM2 热态持续生成 | **RTF 1.071** | 未通过；生成慢于播放 |

这 30 轮证明了协议和会话链路的稳定性，不等同于 30 轮真人声学准确率测试。最终麦克风距离、识别准确率、扬声器听感、物理打断延迟和 8 小时长稳仍需专项验收。完整样本、环境与逐轮数据见 [低延迟实测报告](docs/latency-report.md)。

## 设备与主机

- **真实设备协议**：ESP32-S3 以 20 ms、640 字节的 `16 kHz / 16-bit / mono` PCM 帧持续上传；主机校验 `session_id` 和序号，对缺帧补静音，丢弃旧会话与乱序帧。
- **端到端流式编排**：PetBrain 路径按文字分句合成，并用连续 PCM 窗口向设备发送。QQ Bridge 路径先合成完整回复，再按音频进度推进字幕页。
- **可打断的状态机**：`IDLE → LISTENING → THINKING → TALKING → IDLE` 与会话生命周期绑定；新会话会取消旧推理并清空过期字幕和音频。
- **嵌入式并发**：采集、网络、播放和 UI 使用独立任务；设备按主机声明的音频窗口和字幕状态启动播放，并通过高低水位和 TCP 反压控制数据流。
- **可审计性能**：同时测量 ASR、LLM 首 token/首句、TTS 首块、设备首个 I2S 写入、RTF、欠载和缓冲水位，能定位瓶颈属于网络、模型还是设备播放端。

## 系统架构

```mermaid
flowchart LR
    subgraph Device["ESP32-S3 实体端"]
        Button["实体按键"] --> Capture["AudioCaptureTask<br/>20 ms PCM + seq"]
        Buffer["PCM 缓冲<br/>播放窗口与字幕同步"] --> Playback["AudioPlaybackTask<br/>I2S / ES8311"]
        UI["UiTask<br/>表情 + 字幕"]
    end

    subgraph Host["Windows 主机服务"]
        WS["WebSocket v2<br/>session / cancel / backpressure"]
        ASR["Faster Whisper<br/>CPU int8"]
        Chat["PetBrain / QQ Bridge<br/>各自的对话与记忆"]
        Resample["连续 PCM<br/>统一为 16 kHz 单声道"]
        State["状态机 + 延迟埋点"]
    end

    subgraph Voice["TTS 服务"]
        TTS["Qwen3-TTS / VoxCPM2<br/>角色音色"]
    end

    Capture -->|"toppet-host/v2"| WS --> ASR --> Chat --> TTS --> Resample -->|"WebSocket PCM"| Buffer
    State -. "状态 / 字幕 / 情绪" .-> UI
    WS <--> State
```

高算力推理全部在主机端完成；ESP32-S3 只承担确定性的采集、显示、网络与播放职责。这个边界让 ASR、LLM 或 TTS 可以独立替换，只要保持连续 PCM、音频格式头、首块流式输出和取消语义不变。

## 关键工程决策

### 1. 连续 PCM，而不是分块 WAV

每个 TTS 块都封装 WAV 头会制造边界噪声，也会让设备端解析变复杂。VoxCPM2 服务直接返回连续 `pcm_s16le`；主机保留重采样器状态，ESP32 收到的每个二进制块都属于同一条连续音频流。

### 2. 会话隔离优先于“尽量播放”

音频、字幕和状态事件都带会话 ID。取消后到达的旧模型回调会被丢弃；新一轮按键先清空旧缓冲，避免桌宠把上一轮回答接到新问题后面。

### 3. 不用扩大缓冲掩盖吞吐不足

2026-08-23 的 VoxCPM2 热态 RTF 为 1.071。主机窗口和设备低水位处理可以缓和到包抖动，持续吞吐仍取决于模型生成速度。

### 4. 故障必须能恢复

长连接实现 WebSocket ping/pong 和自动重连；TTS 生产线程通过队列与 HTTP 消费者解耦，客户端断开也会释放 GPU 锁；协议对缺帧、乱序、迟到帧和旧会话都有显式处理。

## 代码地图

| 目录 | 责任 |
| --- | --- |
| [`firmware/`](firmware/) | ESP32-S3 音频采集、WebSocket v2、I2S 播放、表情与字幕 |
| [`host_service/`](host_service/) | 主机 API、会话编排、流式管线、播放策略与延迟埋点 |
| [`audio/`](audio/) | Faster Whisper、Qwen3-TTS、VoxCPM2、EdgeTTS 与本地播放 |
| [`core/`](core/) | LLM 客户端、对话、人设和 SQLite 长期记忆 |
| [`systems/`](systems/) | 状态、情绪、角色映射和模型服务生命周期 |
| [`tests/`](tests/) | 协议、取消、重连、PCM 连续性、角色隔离与兼容性测试 |
| [`tools/`](tools/) | 文本对话、语音基准、角色检查和硬件验收 |

更详细的依赖方向见 [架构文档](docs/architecture.md)，产品需求、异常策略与 EVT/DVT/PVT 验收基线见 [产品规格](docs/product-spec.md)。

## 快速运行

开发环境以 Windows、PowerShell 和 Python 3.11 为基线。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:DEEPSEEK_API_KEY = "your-api-key"
```

在仓库根目录选择入口。桌面和文本入口使用本地 PetBrain；文本默认关闭自动采集记忆。

```powershell
python laoshaozi.py --character personal
python tools/text_chat.py
```

硬件主机入口按对话后端选择：

| 模式 | 命令 | 依赖 |
| --- | --- | --- |
| 本地 PetBrain | `powershell -ExecutionPolicy Bypass -File host_service/start.ps1` | 聊天 API、Whisper、角色 TTS |
| 大肥鱼与 QQ Bridge | `powershell -ExecutionPolicy Bypass -File start-companion.ps1` | 已配置的 QQ Bridge、DSH 和 Qwen 服务 |
| PetBrain 与 VoxCPM2 | `powershell -ExecutionPolicy Bypass -File start-qwen.ps1 -ChatBackend petbrain -VoiceBackend voxcpm` | 聊天 API、Whisper、VoxCPM2 |

用 `Invoke-RestMethod http://127.0.0.1:8765/health` 检查主机模式。QQ 入口沿用 D 盘部署目录，配置与依赖见 [QQ Bridge 接入说明](docs/qq-bridge-hardware-chat.md)。

连接微雪 `ESP32-S3-Touch-AMOLED-2.16` 后编译或烧录：

```powershell
powershell -ExecutionPolicy Bypass -File firmware\build_and_upload.ps1 -CompileOnly
powershell -ExecutionPolicy Bypass -File firmware\build_and_upload.ps1 -Port COM5
```

克隆音色使用独立模型运行环境和本地参考资料。参见 [Qwen 接入记录](docs/qwen-voice.txt)、[VoxCPM2 声音服务](docs/voxcpm2-voice.md)、[主机协议](docs/host-service.md) 和 [固件构建与配网](firmware/README.md)。

## 验证

```powershell
python -m pip install pytest pyserial
python -m pytest -q
python tools/check_character.py

# 连接实体设备后复跑 30 轮注入式验收
python tools/hardware_acceptance.py `
  --port COM5 --rounds 30 --durations 1 3 5 --inject `
  --output artifacts/hardware-acceptance.json
```

自动化测试覆盖对话和记忆、角色隔离、语音适配、PCM、字幕、取消和重连。Windows 上将仓库放在 C 盘时，可用 `--basetemp D:/toppet-test-tmp` 为音频诊断用例指定数据盘上的专用测试目录。注入式验收需连接开启相应测试功能的设备；真实按键、屏幕同步、主机首声与扬声器听感另外记录。

## 历史性能目标与待验收项

| 优先级 | 当前边界 | 完成标准 |
| --- | --- | --- |
| P0 | LLM 首句 P95 2016 ms | 更低延迟端点、本地小模型或可靠 partial ASR |
| P0 | VoxCPM2 热态 RTF 1.071 | 持续 RTF < 1，目标 < 0.7；30 轮零欠载 |
| P1 | 物理打断缺少毫秒级硬件证据 | 设备回传 `playback_aborted` 时间戳并实测 |
| P1 | 声学、续航、温升和 8 小时长稳未完成 | 使用最终外壳与扬声器完成整机验收 |

## 公开发布状态

当前仓库仍是 EVT 工程快照，不应被表述为量产或生产可用产品。正式公开发布前还需要：

- 为源代码选择项目级 `LICENSE`；在此之前不能假定代码已获开源授权。
- 用原创或已授权角色替换 `shinchan` 等展示素材，并确认参考音频的授权范围。
- 通过 `THIRD_PARTY_NOTICES.md` 分开说明代码、原创素材、第三方素材和模型许可证。
- 将 Whisper 权重从仓库主体移出，改为安装脚本按需下载。
- 发布包含实体样机视频、硬件/模型版本和指标表的 GitHub Release。

## 文档索引

- [V2 现状审查](docs/v2/01-current-audit.md)、[产品定义](docs/v2/02-product-definition.md)、[架构](docs/v2/03-architecture.md)、[路线](docs/v2/04-roadmap.md)、[验收](docs/v2/05-acceptance.md)：私人 AI 分身的文本阶段改造、私有人格导入与记忆管理；历史硬件指标仍作为旧基线。文本入口为 `python tools/text_chat.py`，不需要 ESP32、GPU 或桌面界面。
- [阶段2语音测试](docs/v2/06-voice-benchmark.md)：safe-prefix兼容修复，`python tools/benchmark_voice.py` 统一ASR/TTS入口；默认明确使用测试替身，真实GPU、真机与声音盲评分别验收。
- [VoxCPM2 3/4 steps实测](docs/v2/07-voxcpm2-baseline-ab.md)：同一原声音的30次真实GPU配对数据、长句和主机整句等待诊断；设备首声与真人盲评仍未验证。
- [主机首段下发改造](docs/v2/08-host-latency.md)：保留3 steps与原声音，修复delta相关分句，使用现有v2准确PCM窗口将同轮小delta首下发中位数从2.375秒降到1.506秒；固件未改、真机未验收。
- [固件按键反馈修复](docs/v2/09-firmware-input-response.md)：按键日志非阻塞、断开期丢帧与上传取消的处理；真机验收仍待补。
- [QQ Bridge 硬件接入](docs/qq-bridge-hardware-chat.md)和[共享人格与记忆](docs/shared-persona.md)记录了现有实现和历史验证。[接入方案](docs/v2/10-qq-companion-integration-plan.md)保留规划时的里程碑。
- [共享上下文设计](docs/v2/11-shared-memory-context.md)记录 QQ 与设备近期窗口的目标数据契约。PetBrain 本地记忆的存储与操作见 [V2 架构](docs/v2/03-architecture.md)。
- [测试方案](docs/v2/12-test-plan.md)：L0 契约 / L1 集成 / L2 性能 / L3 真机 / L4 故障长稳 / L5 体验六层，含 45 条契约与集成用例、真机与长稳清单、指标门槛、最小回归集与红线；尚未执行。

- [低延迟实测报告](docs/latency-report.md)：30 轮原始指标、环境、失败分析
- [产品规格](docs/product-spec.md)：使用场景、状态规范、硬件基线、验收定义
- [系统架构](docs/architecture.md)：模块边界与依赖方向
- [主机服务](docs/host-service.md)：HTTP/WebSocket 协议与音频格式
- [VoxCPM2 声音](docs/voxcpm2-voice.md)：本地声音服务、参考音频与验证
- [硬件检查清单](docs/hardware-checklist.md)：采购、装配与安全验收

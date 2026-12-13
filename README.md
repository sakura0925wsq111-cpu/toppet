# TopPet · 大肥鱼实体桌宠

TopPet 是大肥鱼的实体语音入口。按住 ESP32-S3 桌宠的实体键说话，松开后，大肥鱼通过桌宠的扬声器回复，屏幕同步显示字幕和表情。

![TopPet 实体样机](docs/assets/toppet-prototype.jpg)

## 当前功能

- **按键语音对话**。设备通过 WebSocket v2 上传录音，Windows 主机用独立进程中的 Whisper small 转写，QQ Bridge 将文字交给大肥鱼的 DSH 会话。
- **共用人格和记忆**。绑定用户的 QQ 私聊与实体语音共用人格和个人记忆。两端各有自己的执行会话，经桥接共享近期上下文。
- **语音、字幕和表情**。主机用 Qwen3-TTS 合成回复，缓冲完整音频后下发长字幕分页与连续 PCM。设备报告完整播放后，桥接将回复纳入共享上下文。
- **中断与诊断**。再次按键可中断本轮播放，主机丢弃该轮的迟到数据。日志记录识别、合成、首包、设备起播与播放完成。

```mermaid
flowchart LR
    Input["ESP32-S3 实体按键与麦克风"] -->|WebSocket v2| ASR["TopPet 主机 · Whisper"]
    ASR --> Bridge["QQ Bridge · 大肥鱼人格、记忆"]
    QQ["绑定用户的 QQ 私聊"] <--> Bridge
    Bridge <--> DSH["DeepSeek Harness"]
    Bridge --> TTS["TopPet 主机 · Qwen3-TTS"]
    TTS -->|连续 PCM、字幕与表情| Output["ESP32-S3 扬声器与屏幕"]
    Output -->|播放完成回报| Bridge
```

## 启动

使用配置好的 Windows 主机、QQ Bridge、DSH 和 Qwen fast 运行环境。设备与主机通过局域网或电脑热点通信。在本仓库根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File start-companion.ps1
Invoke-RestMethod http://127.0.0.1:8765/health
```

主机健康接口应显示 `chat_backend=qq-bridge`。本机 Qwen 模型、音色和 Python 环境要求见 [接入说明](docs/qq-bridge-hardware-chat.md)，编译、烧录和配网见 [固件说明](firmware/README.md)。

## 验证

历史真机已验证实体按键语音经大肥鱼回复，并由设备回报完整播放。启用共同人格后的 6 轮普通对话，从松键到设备首次写入 I2S 平均 7.16 秒。该时间来自设备回报。实时 QQ 收发、物理打断延迟和设备长稳仍需随当前部署复测。 [共享人格验证记录](docs/shared-persona.md) · [延迟优化记录](docs/latency-optimization-2026-10-29.md)

```powershell
python -m pip install -r requirements.txt pytest
python -m pytest -q tests/test_bridge_pipeline.py tests/test_hardware_control.py tests/test_hardware_caption_pages.py tests/test_qwen_buffered_decode.py
```

## 文档

- [QQ Bridge 硬件接入与启动](docs/qq-bridge-hardware-chat.md)
- [共享人格与记忆](docs/shared-persona.md)
- [TopPet 主机协议](docs/host-service.md)
- [固件构建、烧录与配网](firmware/README.md)
- [已移除功能与历史资料](docs/legacy-features.md)

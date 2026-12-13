
# TopPet 开发与硬件诊断

从仓库根目录运行工具。主机依赖见 [requirements.txt](../requirements.txt)。

| 工具 | 用途 | 额外依赖 |
| --- | --- | --- |
| `check_character.py` | 检查角色素材和表情映射 | |
| `generate_gifs.py` | 从角色 PNG 生成 GIF，到 `artifacts/generated_gifs/` | |
| `benchmark_asr.py` | 用本地样本测 Whisper 识别 | |
| `smoke_qwen.py` | 用输入 WAV 检查本地 Whisper 和 Qwen 缓冲合成，输出 WAV 和 JSON | 已运行的 Qwen 服务 |
| `verify_firmware_input.py` | 检查实际按键计数和固件反馈 | `pyserial` |
| `hardware_acceptance.py` | 检查按键、播放事件和硬件链路 | `pyserial`、`pyaudio`、`pycaw` |
| `audio_quality_report.py` | 对比采集与合成阶段的 PCM | |
| `start_hardware_hotspot.ps1` | 启动用于设备联调的 Windows 热点 | Windows PowerShell 5.1 |

`hardware_acceptance.py --inject` 依赖启用了 USB 测试命令的工程固件。正常版本可用实体按键和只读 `DIAG`。参见 [固件验收说明](../firmware/README.md#按键反馈与-usb-日志)。

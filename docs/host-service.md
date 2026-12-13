# TopPet 主机服务

主机接收 ESP32 的录音，用 Whisper small 转写，并把文字交给大肥鱼的 QQ Bridge。桥接负责会话、绑定用户、人格和记忆。主机负责 Qwen3-TTS、字幕及设备协议。

## 启动

在仓库根目录运行，设备配网使用主机局域网地址：

```powershell
powershell -ExecutionPolicy Bypass -File start-companion.ps1
Invoke-RestMethod http://127.0.0.1:8765/health
```

检查健康接口的 `chat_backend=qq-bridge`。服务依赖和设备绑定见 [QQ Bridge 接入](qq-bridge-hardware-chat.md)。PetBrain 和 VoxCPM2 的旧入口见 [旧功能与兼容入口](legacy-features.md)。

## WebSocket v2 流式协议

连接地址仍为 `ws://<主机 IP>:8765/ws`。设备启动后建立一次连接，在多轮会话间
保持连接；断线后每秒重试，并在成功后重新发送 `hello`。协商消息如下：

```json
{
  "type": "hello",
  "protocol": "toppet-host/v2",
  "device_id": "top-pet-01",
  "audio": {
    "format": "pcm_s16le",
    "sample_rate": 16000,
    "channels": 1,
    "bits_per_sample": 16,
    "frame_ms": 20
  }
}
```

主机返回 `hello_ack`，其中 `protocol` 必须为 `toppet-host/v2`。按下 GPIO18 后设备
立即发送：

```json
{"type":"listen_start","session_id":"设备生成的唯一 ID"}
```

每个麦克风帧由一条元数据事件和紧随其后的一个 WebSocket 二进制帧组成。二进制帧
本身恰好是 640 字节，即 320 个 little-endian int16 样本：

```json
{"type":"mic_frame","session_id":"同一 ID","sequence":0,"bytes":640}
```

WebSocket 保证元数据和二进制帧的顺序。主机检查 `session_id`、长度及递增
`sequence`；缺帧会发出 `PCM_SEQUENCE_MISMATCH` 并插入等长静音，重复/倒序帧会
丢弃。松开按键后，在最后一个二进制帧之后发送：

```json
{"type":"listen_stop","session_id":"同一 ID"}
```

### 大肥鱼回复下行

Whisper 完成转写后，主机发送 `stt_final`，并将录音会话与文字提交 QQ Bridge。桥接的硬件回复回到同一个设备会话。

主机先缓冲整段 Qwen 语音，再配合 `response_ui` 发送字幕、情绪和 `tts_audio`。每条 `tts_audio` 元数据后紧跟同长度的裸 PCM 二进制帧，格式为 16 kHz、16-bit、单声道。字幕页按实际 PCM 长度分配到播放序号。收到设备的完整播放回报后，桥接才将回复纳入共享对话。详见 [QQ Bridge 回复、字幕与取消](qq-bridge-hardware-chat.md#回复字幕与取消)。

所有会话事件都带 `session_id`。设备和主机均只接收当前会话的字幕、表情和音频，
因此断线残留或被打断会话的迟到帧不会进入新会话。打断消息为：

```json
{"type":"abort","session_id":"当前 ID"}
```

设备先本地清空播放环形缓冲并静音，再通知主机；主机协作取消 LLM/TTS 并返回
`cancelled`。`error` 包含 `code`、`message` 和对应 `session_id`。空 ASR 使用
`INVALID_AUDIO_OR_TRANSCRIPT`；服务内部错误使用 `HOST_PIPELINE_ERROR`。连接空闲时
设备可发送 `ping`，主机返回 `pong`。

## v1 兼容

未声明 `protocol: toppet-host/v2` 的连接继续走 `toppet-host/v1`：`audio_start` 后
上传一个或多个 PCM 二进制块，以 `audio_end` 结束；主机完成整轮处理后发送
`audio_start`、完整 WAV 二进制分片和 `audio_end`。v1 是诊断/回退路径，不具备首句
流式延迟优势。HTTP `POST /api/v1/voice` 和 `POST /api/v1/cancel/<session_id>` 同样
保留。

### HTTP 单次接口

`POST /api/v1/voice`

请求体支持两种形式：

- `audio/wav`：WAV 必须是 16kHz、16bit、单声道。
- `application/octet-stream`：裸 little-endian PCM，默认同样是 16kHz、16bit、单声道。

可选请求头：

```text
X-Top-Pet-Device-Id: toppet-evT-01
X-Top-Pet-Session-Id: <唯一会话 ID>
X-Top-Pet-Sample-Rate: 16000
X-Top-Pet-Channels: 1
X-Top-Pet-Bits: 16
```

返回 JSON 包含 `transcript`、`emotion`、`reply`、`audio_format` 和 `audio_base64`。此接口保留给旧主机及诊断工具。

## 延迟日志与查询

主机所有阶段使用单调时钟记录 `session_id`、`device_id`、`duration_ms`、序号和缓冲
水位。查询原始记录及 P50/P95：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v2/latency
```

设备通过串口输出同格式的 `[LATENCY]` 行，包括按键按下/松开、首/末麦克风帧、首个
TTS 帧、首个 I2S 写入、欠载和播放完成。两端均不使用墙上时钟计算单机阶段耗时。

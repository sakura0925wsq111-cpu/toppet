# TopPet 主机服务

主机接收 ESP32 的录音，用 Whisper small 转写，并把文字交给大肥鱼的 QQ Bridge。桥接负责会话、绑定用户、人格和记忆。主机负责 Qwen3-TTS、字幕及设备协议。

## 启动

在仓库根目录运行，设备配网使用主机局域网地址：

```powershell
powershell -ExecutionPolicy Bypass -File start-companion.ps1
Invoke-RestMethod http://127.0.0.1:8765/health
```

检查主机健康接口的 `chat_backend=qq-bridge` 和 `tts_delivery_mode=buffered`。Qwen 默认使用 fast，服务就绪后 `http://127.0.0.1:9891/health` 会返回 `inference_backend=fast` 与 `decoder_mode=full-context-prefix`。服务依赖和设备绑定见 [QQ Bridge 接入](qq-bridge-hardware-chat.md)。已移除的功能见 [历史功能记录](legacy-features.md)。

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

每轮录音最多 30 秒，对应 1500 帧、960000 字节。主机在填补序号缺口之前检查上限，超过上限时返回 `RECORDING_TOO_LONG` 并丢弃该轮。超过 10 秒的语音使用更长的解码上限，短句仍使用原有参数。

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

## 回放控制

QQ Bridge 经本机回放接口下发回复。控制接口只接受回环地址和绑定配置中 `hostTokenFile` 对应的 Bearer 凭据。开发和诊断环境可显式设置 `TOPPET_CONTROL_TOKEN_FILE`。

| 接口 | 用途 |
| --- | --- |
| `GET /api/control/devices` | 查看连接设备 |
| `POST /api/control/speak` | 接受设备发声请求 |
| `GET /api/control/actions/{action_id}` | 查询本轮进度及播放完成状态 |
| `POST /api/control/stop` | 停止指定动作 |

## 延迟日志与查询

主机所有阶段使用单调时钟记录 `session_id`、`device_id`、`duration_ms`、序号和缓冲
水位。查询原始记录及 P50/P95：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v2/latency
```

主机启动时建立 QQ Bridge 的 HTTP 客户端，各轮共享连接池，并按轮读取网关凭据。
`bridge_accepted.duration_ms` 记录从识别完成到收到桥接受理结果的时间，包含向设备发送转写事件、读取凭据和本地请求往返。同一会话下，`bridge_accepted` 到 `bridge_reply_received` 的时间差包含模型回复和工具调用。
`reply_pcm_ready.duration_ms` 记录本轮开始合成到完整设备音频就绪的耗时。

设备通过串口输出同格式的 `[LATENCY]` 行，包括按键按下/松开、首/末麦克风帧、首个
TTS 帧、首个 I2S 写入、欠载和播放完成。两端均不使用墙上时钟计算单机阶段耗时。

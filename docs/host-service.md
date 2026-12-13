# TopPet 主机服务

主机服务为 ESP32 提供语音识别、对话、角色语音、字幕和会话控制。PetBrain 模式在本地编排对话与 SQLite 记忆；QQ Bridge 模式将对话交给桥接，由桥接管理绑定用户、人格和上下文。

## 启动

在项目根目录启动 PetBrain 主机：

```powershell
powershell -ExecutionPolicy Bypass -File host_service\start.ps1
```

已配置 QQ Bridge 和 DSH 时，可改用仓库根目录的 `start-companion.ps1`。它默认使用 QQ Bridge 和 Qwen。详见 [QQ Bridge 接入](qq-bridge-hardware-chat.md)。

启动后检查 `chat_backend` 和相关就绪状态：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health
Invoke-RestMethod http://127.0.0.1:8765/api/v1/info
```

当当前角色使用 VoxCPM2 时，主机服务会自动检查 `127.0.0.1:9890`，在需要时
启动并预热本地 VoxCPM2 服务，确认声音服务就绪后再接受硬件请求。主机退出时只会
关闭由自己启动的 VoxCPM2 进程；如果使用的是已经手动启动的服务，则不会关闭它。

如需调试或改用外部服务，可以关闭自动启动：

```powershell
$env:TOPPET_VOXCPM_AUTOSTART = "0"
powershell -ExecutionPolicy Bypass -File host_service\start.ps1
```

默认最多等待 180 秒，可以通过 `TOPPET_VOXCPM_STARTUP_TIMEOUT` 调整。

启动脚本的 PetBrain 模式默认使用 CPU int8 的 Whisper base。QQ Bridge 默认使用独立进程中的 Whisper small。当前 personal 角色默认使用 Qwen fast；使用 `start-qwen.ps1 -ChatBackend petbrain -VoiceBackend voxcpm` 可选择 VoxCPM2。EdgeTTS 仍用于对应角色。

## HTTP 单次接口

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

返回 JSON 包含 `transcript`、`emotion`、`reply`、`audio_format` 和 `audio_base64`。单次 HTTP 适合电脑端诊断和联调；实体端优先使用 WebSocket。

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

PetBrain 模式按文字分句合成，连续 PCM 达到配置窗口或收到结束标记后下发。默认 fast Qwen 首个和后续窗口均为 20480 字节（640 ms 音频），其他默认窗口为 40960 和 25600 字节。以下示例中文字边界与播放窗口可以交错：

```text
stt_final
emotion
tts_start
tts_sentence_start(sequence)
response_ui(sequence)
tts_sentence_ready(sequence, bytes, unit="pcm_window", stream_offset)
tts_audio(sequence, bytes) → 紧随一个裸 PCM 二进制帧（可重复多次）
tts_sentence_end(start_sequence, end_sequence)
...后续文字边界和PCM播放单元...
reply
tts_stop
```

`tts_audio` 的 PCM 固定为16kHz、16bit、单声道，没有WAV头；块长以`bytes`为准，不要求每个下行块都是640字节。上行`mic_frame`仍固定20ms/640字节。新窗口路径的二进制包不超过4096字节，序号在整个会话中连续递增。

`tts_sentence_ready` 这个历史名称表示“下一段PCM播放范围已经准备好”：`bytes`必须等于随后实际发送的连续PCM长度。最终尾段按实际长度发送。一个单元可跨文字分句，一段文字也可对应多个单元。`unit`和`stream_offset`是可忽略的附加描述，消息类型和必需字段未变，固件按 `stream_written + bytes` 确定当前范围的结束位置。

文字边界仍由`tts_sentence_start/end`独立表示；`tts_sentence_start.sequence`与`response_ui.sequence`对应这段文字的真实首个音频包。固件仍按现有播放游标和提前四包规则应用字幕；真实视觉同步时间未验收，不能把“四包”一概写成80ms。主路径使用 480×140 RGB565 气泡，旧 `subtitle` 一位蒙版仍可兼容。

首单元表示音频长度，不是固定墙钟等待。固件根据已声明范围是否收齐来启动/续播，还包含UI同步等设备步骤；本轮未核对设备实际已烧录版本或测扬声器首声。可用`HostPipeline(..., playback_window_bytes=None)`回退整句调度；旧`safe_tts_prefix_bytes`仍仅供不发设备就绪记录的PCM sink实验。PetBrain 路径的历史数据见[主机延迟改造报告](v2/08-host-latency.md)。

QQ Bridge 的回复由硬件通道下发。主机先合成并缓冲整段音频，再根据实际 PCM 长度发送字幕页。设备回传完整播放状态后，桥接才把该回复纳入共享对话。详见 [QQ Bridge 回复、字幕与取消](qq-bridge-hardware-chat.md#回复字幕与取消)。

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

## 延迟日志与查询

主机所有阶段使用单调时钟记录 `session_id`、`device_id`、`duration_ms`、序号和缓冲
水位。查询原始记录及 P50/P95：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v2/latency
```

设备通过串口输出同格式的 `[LATENCY]` 行，包括按键按下/松开、首/末麦克风帧、首个
TTS 帧、首个 I2S 写入、欠载和播放完成。两端均不使用墙上时钟计算单机阶段耗时。

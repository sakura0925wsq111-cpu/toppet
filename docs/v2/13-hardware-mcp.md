# DSH 操作 TopPet 硬件：第一阶段实现

日期：2026-10-28 至 2026-10-29。范围：让现有 DSH 通过 MCP 查询设备、提交语音输出、查询结果、停止动作。QQ 用户绑定、设备输入进入 DSH、跨渠道上下文同步属于后续阶段。

## 已实现的链路

DSH → `qq-bridge/src/mcp-toppet.js` → 本机 TopPet HTTP 控制接口 → Qwen 克隆声音 → 既有 WebSocket v2 PCM 协议 → ESP32。

语音输出直接使用现有 TTS 适配器、重采样和 `PlaybackWindowWriter`；这一条路径不调用 `PetBrain` 或聊天模型。现有按键语音对话路径仍保留，本阶段尚未把它改为 DSH 输入。

### MCP 工具

| 工具 | 行为 |
| --- | --- |
| `device_status` | 返回本地配置允许的在线设备、固件远程控制能力和忙碌状态 |
| `device_speak` | 输入设备、文字、表情、请求编号；合成并下发音频，返回动作编号 |
| `device_action` | 查询动作是否合成中、播放中、等待确认、完成、取消或失败 |
| `device_stop` | 停止一个指定动作，不取消 DSH 会话 |

每次语音最多 120 个字符。`request_id` 用于进程内幂等：重试同一个请求复用编号；修改参数后复用编号会被拒绝。最多保留 128 个动作；主机重启或记录被淘汰后不承诺幂等，不得自动重播旧动作。

HTTP 路由：`GET /api/control/devices`、`POST /api/control/speak`、`GET /api/control/actions/{action_id}`、`POST /api/control/stop`。只接受本机回环来源和本机令牌，不信任 X-Forwarded-For。MCP 配置只允许字面回环 HTTP 地址和明确的设备清单。令牌保存在忽略的运行目录，不进入提示词或工具结果。

### 固件协议

设备在 hello 中声明 `capabilities: ["remote_control_v1"]`。主机下发 `control_start(session_id)`；固件通过输入任务判断当前是否空闲，返回 `control_ready(status=ready|busy)`。只有 ready 后主机才启动 TTS。

固件接受新会话后继续复用 `tts_start`、`response_ui`、`tts_sentence_ready`、`tts_audio`、`tts_stop`。按键仍优先在本地中止播放；迟到音频不能重新激活取消的会话。旧固件没有能力声明时，工具明确返回 `FIRMWARE_UPGRADE_REQUIRED`，不借用旧会话编号绕过检查。

`accepted` 仅代表接受任务；生成完音频也不等于实际播完。只有本次完整音频下发后，设备回报对应会话的 `playback_finished`，才返回 `completed` 和 `playback_confirmed=true`。断线、超时、按键或工具取消不记为播放完成。

网络配置有显式的一次迁移机制：仅当私有 `net_config.h` 定义 `TOPPET_NETWORK_CONFIG_REVISION`，且该值与 NVS 中的版本不同，才应用编译的网络参数。解决更新默认配置后仍被旧 NVS 配网覆盖的问题；之后通过设备配网页修改的配置仍然有效，直到再次明确修改版本号。

## 本机安装与运行

MCP 源码位于 `D:\dafeiyu\qq-bridge\src\mcp-toppet.js`。配置为同目录仓库根的 `toppet.local.json`（已加入忽略清单），默认主机 `http://127.0.0.1:8765`，允许设备 `top-pet-01`。

安装脚本只追加独立标记区块，不替换现有 QQ MCP 和预设：

```powershell
Set-Location D:\dafeiyu\qq-bridge
& 'D:\node js\node.exe' scripts/setup-toppet-mcp.mjs --host-root D:/toppet-v2-text-20261022 --profile desktop
```

安装到 `~/.dsh/profiles/desktop/cordis.patch.yml`，命名空间为 `mcp__toppet__*`。当前 DSH 已实际启动该 MCP 进程。普通 DSH 会话可用；QQ `qq-chat` / `qq-chat-v2` 的执行期白名单未放开硬件工具，符合本阶段无需从 QQ 操作硬件的范围。

主机：

```powershell
Set-Location D:\toppet-v2-text-20261022
.\start-qwen.ps1 -Mode host -VoiceBackend qwen -QwenRuntime fast
```

已有主机占用 8765 时不能重复启动。工作目录须使用 V2 工作树；`D:\toppet\start-qwen.ps1` 也已在之前的工作中转发到这里。

固件使用新增脚本，自动寻找本工作树或相邻 `toppet` 中的既有工具链。默认只编译；加 `-Upload -Port COM5` 才上传应用固件，保留设备已有 LittleFS 素材。刷机前先核对当前网络与串口，不直接使用可能缺少工具链且会重刷全部素材的旧脚本。

```powershell
Set-Location D:\toppet-v2-text-20261022
.\firmware\build_hardware_control.ps1
# 确认设备已连接、net_config.h 已正确配置后：
.\firmware\build_hardware_control.ps1 -Upload -Port COM5
```

## 验证记录

- 相关 Python 回归：71 passed，另有 4 subtests passed。包含 WebSocket 完整音频传输、无需调用大脑、旧固件拒绝、身份验证、LAN 拒绝、去重、忙碌、断线、缺少播放确认、按键和流中停止。
- 真实 stdio MCP 测试：四个工具可握手、发现和调用；本地 HTTP 鉴权、设备清单、参数、停止前校验和回环限制通过。
- 真实 MCP → 实际主机 → 实际 Qwen → 模拟设备：收到 151040 字节 16kHz 单声道 PCM，即 4.72 秒音频；未伪造播放完成，结果保持 `awaiting_playback`，随后停止为 `cancelled`。
- 真实 DSH / DeepSeek：余额问题处理后重试成功，模型实际调用 `mcp__toppet__device_status` 和 `mcp__toppet__device_speak`；设备列表为空，后者如实返回 `409 DEVICE_OFFLINE`。没有发生 QQ 发送或查询其他聊天历史。
- 设备接入后，真实 MCP → Qwen → ESP32：181760 字节 PCM，即 5.68 秒音频，回报 `first_i2s_write` 和 `playback_finished`，动作 `completed / playback_confirmed=true`。
- 最终真实 DeepSeek → MCP → Qwen → ESP32：模型实际调用两个硬件工具，下发“硬件工具已连接。”；79360 字节 PCM，即 2.48 秒音频，设备回报 I2S 开始和播放完成，动作 `completed / playback_confirmed=true`。
- 新固件已编译并上传 COM5，通过刷写哈希校验。程序存储使用 1129663 字节，全局变量使用 96324 字节。构建产物在同一证据目录的 `firmware-build/` 中；原有工具链通过相邻 `D:\toppet` 工作区复用。
- 以上证明设备音频输出链路完成；人耳听感、屏幕观感、物理按键打断需用户现场确认。本轮未进行声学测量或长期运行验收。

证据在 `artifacts/hardware-mcp-20261028/`：`implementation-result.json`、`dsh-live-probe.json`（早期离线测试）、`dsh-hardware-live.json`（最终真实模型和设备）、`physical-hardware-live.json`（真实 MCP 与设备）、`mcp-qwen-smoke.json` 和 `.wav`（模拟接收端）、主机日志和改动前备份。主机日志中的退出码 -1 来自本次更新时结束旧主机进程；更新后的主机健康接口和硬件接口已重新检查通过。

测试命令：

```powershell
Set-Location D:\toppet-v2-text-20261022
& D:\toppet\.venv\Scripts\python.exe -m pytest -q tests/test_hardware_control.py tests/test_host_service.py tests/test_host_playback_windows.py tests/test_streaming_pipeline.py tests/test_firmware_expression_ui.py
Set-Location D:\dafeiyu\qq-bridge
& 'D:\node js\node.exe' scripts/test-toppet-mcp.mjs
```

`scripts/verify-toppet-dsh.mjs` 会创建并清理独立 DSH 验证会话，使用现有 DeepSeek 账户，产生模型调用；运行时以 `DSH_BASE_URL` 指向当前实际后端端口，不能继续使用旧 QQ 配置中的陈旧端口。

`scripts/smoke-toppet-hardware.mjs` 使用真实 Qwen 和模拟设备，禁止在相同设备已经在线时运行；它不发送 `playback_finished`。不会作为真机验收证据。

## 网络排查与接入

用户已将 ESP32-S3 接入 COM5，新固件已上传并通过刷写哈希校验。另有旧 NVS 的私有备份 `device-nvs.before.bin`，设备原有 LittleFS 表情素材未重刷。

电脑要求继续连接 ZMGY。当前扫描到的该网络接入点为 5GHz；ESP32-S3 无线硬件支持 2.4GHz，无法通过改固件增加 5GHz。手机热点与电脑原 Wi-Fi 是不同网络，没有路由或中继时不能直接连电脑主机。

经用户选择，已在电脑开启 **TopPet-Host / 2.4GHz** 移动热点，电脑继续通过 ZMGY 上网。Windows 网关为 `192.168.137.1`，主机服务仍监听 `0.0.0.0:8765`；桌宠配置指向该网关。热点密码保存在忽略目录 `hotspot.current.private.json`，原热点配置保存在 `hotspot.before.private.json`，不写入此文档。

开启脚本必须通过 Windows PowerShell 5.1 运行，脚本会备份旧配置、检查 2.4GHz 支持、开启热点并识别虚拟网卡网关；已有热点活动时拒绝覆盖配置：

```powershell
& 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -NoProfile -ExecutionPolicy Bypass -File D:\toppet-v2-text-20261022\tools\start_hardware_hotspot.ps1
```

首次实机验收：DSH 查询在线 → 调用短句播放 → 查询真实完成 → 播放中停止 → 断线重连不补播 → 确认字幕与表情。真实播放通过前，不宣称真机验收完成；人耳听感和物理按键体验仍需现场确认。

### 本机代理兼容限制

本轮已做对照：电脑热点开启且 Mihomo TUN 开启时，电脑到 DeepSeek 的 HTTPS 握手被重置；关闭热点后立即恢复。更改出站接口或切换 System 堆栈未解决，均已恢复原配置。热点开启、TUN 关闭、保留现有 HTTP 代理时，HTTPS 与真实模型调用恢复，且实体设备播放完成。

因此当前测试组合为：**ZMGY 上网 + TopPet-Host 2.4GHz 热点 + HTTP 代理保留 + TUN 暂关**。没有修改代理订阅或持久配置文件；原出站接口为空（自动），原堆栈 gVisor 已恢复。TUN 原配置备份在忽略目录 `proxy-tun.before.json`。

用户已确认关闭 TUN，保留上述可用组合。用户在测试时不在设备旁边，因此尚未确认人耳听感和屏幕观感；不能把设备回报播放完成写成人工听看验收完成。

如果恢复原来的 TUN 开启状态，应先关闭电脑热点；同一路由器提供 2.4GHz、或其他可让设备与电脑互通的局域网方案，可以避免依赖电脑热点。电脑留在 ZMGY、设备单独连接手机热点，没有额外路由或中继时不能互通。

关闭本次电脑热点可运行同一脚本加 `-Stop`；之后在代理软件恢复 TUN。重新启动热点会复用 TopPet-Host 的已配置密码，避免设备因密码变化离线。

## 回到设备旁边后复测

保持电脑热点和 TopPet 主机运行，在 DSH 普通会话中输入：“使用桌宠工具，让 top-pet-01 说一句‘你好，我已经接上硬件了’，然后查询播放结果。”模型应使用 `mcp__toppet__device_status`、`device_speak`、`device_action`；最终以 `playback_confirmed=true` 和现场声音、字幕及表情共同判断。

这不涉及 QQ 用户绑定，也不会把设备麦克风输入改接 DSH。硬件输入、统一人物关系与 QQ 对话上下文是下一阶段工作。

恢复方式：DSH 配置移除 `toppet hardware MCP BEGIN/END` 区块可卸载该工具，保留其余 QQ 配置；主机与固件有改动前备份。运行令牌和已有角色、记忆、模型文件无需清理。

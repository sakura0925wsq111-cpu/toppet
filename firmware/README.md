# TopPet ESP32-S3 固件

目标硬件：微雪 `ESP32-S3-Touch-AMOLED-2.16`，480×480 CO5300 AMOLED、
16MB Flash、8MB OPI PSRAM。
主板型号中的 `Touch` 仅表示硬件自带电容触摸；TopPet 产品不启用触摸交互，屏幕只负责显示，用户输入由实体按键完成。

当前固件会把 `assets/characters/personal/` 中的 20 个 GIF 表情全部转换为板载资源。
待机时以 `NEUTRAL` 为基线，并按固件中的预设权重和时间范围异步播放短暂的生活化
表情；主机回复会独立驱动情绪表情，语音播放不会等待表情动画，播放结束回到
`NEUTRAL`。
角色显示在屏幕下方，顶部显示带圆角和尾巴的白色中文对话气泡。设备保留默认、
倾听和思考三个本地交互状态；默认状态不显示固定文案。主机回复由电脑渲染为压缩字幕蒙版，显示真实回复正文，
不再复用表情资源中预制的固定句子。
动画采用 RGB565 调色板/RLE 编码，存储在 LittleFS 分区中。
启动时会把20个表情的首帧、默认/倾听/思考三套完整动画和两个回答动画槽以8位
调色板索引形式缓存到PSRAM。回答情绪先使用常驻首帧立即切换，四帧动画由低优先级
`ExpressionDecodeTask` 后台准备；UI使用8×8脏块合并刷新和80MHz QSPI，字幕蒙版
相同时不重复绘制。回答表情和字幕作为一个UI事务处理，首句在UI完成后才开始播放，
后续字幕按播放序号提前四个下行包更新，时间取决于包长。音频低水位时 UI 降低刷新开销。

## 构建并烧录

开发板连接到 USB 后，在仓库根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File firmware\build_and_upload.ps1 -Port COM5
```

只编译、不烧录：

```powershell
powershell -ExecutionPolicy Bypass -File firmware\build_and_upload.ps1 -CompileOnly
```

## Wi-Fi 与主机地址

`net_config.h` 只作为首次启动默认值。设备会优先读取 NVS 中保存的网络配置；
如果没有配置或连接失败，会自动开启配网热点 `TopPet-Setup-xxxx`，密码为
`TopPetSetup`，手机连接后访问 `http://192.168.4.1/` 完成配置。

首次联调也可以编辑 `firmware/toppet_pet/net_config.h`：

```cpp
#define TOPPET_WIFI_SSID "你的 2.4GHz Wi-Fi"
#define TOPPET_WIFI_PASSWORD "Wi-Fi 密码"
#define TOPPET_HOST "运行主机服务的电脑局域网 IP"
#define TOPPET_HOST_PORT 8765
```

在仓库根目录启动大肥鱼主机：

```powershell
powershell -ExecutionPolicy Bypass -File start-companion.ps1
```

每次按住按键最多录制 30 秒。松键即结束，持续按住到达上限也会结束上传，之后的讲话不会进入这一轮。USB 发送 `DIAG` 可查看 `max_record_ms=30000`。升级时请先更新主机服务，以免旧版识别进程拒绝超过 10 秒的录音。

当前固件启动后保持 `toppet-host/v2` WebSocket 长连接。按住 GPIO18 时由
`AudioCaptureTask` 持续上传 20ms（640 字节）的 16kHz/16bit/单声道 PCM；主机的
流式裸 PCM 回复进入 PSRAM 中 256 KiB 的环形缓冲。设备按主机声明的 PCM 范围和首句 UI 状态安排起播。没有可用范围声明时，预缓冲阈值为 24 KiB（768 ms 音频）。`AudioPlaybackTask` 通过 ES8311/GPIO8 播放，GPIO46 控制功放。网络、采集、播放和 UI 分属独立职责，
新一轮按键会先清空旧会话音频。

固件使用以下关键配置：

- Arduino-ESP32 `3.3.10`
- GFX Library for Arduino `1.6.4`
- ESP32S3 Dev Module
- 16MB Flash
- 8MB OPI PSRAM
- 自定义分区：2MB 应用程序 + 约 14MB LittleFS 表情资源
- USB CDC On Boot

## Wi-Fi 延迟与实测

2026-12-13，ESP32-S3 的站点模式关闭 Wi-Fi 调制解调器省电，保持接收器唤醒。这样会增加待机耗电，续航影响待测。串口发送 `DIAG` 可查看 `wifi_sleep=0`、信号强度和主机连接状态。

本次只刷写了应用分区，保留原配网和 LittleFS。对同一个电脑热点，每组做 24 次小包往返测试，另用同一条 79,360 字节的固定语音各播放 3 次。

| 指标 | 原板载应用 | 关闭省电后 |
| --- | ---: | ---: |
| 小包往返中位数 | 175.5 ms | 11 ms |
| 小包最慢一次 | 654 ms | 80 ms |
| 主机发送首包到设备起播回报中位数 | 750 ms | 485 ms |
| 主机发送首包到设备起播回报最慢一次 | 1094 ms | 515 ms |
| 固定语音播放完成 | 3/3 | 3/3 |

主机记录的是收到设备事件的时间。该间隔包含下行传输、设备缓冲、显示同步和回报传输。历史某轮语音就绪至首包回报耗时 1969 ms，当时缺少同步串口记录，无法还原各部分耗时。上述固定语音测试只覆盖回放路径。

随后两次实体按键对话从整段语音就绪到主机收到设备首包回报分别为 141 ms 和 47 ms，松键到起播分别为 4.52 秒和 3.89 秒。两轮均完整播放，未上报欠载。样本较少，后续仍需观察长时间运行时的延迟。

## 按键反馈与 USB 日志

2026-10-24 修复版 `input-fix-20261024a` 将调试输出设置为零等待：USB
发送缓冲不足时丢弃日志，不在按键、显示或音频任务里等待电脑读取。
按下和松开先更新独立的最新状态通道，再处理录音与诊断；普通回复队列不会
挡在按键反馈前面。断连期间的麦克风帧直接丢弃；上传拥塞会取消本轮，
重连后需要重新按键，不把缺少开头的旧录音继续交给主机。

默认仍关闭 USB 模拟按键等测试触发。生产固件只额外接受只读串口命令
`DIAG`，返回构建标识、物理按键计数、最近 32 个边沿的 RAM 计时记录、
离线丢帧、上传取消和日志丢弃计数。不会返回录音或配网秘密，不写入 Flash。
计时从首次采样到物理边沿开始，到表情和气泡绘制函数完成，包含 30ms 消抖；
不包含采样前的物理接触时间或显示面板扫描时间。

在已有 Python 环境中，分别运行以下两种模式，每轮按住并松开 GPIO18 至少
三次，等待脚本完成后再进行下一轮：

```powershell
python tools/verify_firmware_input.py --mode monitored --output artifacts/input-monitored.json
python tools/verify_firmware_input.py --mode closed --stress-logs --output artifacts/input-closed.json
```

`closed` 模式在采样期间真正关闭串口，结束后才重新连接并取回设备中的 RAM
记录。`--stress-logs` 先突发请求只读快照，制造日志发送压力，并检查确实发生过
日志丢弃；不会合成按键。验收要求按下和松开都没有漏掉，所有采样到绘制完成的延迟不超过 200ms，
离线发送队列保持为空；同时由操作者确认实物屏幕的切换观感。

## 出厂固件恢复

官方恢复镜像保存在忽略提交的本地产物目录：

`artifacts/hardware-backups/ESP32-S3-Touch-AMOLED-2.16-official-factory-recovery-260318.bin`

刷写自定义固件会覆盖当前出厂应用，但不会损伤硬件。需要恢复时使用官方镜像在地址
`0x0` 重新烧录。

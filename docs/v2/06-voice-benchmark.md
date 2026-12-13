# 阶段2：safe-prefix 修复与统一语音测试入口

日期：2026-10-23（Asia/Shanghai）。继续使用 `codex/toppet-v2-text-20261022`。本轮恢复测试契约、建立可复用的测量工具，不选择新语音供应商，不改设备固件，也不采购服务。

本文件保留统一入口建设时的方案；后续真实GPU比较见[基线A/B](07-voxcpm2-baseline-ab.md)，当前主机默认的准确PCM窗口与分句修复见[主机等待改造](08-host-latency.md)。旧`safe-prefix`限制仍针对没有长度就绪记录的实验接口，不能与新播放窗口混为一谈。

## 本轮决策与兼容边界

旧失败的原因是 `HostPipeline.__init__` 不再接收 `safe_tts_prefix_bytes`，而有效测试仍要求“收够前缀即下发、不能等整句”。现在恢复了这个可选参数和对应的增量实现：

- `None`：默认整句模式，保留当前设备依赖的完整长度清单；`tts_sentence_ready.bytes` 仍然等于整句实际PCM字节数，在首个PCM前发送。
- 正偶数字节数：显式 PCM sink 实验，收够前缀就开始下发，后续块继续增量读取。短句不足阈值时在生成结束后下发；不改PCM内容和顺序；取消后关闭上游生成器。
- 前缀模式与当前设备事件传输不能混用，传入 `emit` 时明确报错。前缀字节数不是整句字节数，不能为通过测试而伪造 `tts_sentence_ready`。现有固件还有整句就绪和再缓冲条件，未经真机验证不默认启用新策略。

`safe` 是继承接口名，表示有界前缀收集，不是“任何RTF和网络下都不会欠载”的保证。RTF持续≥1时，有限预缓冲不能解决长期吞吐不足。设备默认首声没有因本轮代码修复而被证明变快。

旧失败测试未修改。新增覆盖阈值、短句、准确整句清单、取消、迟到数据、流中异常、空音频、PCM内容/顺序和设备模式隔离。

## 入口和模块

统一入口是 `tools/benchmark_voice.py`，内部只有小型协议与普通Python函数：

| 模块 | 内容 |
|---|---|
| `voice_bench/contracts.py` | ASRCandidate/TTSCandidate、候选版本与参数；使用既有AudioChunk字段形状 |
| `voice_bench/adapters.py` | 包装现有VoxCPM2和Faster Whisper；显式测试替身；无服务自动启动 |
| `voice_bench/metrics.py` | PCM到达、RTF、空隙模拟、CER、削波、客户端关闭时间 |
| `voice_bench/runner.py` | 批准录音清单、重复与预热、隐私输出、分组汇总和待盲评文件 |
| `config/voice-benchmark-manifest.json` | 无真实个人资料的5条合成TTS语料；默认ASR清单为空 |

音频包的Qt管理器、录音器和播放器改为按需导出，旧桌面导出名称保持兼容。导入测试入口及真实引擎类不加载Qt、PyAudio、播放器、torch或Whisper模型；只有显式live运行才准备选定的现有模型。

## 保留的基线

| 候选ID | 固定条件 | 定位 |
|---|---|---|
| `voxcpm2-baseline` | 既有localhost:9890服务，3 steps、prefix 2、16kHz mono PCM，基准测试关闭步数自适应 | 保留既有VoxCPM2声音方案和选定参数，建立可比较的固定基线 |
| `voxcpm2-steps4` | 同一既有服务，4 steps、prefix 2 | 本地参数对照，不是新供应商或新音色 |
| `faster-whisper-base-cpu` | 现有缓存快照、CPU int8、zh、beam 1、VAD关闭 | 现有识别基线 |
| `faster-whisper-small-cpu` | 同上，仅模型换成既有small缓存 | 本地对照 |
| `contract-tts` / `contract-asr` | 程序合成纯音/脚本转写 | 仅验证测量与留档逻辑，不能证明声音或识别质量 |

主程序原有VoxCPM2引擎、参考音频、角色配置和3/4 steps自适应策略未被修改。测试侧固定步数是为了可比性，结果不能直接当成原动态策略的验收。

既有服务 `/health` 没有提供模型/参考声音的指纹证明。`--model-version` 和 `--reference-audio` 只记录操作者提供的版本和SHA256，不改服务声音、不上传声音，也不证明服务当前加载的材料就是它们；报告中 `identity_attested_by_service` 保持false。正式A/B前需核对服务启动配置及材料授权。

## 使用方式

下面命令在V2目录运行，`python` 指原项目已经安装依赖的Python 3.11。本机也可用 `D:\toppet\.venv\Scripts\python.exe`。所有输出目录必须是新目录；默认位于 `%LOCALAPPDATA%/TopPet/v2/voice-bench/`。Git目录内只允许被Git忽略的输出位置，避免覆盖代码或把私密材料加入仓库。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
# 不用GPU、设备或聊天服务：脚本替身与结果格式验证
python tools/benchmark_voice.py --mode contract

# 只看既有服务与缓存是否可用，不加载模型、不启动服务
python tools/benchmark_voice.py --mode live --doctor

# 服务由制作者按既有流程准备并确认参考声音后，运行基线与参数对照
python tools/benchmark_voice.py --mode live --task tts `
  --candidates voxcpm2-baseline voxcpm2-steps4 --warmups 1 --repeats 3

# 单独测客户端释放HTTP流的时间，不宣称测到GPU/扬声器停止时间
python tools/benchmark_voice.py --mode live --task tts `
  --candidates voxcpm2-baseline --cancel-after-chunks 2

# 显式留出可盲听的WAV；只分享audio/与blind-review.json，私留候选映射
python tools/benchmark_voice.py --mode live --task tts `
  --candidates voxcpm2-baseline voxcpm2-steps4 --save-audio

# 真人录音必须使用仓库外的、逐条批准且人工校对过的私有清单
python tools/benchmark_voice.py --mode live --task asr `
  --candidates faster-whisper-base-cpu faster-whisper-small-cpu `
  --manifest C:/private/approved-asr.json --warmups 1 --repeats 3
```

ASR私有清单结构示例，内容须替换为真实批准材料，不能把示例当作录音证据：

```json
{
  "schema_version": 1,
  "asr": [{
    "id": "approved_clip_01",
    "audio": "recordings/clip01.wav",
    "expected": "人工校对的原话",
    "source": "real_microphone",
    "approved": true,
    "conditions": {"distance_m": 0.3, "noise": "记录实际环境", "device": "记录实际设备"}
  }]
}
```

要求16kHz/mono/16bit PCM WAV，最长30秒。`source` 必须区分 `synthetic`、`injected_pcm`、`real_microphone`。未批准条目不会读取音频或加载识别模型。默认只保存输入、参考和转写的hash与统计；需要查看逐字错误时显式增加 `--include-transcripts`，结果仍应私有保存。公开代码不附真人录音、转写或新声音样本。

本地Whisper只允许已缓存且文件完整的具体快照目录，缺失或有歧义时记为阻塞，不自动下载。VoxCPM测试只允许已有loopback HTTP服务，连接失败记为阻塞，不转用其他音色。

## 测量口径

- `first_pcm_ms`：调用既有客户端到收到首个适配后的16kHz PCM块，包含HTTP和重采样；不是GPU原始首块时间，更不是用户听到的首声。
- `total_rtf`：客户端总耗时/完整PCM音频时长；`steady_rtf` 排除第一块对应的时间与音频。单块音频无法计算steady时保留null。它们包含客户端、网络、统计和可选写盘开销，不是孤立的GPU算力分数。
- `simulation.gaps_ms`：按到达时间和给定预缓冲进行理想连续消费模拟；未模拟固件再缓冲、UI同步、网络回传和I2S。不能据此宣布设备零欠载。
- `client_close_ms`：发出取消后关闭当前客户端迭代器的耗时。`backend_cancel_ms`、`device_cancel_ms` 未测保持null；取消的半段输出不算完整RTF样本。
- ASR统计统一规范化后的字符编辑距离，按参考字符数加权汇总CER；空参考的静音/纯音输入CER为null，另记误识别字符数，不能填成“准确率100%”。
- 各来源和预热状态分别汇总。`after_client_warmup` 只表示调用过预热用例，不保证温度、调度或服务并发已受控。P95使用nearest-rank法；小样本只能作诊断。
- 缺资源记 `blocked`，无效数据/执行异常记 `error`；对应性能值为空。所有模式的设备与产品验收均保持未通过状态，人工评分留空。

## 统一入口建设时的执行记录（真实GPU对比前）

以下保留入口建设时的原记录。随后按用户授权启动既有服务并完成真实GPU 3/4 steps对比，最新结果见[本地基线实测](07-voxcpm2-baseline-ab.md)；不能将本节早前“服务未运行”解释为后续始终未测。

本地证据在忽略提交的 `artifacts/voice-phase2-20261023/`：

| 执行 | 当前证据 | 结论 |
|---|---|---|
| `full-pytest.txt` | 全套168 passed、23 subtests；新增33项阶段2测试，原safe-prefix测试未修改且通过 | 软件与既有协议回归通过，不证明GPU/真机性能 |
| `contract/report.json` | 5个TTS纯音脚本、1个ASR脚本完成；保存测试WAV与空白盲评表 | 测量入口和记录流程可用；不是语音质量证据 |
| `contract-cancel/report.json` | 5个脚本流在第二块后取消；完整RTF保持null，仅记录客户端关闭时间 | 取消记录和清理逻辑可用，不代表GPU或物理扬声器停止时延 |
| `voxcpm-baseline-readiness/report.json` | 既有9890服务未运行，5条TTS用例均blocked，首PCM/RTF等为null | 保留基线，GPU语音性能未测；未启动服务或换声 |
| `asr-base-synthetic/report.json` | 缓存base CPU，预热1次；3种合成输入×3轮=9次；P50 389.905ms，P95 4629.674ms；误识别字符0、CER=null | 真实本地CPU模型跑通，短静音有明显延迟波动；不是真人声学或准确率验收 |

合成输入仅为0.6秒静音、1.6秒静音和1.6秒低幅220Hz纯音。没有调用麦克风、扬声器或个人录音，也没有调用聊天API。9个样本不足以证明延迟达标；旧报告的CER与本次纯音诊断不能横向比较。

## 下一步放行条件

1. 核对VoxCPM实际模型、参考声音和服务版本，在可控负载下完成同文冷/热、长/短句、RTF、跨句和取消试验，再比较3/4 steps；不预设必须换掉VoxCPM，也不先放弃指定声音。
2. 加入批准的真实设备录音，按距离、音量和噪声分组，人工校对原话后评CER及错误实词；另补静音与噪声幻听检测。
3. 由真人盲评音色相似度、自然度、发音与长句稳定性。`blind-review.json` 初始评分为空；没有真人结果时保持未评。
4. 只有协议与流式吞吐充分验证后，才决定如何让设备协商前缀播放；真机记录物理首声、欠载、句间停顿和打断。当前没有烧录、真实声学、GPU持续生成或设备长稳验收。

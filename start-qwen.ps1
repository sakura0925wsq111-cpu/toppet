param(
    [switch]$ProgressiveReply,
    [ValidateSet('fast', 'baseline')][string]$QwenRuntime = 'fast',
    [int]$Port = 8765,
    [string]$HostAddress = '0.0.0.0',
    [string]$BridgeConfig = 'D:\dafeiyu\qq-bridge\hardware.channel.local.json'
)
$ErrorActionPreference = 'Stop'
if ($ProgressiveReply -and $QwenRuntime -ne 'fast') { throw 'Progressive replies require Qwen fast.' }
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) {
    $taskPython = 'D:\toppet\.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'TopPet Python environment is missing.' }
$taskOldRuntime = $env:TOPPET_QWEN_RUNTIME
$taskOldProgressive = $env:TOPPET_PROGRESSIVE_REPLY
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:TEMP = 'D:\dafeiyu\runtime-data\temp'
$env:TMP = $env:TEMP
$env:HF_HOME = 'D:\dafeiyu\runtime-data\cache\huggingface'
$env:TORCH_HOME = 'D:\dafeiyu\runtime-data\cache\torch'
$env:APPDATA = 'D:\dafeiyu\runtime-data\appdata'
$env:LOCALAPPDATA = 'D:\dafeiyu\runtime-data\localappdata'
$env:CUDA_CACHE_PATH = 'D:\dafeiyu\runtime-data\cache\cuda'
$env:TRITON_CACHE_DIR = 'D:\dafeiyu\runtime-data\cache\triton'
$env:TOPPET_QWEN_RUNTIME = $QwenRuntime
if ($ProgressiveReply) { $env:TOPPET_PROGRESSIVE_REPLY = '1' }
# The deployed board uses ES8311 volume=85: reg32=0xD8, or +12.5 dB.
# Cancel that boost before its DAC instead of clipping clean Qwen PCM there.
# Set this explicitly to 0 when firmware uses a calibrated 0 dB DAC volume.
if (-not $env:TOPPET_SPEAKER_GAIN_DB) { $env:TOPPET_SPEAKER_GAIN_DB = '-12.5' }
Push-Location $PSScriptRoot
try {
    if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $Port is already in use."
    }
    $taskHostStarted = Get-Date
    & $taskPython -u -X faulthandler -m host_service.server --host $HostAddress --port $Port --bridge-config $BridgeConfig
    $taskHostExitCode = $LASTEXITCODE
    $taskExitDir = Join-Path $PSScriptRoot 'logs'
    New-Item -ItemType Directory -Path $taskExitDir -Force | Out-Null
    [ordered]@{ started=$taskHostStarted.ToString('o'); exited=(Get-Date).ToString('o');
        exit_code=$taskHostExitCode; launcher_pid=$PID; chat_backend='qq-bridge' } |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskExitDir ('host-exit-' + (Get-Date -Format 'yyyyMMdd-HHmmssfff') + '.json')) -Encoding utf8
    if ($taskHostExitCode -ne 0) { throw "TopPet host exited with code $taskHostExitCode; inspect host stderr and logs/host-exit-*.json" }
} finally {
    Pop-Location
    $env:TOPPET_QWEN_RUNTIME = $taskOldRuntime
    $env:TOPPET_PROGRESSIVE_REPLY = $taskOldProgressive
}

param([switch]$NoDialog)

$ErrorActionPreference = 'Stop'
$logRoot = Join-Path $PSScriptRoot 'logs'
$logPath = Join-Path $logRoot 'desktop-start.log'
$ownsStartup = $false
$startup = [System.Threading.Mutex]::new($true, 'Local\TopPetDesktopStartup', [ref]$ownsStartup)
$icon = 'Information'
$exitCode = 0
$message = '大肥鱼正在启动，请等启动窗口显示结果。'

try {
    if ($ownsStartup) {
        New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
        $stage = '准备电脑热点'
        Write-Host $stage
        & (Join-Path $PSScriptRoot 'tools\start_hardware_hotspot.ps1') -ReuseExisting | Out-Null

        $stage = '启动语音服务（首次启动需要预热）'
        Write-Host $stage
        & (Join-Path $PSScriptRoot 'start-companion.ps1') | Out-Null

        $stage = '等待桌宠连接'
        Write-Host $stage
        $bridge = Get-Content -LiteralPath 'D:\dafeiyu\qq-bridge\hardware.channel.local.json' -Raw -Encoding UTF8 | ConvertFrom-Json
        $token = (Get-Content -LiteralPath $bridge.hostTokenFile -Raw).Trim()
        $headers = @{ Authorization = "Bearer $token" }
        $attemptedRecovery = $false
        $deadline = [DateTime]::UtcNow.AddSeconds(15)
        do {
            $devices = Invoke-RestMethod 'http://127.0.0.1:8765/api/control/devices' -Headers $headers -TimeoutSec 3
            $online = $devices.devices | Where-Object { $_.device_id -eq $bridge.deviceId -and $_.online }
            if ($online) { break }
            if ([DateTime]::UtcNow -ge $deadline) {
                if ($attemptedRecovery) { break }
                $attemptedRecovery = $true
                Push-Location $PSScriptRoot
                try {
                    $result = & (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m tools.recover_offline
                    if ($result -eq 'reset') {
                        Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "$(Get-Date -Format o) Offline USB recovery"
                        $deadline = [DateTime]::UtcNow.AddSeconds(20)
                    }
                } finally { Pop-Location }
                if ($result -ne 'reset') { break }
            }
            Start-Sleep -Milliseconds 800
        } while ($true)

        if ($online) {
            $message = '大肥鱼已就绪。按住实体键说话，松开后等它回复。'
        } else {
            $message = '语音服务已就绪，暂时没找到桌宠。请给桌宠上电。如果它已经开着，重新给桌宠上电，再双击「启动大肥鱼」查看状态。'
            $icon = 'Warning'
            $exitCode = 2
        }
        Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "$(Get-Date -Format o) Host ready; device online: $([bool]$online)"
    }
} catch {
    $message = "大肥鱼启动遇到问题（$stage）。`r`n$($_.Exception.Message)`r`n`r`n日志：$logPath"
    if (Test-Path -LiteralPath $logRoot) {
        Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "$(Get-Date -Format o) $stage $($_.Exception.Message)"
    }
    $icon = 'Error'
    $exitCode = 1
} finally {
    if ($ownsStartup) { $startup.ReleaseMutex() }
    $startup.Dispose()
}

Write-Host $message
if (-not $NoDialog) {
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show($message, '大肥鱼', 'OK', $icon)
}
exit $exitCode

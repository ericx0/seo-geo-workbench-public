# AutoSEO Local Agent - Safe Installer (Current User, Bounded Retries, Zero Secret Leakage)
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File ".\local-agent\install-safe.ps1"

[CmdletBinding()]
param(
    [string]$HostUrl = 'http://127.0.0.1:3000',
    [string]$InstallDir = $PSScriptRoot,
    [ValidateSet('codex', 'claude', 'detect')]
    [string]$Runtime = 'codex',
    [int]$MaxParallel = 1,
    [switch]$StartNow
)

$ErrorActionPreference = 'Stop'

# 1. Verify current-user execution (no forced elevation) and absolute install directory
if (-not [System.IO.Path]::IsPathRooted($InstallDir)) {
    throw "InstallDir must be an absolute path (got: $InstallDir)"
}

$WorkDir = Join-Path $InstallDir 'work'
$LogDir  = Join-Path $InstallDir 'logs'
$TmpDir  = Join-Path $InstallDir 'tmp'

foreach ($d in @($InstallDir, $WorkDir, $LogDir, $TmpDir)) {
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}

# Restrict directory ACL to current user only
try {
    Start-Process -FilePath 'icacls.exe' -ArgumentList @("`"$InstallDir`"", '/inheritance:r', '/grant:r', "$($env:USERNAME):(OI)(CI)F") -NoNewWindow -Wait -ErrorAction SilentlyContinue | Out-Null
} catch { }

# Force TEMP/TMP/AUTOSEO_AGENT_HOME strictly to E drive before invoking installer
$env:TEMP = $TmpDir
$env:TMP  = $TmpDir
$env:AUTOSEO_AGENT_HOME = $InstallDir

Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ' AutoSEO Local Agent 安全安装向导 (E 盘隔离 / 非提权 / 有界重试)' -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host "安装目录:   $InstallDir"
Write-Host "工作目录:   $WorkDir"
Write-Host "日志/临时:  $LogDir | $TmpDir"
Write-Host "后台地址:   $HostUrl"
Write-Host "运行时锁定: $Runtime (跳过未登录的 claude 避免冲突)"
Write-Host "并发上限:   $MaxParallel"
Write-Host "安全策略:   AllowFull=no | CodexShell=no | RemoteWorkdir=no | McpServers=none | NoAutoUpdate=yes"
Write-Host ''

# 2. Verify local AutoSEO dashboard is reachable
try {
    $null = Invoke-WebRequest -UseBasicParsing -Uri "$HostUrl/install.ps1" -TimeoutSec 10
} catch {
    throw "无法访问 $HostUrl/install.ps1，请先确认 AutoSEO 本地容器正在运行。错误: $($_.Exception.Message)"
}

# 3. Securely read install token locally (never echoed, never logged, never stored in history)
Write-Host '请粘贴 AutoSEO 后台生成的安装令牌 (asa_...)，或直接粘贴后台 Reinstall 弹窗的整条安装命令（脚本会自动安全提取，输入时不会显示明文）:' -ForegroundColor Yellow
$secToken = Read-Host -Prompt 'AutoSEO Install Token' -AsSecureString
$bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secToken)
try {
    $rawInput = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
} finally {
    [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

if ([string]::IsNullOrWhiteSpace($rawInput)) {
    throw '未输入安装令牌，已中止安装。'
}

$rawTrimmed = $rawInput.Trim().Trim("'", '"')
$rawLen = $rawTrimmed.Length
$match = [regex]::Match($rawTrimmed, 'asa_[A-Za-z0-9_\-\+\/=]{16,}')
$rawInput = $null
$rawTrimmed = $null

if (-not $match.Success) {
    throw "未检测到以 asa_ 开头的代理安装令牌（已接收长度: $rawLen 字符，可能是复制了 API Key、页面文本或未从 Reinstall 弹窗复制）。请在 AutoSEO 后台 Settings -> Local Agents 点击 Reinstall 生成新令牌后重新粘贴。"
}
$tokenPlain = $match.Value
$match = $null

# 4. Load official install.ps1 in-memory (contains pinned Ed25519 release pubkey) and install with -NoAutostart
Write-Host '> 正在拉取官方安装函数并执行 SHA-256 + Ed25519 签名校验...' -ForegroundColor Green
$installScript = (Invoke-WebRequest -UseBasicParsing -Uri "$HostUrl/install.ps1" -TimeoutSec 15).Content
if ($installScript -is [byte[]]) { $installScript = [Text.Encoding]::UTF8.GetString($installScript) }
Invoke-Expression $installScript

try {
    Install-AutoSEOAgent `
        -HostUrl $HostUrl `
        -Token $tokenPlain `
        -InstallDir $InstallDir `
        -WorkDir $WorkDir `
        -Runtime $Runtime `
        -MaxParallel $MaxParallel `
        -NoAutoUpdate `
        -NoAutostart `
        -McpServers 'none'
} finally {
    $tokenPlain = $null
    Remove-Item Env:AUTOSEO_AGENT_TOKEN -ErrorAction SilentlyContinue
    [System.GC]::Collect()
}

# 5. Replace default infinite-loop run.ps1 with bounded circuit-breaker supervisor (all paths on E:)
$nodeCmd = Get-Command node -ErrorAction Stop
$nodeExe = $nodeCmd.Source

$safeSupervisor = @'
# AutoSEO local agent hardened supervisor (E-drive isolated, bounded crash circuit-breaker)
$ErrorActionPreference = 'Continue'
$dir  = '__DIR__'
$node = '__NODE__'
$env:PATH = '__PATH__'
$env:AUTOSEO_AGENT_HOME = $dir
$env:AUTOSEO_AGENT_SUPERVISED = '1'
$env:TEMP = Join-Path $dir 'tmp'
$env:TMP  = Join-Path $dir 'tmp'

New-Item -ItemType Directory -Force -Path (Join-Path $dir 'logs') | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $dir 'tmp')  | Out-Null

$supLog = Join-Path $dir 'logs\supervisor.log'
Set-Content -Path (Join-Path $dir 'agent.pid') -Value $PID

$maxConsecutiveFails = 5
$fails = 0
while ($true) {
    $start = Get-Date
    & $node (Join-Path $dir 'agent.mjs') run --no-auto-update --max-parallel __MAXP__
    $code = $LASTEXITCODE
    if ($code -eq 0) {
        Add-Content -Path $supLog -Value "$(Get-Date -Format o) INFO agent exited cleanly (code 0)"
        break
    }
    if ($code -eq 75) {
        Add-Content -Path $supLog -Value "$(Get-Date -Format o) INFO agent requested restart (code 75)"
        $fails = 0
        continue
    }
    $elapsed = ((Get-Date) - $start).TotalSeconds
    if ($elapsed -lt 60) { $fails++ } else { $fails = 1 }
    Add-Content -Path $supLog -Value "$(Get-Date -Format o) WARN agent exited with code $code after $([math]::Round($elapsed,1))s (consecutive fails: $fails/$maxConsecutiveFails)"
    if ($fails -ge $maxConsecutiveFails) {
        Add-Content -Path $supLog -Value "$(Get-Date -Format o) ERROR [CIRCUIT-BREAKER] Reached $maxConsecutiveFails consecutive rapid crashes. Stopping supervisor to prevent infinite retry loop."
        Remove-Item -Force (Join-Path $dir 'agent.pid') -ErrorAction SilentlyContinue
        exit 1
    }
    $backoff = [int][Math]::Min(60, [Math]::Pow(2, $fails) * 2)
    Start-Sleep -Seconds $backoff
}
Remove-Item -Force (Join-Path $dir 'agent.pid') -ErrorAction SilentlyContinue
'@

$safeSupervisor = $safeSupervisor.Replace('__DIR__', $InstallDir.Replace("'", "''"))
$safeSupervisor = $safeSupervisor.Replace('__NODE__', $nodeExe.Replace("'", "''"))
$safeSupervisor = $safeSupervisor.Replace('__PATH__', $env:PATH.Replace("'", "''"))
$safeSupervisor = $safeSupervisor.Replace('__MAXP__', "$MaxParallel")

Set-Content -Path (Join-Path $InstallDir 'run.ps1') -Value $safeSupervisor -Encoding UTF8

# 6. Register bounded Scheduled Task under current user (RunLevel Limited, NO UAC, RestartCount = 3)
$taskName = 'AutoSEO Agent'
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'run.ps1')`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$taskSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $taskSettings `
    -Principal $principal `
    -Description 'AutoSEO local agent (E-drive isolated, bounded retries, current user only).' `
    -Force | Out-Null

# Update config.json autostart marker to 'task' without printing secrets (UTF-8 NO BOM for Node.js JSON.parse)
$cfgPath = Join-Path $InstallDir 'config.json'
if (Test-Path $cfgPath) {
    $cfgObj = Get-Content -Raw $cfgPath | ConvertFrom-Json
    $cfgObj | Add-Member -NotePropertyName 'autostart' -NotePropertyValue 'task' -Force
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($cfgPath, ($cfgObj | ConvertTo-Json -Depth 10), $utf8NoBom)
}

Write-Host ''
Write-Host '> 计划任务 "AutoSEO Agent" 已注册（当前用户 Limited 权限，失败重启上限 3 次，非无限重试）。' -ForegroundColor Green

if ($StartNow) {
    Start-ScheduledTask -TaskName $taskName
    Write-Host '> 已启动本地代理计划任务。' -ForegroundColor Green
} else {
    Write-Host '> 为保护 Codex 额度，安装器暂未自动拉起代理进程。' -ForegroundColor Yellow
    Write-Host '  请确认已在 AutoSEO 后台将对应代理设为 Pause（暂停自动任务）且 Max parallel=1，' -ForegroundColor Yellow
    Write-Host '  然后运行: Start-ScheduledTask -TaskName "AutoSEO Agent"' -ForegroundColor Cyan
}

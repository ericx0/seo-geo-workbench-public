# AutoSEO local agent hardened supervisor (bounded crash circuit-breaker)
param(
    [string]$InstallDir = $PSScriptRoot,
    [string]$NodePath = ''
)
$ErrorActionPreference = 'Continue'
$dir = $InstallDir
if (-not $NodePath) {
    $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
    if (-not $nodeCmd) { throw "Node.js not found in PATH. Pass -NodePath explicitly." }
    $NodePath = $nodeCmd.Source
}
$node = $NodePath
$env:PATH = (Split-Path -Parent $node) + ';' + $env:PATH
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
    & $node (Join-Path $dir 'agent.mjs') run --no-auto-update --max-parallel 1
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

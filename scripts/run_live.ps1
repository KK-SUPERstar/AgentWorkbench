# 稳定启动器：完全脱离工具会话的进程生命周期（Start-Process 独立进程）。
# 用法：powershell -File scripts\run_live.ps1
$ErrorActionPreference = "Stop"

$port = 8766
$token = "aw-live-20261205-token"
$webDist = "G:\AW-MERGE\web\dist"
$dataDir = "$env:LOCALAPPDATA\AgentWorkbench\data"
$cgcExe = "$env:LOCALAPPDATA\AgentWorkbench\tools\cgc-venv\Scripts\cgc.exe"
$log = "$env:TEMP\aw-live-server.log"

# 清理端口占用
$conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($conns) {
    $conns | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 800
}

# Start-Process：完全脱离（独立进程，工具会话结束不受影响）
$env:PYTHONUTF8 = "1"
$env:AGENT_WORKBENCH_DATA_DIR = $dataDir
$env:AGENT_WORKBENCH_CGC_EXE = $cgcExe
$proc = Start-Process -FilePath "G:\AgentWorkbench\.venv\Scripts\python.exe" `
    -ArgumentList "-m", "agent_workbench.api.server", "--port", "$port", `
        "--token", $token, "--web-dist", $webDist `
    -WorkingDirectory "G:\AW-MERGE" `
    -WindowStyle Hidden `
    -RedirectStandardOutput $log `
    -RedirectStandardError "$env:TEMP\aw-live-server-err.log" `
    -PassThru

"started pid: $($proc.Id) (detached)"

# 等就绪（最多 90s）
$ok = $false
for ($i = 0; $i -lt 45; $i++) {
    Start-Sleep -Seconds 2
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$port/system/health" `
            -Headers @{Authorization="Bearer $token"} -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200) { "ready after $($i*2)s"; $ok = $true; break }
    } catch { }
}
if (-not $ok) { "FAILED to become ready" }
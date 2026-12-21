# AgentWorkbench QA 一键入口
#
#   .\run-all.ps1                 # 全量：隔离环境 + Hypothesis + Schemathesis + Playwright
#   .\run-all.ps1 -Only hypothesis
#   .\run-all.ps1 -Label qa2 -SkipEnv      # 复用已有环境
#
# 全部产物落 qa\reports 与 qa\.run\<label>，不触碰真实用户数据目录。

[CmdletBinding()]
param(
  [ValidateSet('all', 'hypothesis', 'schemathesis', 'playwright')]
  [string]$Only = 'all',
  [string]$Label = 'qa',
  [switch]$SkipEnv,
  [int]$MaxExamples = 10
)

$ErrorActionPreference = 'Stop'
$qa = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $qa
$python = Join-Path $qa '.venv\Scripts\python.exe'
$reports = Join-Path $qa 'reports'

if (-not (Test-Path $python)) {
  throw "缺少隔离虚拟环境：$python（先 uv venv + uv pip install -r requirements.lock）"
}
New-Item -ItemType Directory -Force -Path $reports | Out-Null

$env:PYTHONPATH = Join-Path $repo 'src'
$env:AW_QA_LABEL = $Label
$results = [ordered]@{}

function Invoke-Step {
  param([string]$Name, [scriptblock]$Body)
  Write-Host "`n=== $Name ===" -ForegroundColor Cyan
  $started = Get-Date
  try {
    & $Body
    $code = if ($null -ne $LASTEXITCODE) { $LASTEXITCODE } else { 0 }
  } catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    $code = 1
  }
  $results[$Name] = [ordered]@{
    exit_code = $code
    seconds   = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
    status    = if ($code -eq 0) { 'pass' } else { 'fail' }
  }
  Write-Host ("{0}: {1} ({2}s)" -f $Name, $results[$Name].status, $results[$Name].seconds) `
    -ForegroundColor $(if ($code -eq 0) { 'Green' } else { 'Red' })
}

if (-not $SkipEnv) {
  Invoke-Step 'env:up' { & $python -m harness.env up --label $Label --web-dist (Join-Path $repo 'web\dist') }
}

$envFile = Join-Path $qa ".run\$Label\env.json"
if (-not (Test-Path $envFile)) { throw "环境未就绪：$envFile" }
$envInfo = Get-Content $envFile -Raw | ConvertFrom-Json

if ($Only -in 'all', 'hypothesis') {
  Invoke-Step 'hypothesis' {
    & $python -m pytest (Join-Path $qa 'hypothesis') -q `
      --junitxml (Join-Path $reports 'hypothesis-junit.xml') `
      2>&1 | Tee-Object -FilePath (Join-Path $reports 'hypothesis.log')
  }
}

if ($Only -in 'all', 'schemathesis') {
  Invoke-Step 'schemathesis' {
    & $python (Join-Path $qa 'schemathesis\run_contract.py') $Label $MaxExamples `
      2>&1 | Tee-Object -FilePath (Join-Path $reports 'schemathesis.log')
  }
}

if ($Only -in 'all', 'playwright') {
  Invoke-Step 'playwright' {
    Push-Location (Join-Path $repo 'web')
    try {
      $env:AW_WEB_URL = $envInfo.base_url
      $env:AW_FAKE_MODEL_URL = $envInfo.fake_llm_url
      $env:AW_QA_WORKSPACES = $envInfo.workspaces
      & npx playwright test e2e/qa-chat.spec.ts e2e/qa-canvas.spec.ts `
        --reporter=list,html --output (Join-Path $reports 'playwright') `
        2>&1 | Tee-Object -FilePath (Join-Path $reports 'playwright.log')
    } finally {
      Pop-Location
    }
  }
}

$summary = [ordered]@{
  label     = $Label
  base_url  = $envInfo.base_url
  finished  = (Get-Date).ToString('o')
  steps     = $results
}
$summaryPath = Join-Path $reports "run-summary-$Label.json"
$summary | ConvertTo-Json -Depth 5 | Set-Content -Path $summaryPath -Encoding utf8

Write-Host "`n===== SUMMARY =====" -ForegroundColor Cyan
$results.GetEnumerator() | ForEach-Object {
  $row = $_.Value
  Write-Host ("{0,-14} {1,-5} {2,7}s  exit={3}" -f $_.Key, $row.status, $row.seconds, $row.exit_code)
}
Write-Host "summary: $summaryPath"

$failed = $results.Values | Where-Object { $_.status -ne 'pass' }
if ($failed) { exit 1 }

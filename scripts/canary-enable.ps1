# ============================================================================
# [CANARY-2026-11-08] 灰度一键开启：把 injectMode 改成 constraints3
#
#   用法：powershell -NoProfile -ExecutionPolicy Bypass -File canary-enable.ps1
#         powershell ... -File canary-enable.ps1 -ConstraintsPath "D:\...\constraints.json"
#
#   做的事：
#     1. 备份 profile 配置
#     2. 在 libmem 配置里写 injectMode: constraints3 + constraintsPath
#     3. 提示重启
#
#   回滚：跑 canary-rollback.ps1（一条命令）
# ============================================================================
param(
  [string]$Profile = "$env:USERPROFILE\.dsh\profiles\desktop\cordis.patch.yml",
  [string]$ConstraintsPath = "D:\Deepseek Harness\eval\20261106-lis-fix\work\lead\v2\constraints.json"
)

$ErrorActionPreference = 'Stop'
Write-Host "== LibMem 灰度开启（约束注入）==" -ForegroundColor Cyan

if (-not (Test-Path $Profile)) { Write-Host "找不到 profile：$Profile" -ForegroundColor Red; exit 1 }
if (-not (Test-Path $ConstraintsPath)) {
  Write-Host "找不到约束文件：$ConstraintsPath" -ForegroundColor Red
  Write-Host "先跑整理管线 v2 生成 constraints.json。" -ForegroundColor Yellow
  exit 1
}

$cj = Get-Content -LiteralPath $ConstraintsPath -Raw -Encoding UTF8 | ConvertFrom-Json
$n = @($cj.rules).Count
Write-Host "约束文件有效：$n 条约束" -ForegroundColor Green

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = "$Profile.before-canary-$stamp"
Copy-Item -LiteralPath $Profile -Destination $backup -Force
Write-Host "已备份：$backup" -ForegroundColor DarkGray

$text = Get-Content -LiteralPath $Profile -Raw -Encoding UTF8
$escaped = $ConstraintsPath.Replace('\', '\\')

if ($text -match 'injectMode:') {
  $text = $text -replace 'injectMode:\s*\S+', 'injectMode: constraints3'
} else {
  Write-Host "⚠️ 配置里还没有 injectMode 键，请手工在 libmem 的 recall 段下加两行：" -ForegroundColor Yellow
  Write-Host "    injectMode: constraints3" -ForegroundColor Yellow
  Write-Host "    constraintsPath: `"$ConstraintsPath`"" -ForegroundColor Yellow
}

if ($text -match 'constraintsPath:') {
  $text = $text -replace 'constraintsPath:\s*\S*', "constraintsPath: `"$ConstraintsPath`""
}

Set-Content -LiteralPath $Profile -Value $text -Encoding UTF8 -NoNewline
Write-Host "已写入：injectMode: constraints3" -ForegroundColor Green
Write-Host ""
Write-Host "下一步：重启 DSH。日志里应出现：" -ForegroundColor Cyan
Write-Host "  ⚠️ [灰度] 约束注入已开启：只注入前 3 条约束，约束文件=..." -ForegroundColor DarkGray
Write-Host "回滚：powershell -File canary-rollback.ps1" -ForegroundColor DarkGray

# ============================================================================
# [CANARY-2026-11-08] 灰度一键回滚：把 injectMode 改回 legacy20（旧行为）
#
#   用法：powershell -NoProfile -ExecutionPolicy Bypass -File canary-rollback.ps1
#
#   做的事：
#     1. 备份 profile 配置
#     2. 把 libmem 的 recall.injectMode 改成 legacy20
#     3. 提示重启（重启后注入立刻回到"20 条记忆摘要"）
#
#   为什么这样回滚是安全的：
#     legacy20 是**默认值**，等于加开关之前的行为 —— 也就是说回滚不是"退回某个旧版本"，
#     而是"关掉一个本来就没开的开关"。
# ============================================================================
param(
  [string]$Profile = "$env:USERPROFILE\.dsh\profiles\desktop\cordis.patch.yml"
)

$ErrorActionPreference = 'Stop'
Write-Host "== LibMem 灰度回滚 ==" -ForegroundColor Cyan

if (-not (Test-Path $Profile)) {
  Write-Host "找不到 profile：$Profile" -ForegroundColor Red
  Write-Host "可以直接在别处把配置改成：recall.injectMode: legacy20" -ForegroundColor Yellow
  exit 1
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = "$Profile.before-rollback-$stamp"
Copy-Item -LiteralPath $Profile -Destination $backup -Force
Write-Host "已备份：$backup" -ForegroundColor DarkGray

$text = Get-Content -LiteralPath $Profile -Raw -Encoding UTF8

if ($text -match 'injectMode:\s*constraints3') {
  $text = $text -replace 'injectMode:\s*constraints3', 'injectMode: legacy20'
  Set-Content -LiteralPath $Profile -Value $text -Encoding UTF8 -NoNewline
  Write-Host "已改回：injectMode: legacy20" -ForegroundColor Green
} elseif ($text -match 'injectMode:') {
  Write-Host "当前已经不是 constraints3，无需回滚。" -ForegroundColor Yellow
} else {
  Write-Host "配置里没有 injectMode（= 默认 legacy20，本来就没开灰度）。" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "下一步：重启 DSH（或重载插件）后生效。" -ForegroundColor Cyan
Write-Host "日志里应出现：自动回忆已注册（mode=..., 最多 20 条 ...）且没有「[灰度]」字样。" -ForegroundColor DarkGray

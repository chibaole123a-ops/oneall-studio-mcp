$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "==> [1/6] Gateway TypeScript check (tsc --noEmit)" -ForegroundColor Cyan
npm --prefix gateway run typecheck
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> [2/6] Gateway runtime tests (@cloudflare/vitest-plugin)" -ForegroundColor Cyan
npm --prefix gateway test
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (Test-Path "$root\modal_studio\remotion_base\render_helper.mjs") {
    Write-Host "==> [3/6] Remotion helper JS syntax check (node --check)" -ForegroundColor Cyan
    node --check "$root\modal_studio\remotion_base\render_helper.mjs"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if (Test-Path "$root\modal_studio") {
    Write-Host "==> [4/6] Python lint (ruff)" -ForegroundColor Cyan
    & "$root\.venv\Scripts\ruff.exe" check modal_studio
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "==> [4/6] Python lint skipped (modal_studio not created yet)" -ForegroundColor Yellow
}

if (Test-Path "$root\modal_studio\tests") {
    Write-Host "==> [5/6] Python unit tests (pytest)" -ForegroundColor Cyan
    & "$root\.venv\Scripts\pytest.exe"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "==> [5/6] Python unit tests skipped (modal_studio/tests not created yet)" -ForegroundColor Yellow
}

Write-Host "==> [6/6] Lightweight secret scan" -ForegroundColor Cyan
$patterns = @(
    'AKIA[0-9A-Z]{16}',
    '-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----',
    'sk-[A-Za-z0-9]{20,}',
    'ghp_[A-Za-z0-9]{30,}',
    'modal-token-secret=[A-Za-z0-9_-]{10,}'
)
$regex = ($patterns -join '|')

$files = Get-ChildItem -Path $root -Recurse -File | Where-Object {
    $full = $_.FullName
    $name = $_.Name
    $full -notmatch '\\(node_modules|\.venv|\.git|\.cf|\.wrangler|dist|coverage|__pycache__)\\' -and
    $name -ne 'PLAN.md' -and
    $name -ne 'check.ps1' -and
    $name -notmatch '\.test\.ts$' -and
    $name -ne 'package-lock.json'
}

$hits = @()
foreach ($f in $files) {
    $m = Select-String -Path $f.FullName -Pattern $regex -ErrorAction SilentlyContinue
    if ($m) { $hits += $m }
}
if ($hits.Count -gt 0) {
    Write-Host "SECRET SCAN FAILED:" -ForegroundColor Red
    $hits | ForEach-Object { Write-Host "  $($_.Path):$($_.LineNumber)" -ForegroundColor Red }
    exit 1
}

Write-Host "ALL CHECKS PASSED." -ForegroundColor Green
exit 0

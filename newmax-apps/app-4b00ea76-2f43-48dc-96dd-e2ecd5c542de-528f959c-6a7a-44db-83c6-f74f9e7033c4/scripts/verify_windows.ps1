# 医生运营看板 · Windows real-machine verification wrapper (PowerShell 5.1+)
# Usage (from the app root):  powershell -ExecutionPolicy Bypass -File scripts\verify_windows.ps1
# Finds a Python 3 interpreter (py -3 / python / python3) and runs scripts\verify_windows.py.
$ErrorActionPreference = "Continue"
Set-Location (Split-Path -Parent $PSScriptRoot)

$pyKind = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
  & py -3 -c "import sys; sys.exit(0 if sys.version_info[0] >= 3 else 1)" 2>$null | Out-Null
  if ($LASTEXITCODE -eq 0) { $pyKind = "py" }
}
if (-not $pyKind -and (Get-Command python -ErrorAction SilentlyContinue)) {
  & python -c "import sys; sys.exit(0 if sys.version_info[0] >= 3 else 1)" 2>$null | Out-Null
  if ($LASTEXITCODE -eq 0) { $pyKind = "python" }
}
if (-not $pyKind -and (Get-Command python3 -ErrorAction SilentlyContinue)) {
  & python3 -c "import sys; sys.exit(0 if sys.version_info[0] >= 3 else 1)" 2>$null | Out-Null
  if ($LASTEXITCODE -eq 0) { $pyKind = "python3" }
}
if (-not $pyKind) {
  Write-Host "Python 3.9+ was not found on PATH."
  Write-Host "Install Python 3 from https://www.python.org/downloads/ (check 'Add python.exe to PATH'), reopen PowerShell and run again."
  exit 2
}

Write-Host "Using Python launcher: $pyKind"
if ($pyKind -eq "py") {
  & py -3 "scripts\verify_windows.py"
} else {
  & $pyKind "scripts\verify_windows.py"
}
$code = $LASTEXITCODE
Write-Host ""
Write-Host "verify_windows exit code: $code"
Write-Host "Report file: scripts\..\verify_windows_report.txt"
exit $code

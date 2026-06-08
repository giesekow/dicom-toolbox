$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$OutputDir = Join-Path $ScriptDir "dist\windows"

python -m nuitka `
  --standalone `
  --assume-yes-for-downloads `
  --output-dir="$OutputDir" `
  --remove-output `
  --follow-imports `
  (Join-Path $ScriptDir "upload_dicom.py")

Write-Host "Build complete: $OutputDir"

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$OutputDir = Join-Path $ScriptDir "dist\windows"

python -m nuitka `
  --standalone `
  --assume-yes-for-downloads `
  --output-dir="$OutputDir" `
  --remove-output `
  --follow-imports `
  --include-module=pydicom.encoders.gdcm `
  --include-module=pydicom.encoders.pylibjpeg `
  --include-module=pydicom.encoders.native `
  --include-module=pydicom.pixel_data_handlers.gdcm_handler `
  --include-module=pydicom.pixel_data_handlers.pylibjpeg_handler `
  (Join-Path $ScriptDir "upload_dicom.py")

Write-Host "Build complete: $OutputDir"

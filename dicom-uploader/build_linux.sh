#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUTPUT_DIR="$SCRIPT_DIR/dist/linux"

rm -rf "$OUTPUT_DIR"

python -m nuitka \
  --mode=onefile \
  --assume-yes-for-downloads \
  --output-dir="$OUTPUT_DIR" \
  --remove-output \
  --follow-imports \
  --include-module=pydicom.encoders.gdcm \
  --include-module=pydicom.encoders.pylibjpeg \
  --include-module=pydicom.encoders.native \
  --include-module=pydicom.pixel_data_handlers.gdcm_handler \
  --include-module=pydicom.pixel_data_handlers.pylibjpeg_handler \
  "$SCRIPT_DIR/upload_dicom.py"

echo "Build complete: $OUTPUT_DIR"

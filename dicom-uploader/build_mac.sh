#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUTPUT_DIR="$SCRIPT_DIR/dist/macos"

python -m nuitka \
  --standalone \
  --assume-yes-for-downloads \
  --output-dir="$OUTPUT_DIR" \
  --remove-output \
  --follow-imports \
  "$SCRIPT_DIR/upload_dicom.py"

echo "Build complete: $OUTPUT_DIR"

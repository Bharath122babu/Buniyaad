#!/usr/bin/env bash
# One-time setup: backend virtualenv with its dependencies, frontend packages, and a built frontend.
#   scripts/setup.sh
# Needs Python 3.12+ and Node 22.12+ (24 recommended). Installs only what backend/pyproject.toml and
# frontend/package-lock.json name.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "$ROOT/backend"
[[ -d .venv ]] || python3 -m venv .venv
# shellcheck disable=SC1091
. .venv/bin/activate
pip install -q -e ".[dev,browser,docs]"
# OCR (ocr.image) needs Tesseract, which is a system package, not a Python one. Install it yourself:
#   Ubuntu/Debian: sudo apt-get install tesseract-ocr tesseract-ocr-hin    macOS: brew install tesseract tesseract-lang
command -v tesseract >/dev/null 2>&1 || echo "Note: Tesseract is not installed; ocr.image stays off until it is."

cd "$ROOT/frontend"
npm ci --no-audit --no-fund
npm run build
echo "Setup done. Start the app with scripts/run.sh"

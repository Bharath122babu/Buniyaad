#!/usr/bin/env bash
# Every check, in order: backend tests, frontend tests, typecheck, build, then the live UI suite
# against a real server. Stops at the first failure.
#   scripts/test.sh
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "== backend tests"
cd "$ROOT/backend"
# shellcheck disable=SC1091
. .venv/bin/activate
python -m pytest -q

echo "== frontend tests, typecheck, build"
cd "$ROOT/frontend"
npm test --silent
npm run typecheck --silent
npm run build --silent

echo "== live UI suite against a real server"
bash "$ROOT/scripts/e2e.sh"
echo "All checks passed."

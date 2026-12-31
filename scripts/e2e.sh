#!/usr/bin/env bash
# Live UI test: start the real backend on a throwaway database and agent workspace, run the jsdom
# suite in frontend/src/e2e against it, then stop the server and clean up.
#
#   scripts/e2e.sh                 # from anywhere; needs backend/.venv and frontend/node_modules
#   scripts/e2e.sh -t "/hisaab"    # extra arguments go to vitest
#
# Nothing is built or installed. The server is the same `uvicorn ff.api.app:create_app --factory`
# as in production, with the offline (scripted) providers. The suite makes a new founder per test, so
# code work is opened to every founder with FF_AGENT_OPERATORS='*' (refused when FF_ENV=production).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${FF_E2E_PORT:-8765}"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/ff-e2e.XXXXXX")"
SERVER_PID=""

cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

if curl -fsS --noproxy 127.0.0.1,localhost "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  echo "port $PORT is already serving something; stop it or set FF_E2E_PORT" >&2
  exit 1
fi
cp -R "$ROOT/scripts/e2e-sample" "$TMP/workspace"

cd "$ROOT/backend"
# shellcheck disable=SC1091
. .venv/bin/activate
FF_DATABASE_URL="sqlite:///$TMP/ff.db" \
FF_AGENT_WORKSPACE="$TMP/workspace" \
FF_AGENT_OPERATORS='*' \
FF_ENV=development \
  uvicorn ff.api.app:create_app --factory --host 127.0.0.1 --port "$PORT" --log-level warning \
  >"$TMP/server.log" 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 100); do
  if curl -fsS --noproxy 127.0.0.1,localhost "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then break; fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then echo "server exited:"; cat "$TMP/server.log"; exit 1; fi
  sleep 0.1
done
curl -fsS --noproxy 127.0.0.1,localhost "http://127.0.0.1:$PORT/healthz" >/dev/null || { echo "server did not start"; cat "$TMP/server.log"; exit 1; }
kill -0 "$SERVER_PID" 2>/dev/null || { echo "server exited:"; cat "$TMP/server.log"; exit 1; }

cd "$ROOT/frontend"
status=0
FF_API_URL="http://127.0.0.1:$PORT" npm run --silent test:live -- "$@" || status=$?
if [[ $status -ne 0 ]]; then
  echo "---- server log (last 60 lines) ----"
  tail -n 60 "$TMP/server.log" || true
fi
exit $status

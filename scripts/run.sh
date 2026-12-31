#!/usr/bin/env bash
# Run the whole app in one process: the API, the agent system, the MCP endpoint and the built
# frontend, on http://127.0.0.1:${FF_PORT:-8000}.
#   scripts/run.sh            # offline: scripted agents, no network, no key
#   FF_AGENT_PROVIDER=openai_compat FF_AGENT_LLM_URL=http://127.0.0.1:8080/v1 scripts/run.sh
# Run one process per database: the agent driver holds a lock file next to the database.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ -f "$ROOT/frontend/dist/index.html" ]] || { echo "No built frontend; run scripts/setup.sh first" >&2; exit 1; }

cd "$ROOT/backend"
# shellcheck disable=SC1091
. .venv/bin/activate
export FF_STATIC_DIR="${FF_STATIC_DIR:-$ROOT/frontend/dist}"
export FF_DATABASE_URL="${FF_DATABASE_URL:-sqlite:///$ROOT/backend/founders_factory.db}"
exec uvicorn ff.api.app:create_app --factory --host "${FF_HOST:-127.0.0.1}" --port "${FF_PORT:-8000}" --workers 1

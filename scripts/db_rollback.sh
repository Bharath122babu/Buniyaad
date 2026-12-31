#!/usr/bin/env bash
# Roll the database back to a backup (the newest when none is named). Stop the server first.
#   scripts/db_rollback.sh                 # shows what it would restore
#   scripts/db_rollback.sh --yes           # restores the newest backup
#   scripts/db_rollback.sh --file backups/founders_factory-...-before-migration-1.sqlite --yes
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/backend"
# shellcheck disable=SC1091
. .venv/bin/activate
python -m ff.runtime.backup list
python -m ff.runtime.backup restore "$@"

#!/usr/bin/env bash
# Cron wrapper for mb_live_monitor.
#
#   mblm_run.sh <lock name> <mblm arguments...>
#
# * reads MBLM_PYTHON and MBLM_DATA_DIR from an environment file
#   (default ~/.config/mblm/env, override with MBLM_ENV_FILE; see env.example),
#   so no interpreter or data path is hard-coded here or in the crontab;
# * takes a lock per <lock name> (normally the glacier id) so that a slow run
#   is never started twice;
# * execs the mblm CLI with the remaining arguments (python -P: the working
#   directory of cron is not put on the module search path, so a checkout
#   lying there cannot shadow the installed package).
#
# Crontab lines are generated with `mblm cron render`.
set -euo pipefail

ENV_FILE="${MBLM_ENV_FILE:-$HOME/.config/mblm/env}"
if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
fi
: "${MBLM_PYTHON:?MBLM_PYTHON is not set (define it in $ENV_FILE)}"
: "${MBLM_DATA_DIR:?MBLM_DATA_DIR is not set (define it in $ENV_FILE)}"

if [[ $# -lt 2 ]]; then
    echo "usage: $0 <lock name> <mblm arguments...>" >&2
    exit 2
fi
lock_name="$1"
shift

lock_dir="$MBLM_DATA_DIR/.locks"
mkdir -p "$lock_dir"
exec 9>"$lock_dir/$lock_name.lock"
if ! flock -n 9; then
    echo "$(date -u +%FT%TZ) $lock_name: previous run still active, skipping: $*"
    exit 0
fi

echo "$(date -u +%FT%TZ) $lock_name: mblm $*"
exec "$MBLM_PYTHON" -P -m mb_live_monitor.cli "$@"

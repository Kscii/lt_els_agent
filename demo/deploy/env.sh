# shellcheck shell=bash
DEMO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PROD=$(cd "$DEMO/../production" && pwd)
export ELS_STATE=${ELS_STATE:-$DEMO/.runtime}
export ELS_PROFILE=${ELS_PROFILE:-full}
[[ "$ELS_PROFILE" = full || "$ELS_PROFILE" = smoke ]] || { echo 'Invalid ELS_PROFILE' >&2; return 2; }
export ELS_DEPLOYMENT="$DEMO/config/$ELS_PROFILE.yaml"
export PYTHONPATH="$PROD:$DEMO"
export ELS_PORT=${ELS_PORT:-18443}
export DEMO_PORT=${DEMO_PORT:-8787}
export PATH="$DEMO/.venv/bin:$PATH"

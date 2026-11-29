#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
unset DEVFLOW_LINT_CMD
. .devflow/config.env
if [[ ! ${DEVFLOW_LINT_CMD:-} =~ [^[:space:]] ]]; then
  echo "devflow: configure DEVFLOW_LINT_CMD in .devflow/config.env" >&2
  exit 2
fi
exec bash -euo pipefail -c "$DEVFLOW_LINT_CMD"

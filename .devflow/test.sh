#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

unset DEVFLOW_TEST_CMD
. .devflow/config.env
if [[ ! ${DEVFLOW_TEST_CMD:-} =~ [^[:space:]] ]]; then
  echo "devflow: configure DEVFLOW_TEST_CMD in .devflow/config.env" >&2
  exit 2
fi
if [[ -z ${DEVFLOW_JUNIT:-} ]]; then
  report_dir=$(mktemp -d)
  trap 'rm -rf -- "$report_dir"' EXIT
  export DEVFLOW_JUNIT="$report_dir/tests.xml"
elif [[ -e $DEVFLOW_JUNIT || -L $DEVFLOW_JUNIT ]]; then
  echo "devflow: DEVFLOW_JUNIT must be a fresh path" >&2
  exit 2
fi
bash -euo pipefail -c "$DEVFLOW_TEST_CMD"
python3 .devflow/check.py --test-report "$DEVFLOW_JUNIT"

#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ "${1:-}" == "--tx-receipts" ]]; then
  # Stream tests only. The module under test must be the image-installed wheel,
  # never a source checkout or an application overlay. Isolated Python ignores
  # the image's source-containing WORKDIR and inherited PYTHONPATH.
  docker --host=unix:///var/run/docker.sock exec -i "${2:?container required}" \
    python -I -B -c 'import pathlib,sys
from teams_transcription import b_browser_tx
assert "site-packages" in pathlib.Path(b_browser_tx.__file__).parts
sys.argv=["tx-receipts",sys.argv[1]]
exec(compile(sys.stdin.read(),"<tx-receipt-fixture>","exec"))' "${3:?phase required}" \
    < tests/test_tx_failure_receipts.py
  exit 0
fi

# This entry point only creates disposable hosted resources; never Oracle.
python .devflow/hosted_verify.py
python .devflow/operate_export_proof.py
python .devflow/operate_proof.py
python .devflow/calendar_readback_proof.py
python .devflow/clause_runner.py --kind "${DEVFLOW_KIND:-pr}" --output "${DEVFLOW_EVIDENCE:-.devflow/evidence}/test-results.json"

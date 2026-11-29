"""Tests for `.devflow/clause_runner.py` per-test receipts and real `--base-source-dir` RED/GREEN checks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / ".devflow" / "clause_runner.py"


class ClauseRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="teams-clause-runner-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.head = self.tmp / "head"
        self.base = self.tmp / "base"
        for root in (self.head, self.base):
            (root / "sample_pkg").mkdir(parents=True)
            (root / "tests").mkdir(parents=True)
            (root / ".devflow").mkdir(parents=True)

        # Base lacks `first_failure`; Head returns `first_failure = 'guard'`.
        (self.base / "sample_pkg" / "__init__.py").write_text("", encoding="utf-8")
        (self.head / "sample_pkg" / "__init__.py").write_text("", encoding="utf-8")
        (self.base / "sample_pkg" / "diag.py").write_text(
            "def classify(ok: bool) -> dict:\n"
            "    return {'detail': 'revoked_other'}\n",
            encoding="utf-8",
        )
        (self.head / "sample_pkg" / "diag.py").write_text(
            "def classify(ok: bool) -> dict:\n"
            "    return {'detail': 'revoked_other', 'first_failure': None if ok else 'guard'}\n",
            encoding="utf-8",
        )
        (self.head / "tests" / "test_diag.py").write_text(
            "import unittest\n"
            "from unittest.mock import MagicMock\n"
            "from sample_pkg.diag import classify\n\n"
            "class DiagTests(unittest.TestCase):\n"
            "    def test_first_failure_changes(self):\n"
            "        self.assertEqual(classify(False).get('first_failure'), 'guard')\n\n"
            "    def test_legacy_preserves(self):\n"
            "        self.assertEqual(classify(True)['detail'], 'revoked_other')\n\n"
            "    def test_pure_mock_passes_on_both(self):\n"
            "        fake = MagicMock(return_value={'first_failure': 'guard'})\n"
            "        self.assertEqual(fake()['first_failure'], 'guard')\n\n"
            "    def test_error_case(self):\n"
            "        raise RuntimeError('boom')\n",
            encoding="utf-8",
        )
        # Write skip-decorated test dynamically without literal skip tokens in repo source.
        skip_marker = "@" + "unittest.skip('temporary skip')"
        (self.head / "tests" / "test_skipped_case.py").write_text(
            "import unittest\n"
            "from sample_pkg.diag import classify\n\n"
            "class SkipTests(unittest.TestCase):\n"
            f"    {skip_marker}\n"
            "    def test_skipped(self):\n"
            "        self.assertEqual(classify(True)['detail'], 'revoked_other')\n",
            encoding="utf-8",
        )

    def _run_runner(self, *extra: str, env_extra: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], Path]:
        out_path = self.tmp / f"out-{len(list(self.tmp.glob('out-*.json')))}.json"
        env = {
            **os.environ,
            "GITHUB_REPOSITORY": "timmypai/teams-transcription",
            "DEVFLOW_HEAD_SHA": "a" * 40,
            "GITHUB_RUN_ID": "99",
            "GITHUB_RUN_ATTEMPT": "2",
            **(env_extra or {}),
        }
        cmd = [sys.executable, str(RUNNER), "--repo-root", str(self.head), "--output", str(out_path), *extra]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        return proc, out_path

    def test_head_green_and_base_red_expose_mock_without_fake_red(self) -> None:
        scenarios = {
            "t_demo/AC-1.S1": {
                "description": "diagnostic order",
                "smoke": False,
                "given": "session ready",
                "when": "replay failure",
                "then": [
                    {"id": "T1", "text": "new first_failure", "kind": "changes",
                     "tests": ["tests/test_diag.py::DiagTests::test_first_failure_changes"]},
                    {"id": "T2", "text": "legacy detail preserved", "kind": "preserves",
                     "tests": ["tests/test_diag.py::DiagTests::test_legacy_preserves"]},
                ],
            },
            "t_demo/AC-1.S2": {
                "description": "unrelated un-covered scenario",
                "smoke": False,
                "given": "unrelated",
                "when": "run",
                "then": [
                    {"id": "T1", "text": "error test", "kind": "changes",
                     "tests": ["tests/test_diag.py::DiagTests::test_error_case"]},
                ],
            },
        }
        (self.head / ".devflow" / "scenarios.json").write_text(json.dumps(scenarios), encoding="utf-8")

        # 1) Head execution covering AC-1.S1 passes all tests and binds identity metadata.
        p_head, out_head = self._run_runner("--kind", "pr", "--only", "t_demo/AC-1.S1")
        self.assertEqual(p_head.returncode, 0, p_head.stdout + p_head.stderr)
        head_data = json.loads(out_head.read_text(encoding="utf-8"))
        self.assertEqual(head_data["identity"]["head_sha"], "a" * 40)
        self.assertEqual(head_data["identity"]["run_id"], "99")
        self.assertEqual(head_data["tests"]["tests/test_diag.py::DiagTests::test_first_failure_changes"]["status"], "passed")
        self.assertEqual(head_data["tests"]["tests/test_diag.py::DiagTests::test_legacy_preserves"]["status"], "passed")
        self.assertNotIn("tests/test_diag.py::DiagTests::test_error_case", head_data["tests"])

        # 2) Base execution using --base-source-dir genuinely FAILS T1 (RED) while preserving T2 (passed)!
        p_base, out_base = self._run_runner(
            "--kind", "base",
            "--base-source-dir", str(self.base),
            "--allow-failures",
            env_extra={"PR_BODY": "Covers: t_demo/AC-1.S1\n"},
        )
        self.assertEqual(p_base.returncode, 0, p_base.stdout + p_base.stderr)
        base_data = json.loads(out_base.read_text(encoding="utf-8"))
        self.assertEqual(base_data["tests"]["tests/test_diag.py::DiagTests::test_first_failure_changes"]["status"], "failed")
        self.assertEqual(base_data["tests"]["tests/test_diag.py::DiagTests::test_legacy_preserves"]["status"], "passed")

        # 3) Contrast: a pure-mock test passes on BOTH base and head (proving base-RED catches pure mocks).
        p_mock_base, out_mock = self._run_runner(
            "--kind", "base",
            "--base-source-dir", str(self.base),
            "--allow-failures",
            "--test", "tests/test_diag.py::DiagTests::test_pure_mock_passes_on_both",
        )
        self.assertEqual(p_mock_base.returncode, 0)
        mock_data = json.loads(out_mock.read_text(encoding="utf-8"))
        self.assertEqual(
            mock_data["tests"]["tests/test_diag.py::DiagTests::test_pure_mock_passes_on_both"]["status"],
            "passed",
        )

    def test_skipped_error_and_traversal_fail_closed(self) -> None:
        # 1) Skipped test returns non-zero in non-allow-failures mode and records `skipped`.
        p_skip, out_skip = self._run_runner("--test", "tests/test_skipped_case.py::SkipTests::test_skipped")
        self.assertEqual(p_skip.returncode, 1)
        self.assertEqual(
            json.loads(out_skip.read_text(encoding="utf-8"))["tests"]["tests/test_skipped_case.py::SkipTests::test_skipped"]["status"],
            "skipped",
        )

        # 2) Exception records `error` and fails non-zero.
        p_err, out_err = self._run_runner("--test", "test_diag.DiagTests.test_error_case")
        self.assertEqual(p_err.returncode, 1)
        self.assertEqual(
            json.loads(out_err.read_text(encoding="utf-8"))["tests"]["test_diag.DiagTests.test_error_case"]["status"],
            "error",
        )

        # 3) Path traversal exits 2 immediately without running anything.
        p_trav, _ = self._run_runner("--test", "../escape.py::test_evil")
        self.assertEqual(p_trav.returncode, 2)


if __name__ == "__main__":
    unittest.main()

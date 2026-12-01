"""Run the actual shell entrypoint's credential/argument preflight, without Docker."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class OperateEntrypointTests(unittest.TestCase):
    def run_preflight(self, op, args):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.devflow' / 'ui' / 'ops').mkdir(parents=True)
            script = root / '.devflow' / 'operate.sh'
            shutil.copyfile(Path(__file__).resolve().parents[1] / '.devflow' / 'operate.sh', script)
            (root / '.devflow' / 'config.env').write_text(
                'DEVFLOW_APP=teams-transcription\nDEVFLOW_SERVICE=teams-transcription\nDEVFLOW_APP_PORT=8080\n',
                encoding='utf-8',
            )
            (root / '.devflow' / 'ui' / 'ops' / 'calendar-occurrences.spec.ts').write_text('// op\n', encoding='utf-8')
            (root / '.devflow' / 'ui' / 'package.json').write_text(
                json.dumps({'devDependencies': {'@playwright/test': '1.52.0'}}), encoding='utf-8'
            )
            env = {key: value for key, value in os.environ.items() if not key.startswith('DEVFLOW_')
                   and key not in {'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT'}}
            env.update(DEVFLOW_OP=op, DEVFLOW_OP_ARGS=args)
            return subprocess.run(['bash', str(script)], env=env, capture_output=True, text=True, timeout=10)

    def test_invalid_op_name_is_rejected_before_docker(self):
        process = self.run_preflight('../escape', '{}')
        self.assertNotEqual(process.returncode, 0)
        self.assertIn('DEVFLOW_OP', process.stderr)

    def test_invalid_args_do_not_echo_private_input(self):
        process = self.run_preflight('calendar-occurrences', 'SYNTHETIC-PRIVATE-INPUT')
        self.assertNotEqual(process.returncode, 0)
        self.assertNotIn('SYNTHETIC-PRIVATE-INPUT', process.stdout + process.stderr)

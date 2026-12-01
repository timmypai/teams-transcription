"""Available regression, not original full discovery. No accounts or probes."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from xml.etree import ElementTree
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tests'), str(ROOT)]
EXCLUDED = {'test_bridge_integration.py', 'test_media_bridge.py'}
HOST_ROUTED = {'test_staging_compose.py'} if os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' else set()

class AvailableLoader(unittest.TestLoader):
    def _match_path(self, path, full_path, pattern):
        return path not in EXCLUDED | HOST_ROUTED and super()._match_path(path, full_path, pattern)


def main():
    output = Path(sys.argv[1])
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='teams-empty-codex-') as home:
        os.environ['CODEX_HOME'] = home
        if os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted' and Path('/workspace/.devflow/fixture-wheels').is_dir():
            import subprocess
            subprocess.run([sys.executable,'-m','pip','install','--no-index','--target','/tmp/testlibs',
                            '--find-links','/workspace/.devflow/fixture-wheels','websockets>=16,<17','jsonschema==4.26.0'],check=True)
            sys.path.insert(0,'/tmp/testlibs')
        only = (os.environ.get('DEVFLOW_TEST_ONLY') or '').strip()
        if only:
            only_path = Path(only)
            start_dir = str(ROOT / only_path.parent) if only_path.parent != Path('.') else str(ROOT)
            suite = unittest.TestLoader().discover(start_dir, pattern=only_path.name)
            shard, shards = 0, 1
        else:
            suite = AvailableLoader().discover(str(ROOT/'tests'))
            shard = int(os.environ.get('TEST_SHARD','0'))
            shards = int(os.environ.get('TEST_SHARDS','1'))
            assert 0 <= shard < shards <= 4
            if shard == 0 and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted':
                import asyncio
                from rtc_diagnostic import diagnose
                async def bounded_diagnostic():
                    async with asyncio.timeout(30):
                        await diagnose(output/'rtc-diagnostic.json')
                try:
                    asyncio.run(bounded_diagnostic())
                except Exception as exc:
                    (output/'rtc-diagnostic.json').write_text(json.dumps({'failure_type':type(exc).__name__}))
                    (output/'rtc-diagnostic.json').chmod(0o644)
            suite = unittest.TestSuite(list(suite)[shard::shards])
        class ProgressResult(unittest.TextTestResult):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.per_test = {}

            @staticmethod
            def _key(test):
                tid = test.id()
                parts = tid.split('.')
                if len(parts) >= 3:
                    return f"tests/{'/'.join(parts[:-2])}.py::{parts[-2]}::{parts[-1]}"
                return tid

            def startTest(self, test):
                super().startTest(test)
                (output/'progress.json').write_text(json.dumps({'test':test.id(),'started':self.testsRun}))

            def addSuccess(self, test):
                super().addSuccess(test)
                self.per_test[self._key(test)] = {'status': 'passed', 'error': ''}

            def addFailure(self, test, err):
                super().addFailure(test, err)
                self.per_test[self._key(test)] = {'status': 'failed', 'error': self._exc_info_to_string(err, test)[-1500:]}

            def addError(self, test, err):
                super().addError(test, err)
                self.per_test[self._key(test)] = {'status': 'error', 'error': self._exc_info_to_string(err, test)[-1500:]}

            def addSkip(self, test, reason):
                super().addSkip(test, reason)
                self.per_test[self._key(test)] = {'status': 'skipped', 'error': str(reason)[:500]}

        with (output/'regression.log').open('w') as log:
            result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=ProgressResult).run(suite)
    ident = {
        'repo': os.environ.get('GITHUB_REPOSITORY') or '',
        'head_sha': os.environ.get('DEVFLOW_HEAD_SHA') or os.environ.get('GITHUB_SHA') or '',
        'run_id': os.environ.get('GITHUB_RUN_ID') or '',
        'run_attempt': os.environ.get('GITHUB_RUN_ATTEMPT') or '',
        'workflow_ref': os.environ.get('GITHUB_WORKFLOW_REF') or '',
    }
    test_results = {
        'version': 1,
        'kind': os.environ.get('DEVFLOW_KIND') or 'test',
        'identity': ident,
        'shard': shard,
        'shards': shards,
        'tests': result.per_test,
    }
    receipt = dict(scope='available-regression-not-original-full-discovery',
                   python=sys.version, shard=shard, shards=shards, tests=result.testsRun, failures=len(result.failures),
                   errors=len(result.errors), skipped=len(result.skipped),
                   excluded_missing_source=sorted(EXCLUDED), routed_to_host_check=sorted(HOST_ROUTED),
                   success=result.wasSuccessful() and not result.skipped,
                   real_accounts_or_meetings=False)
    (output/'regression.json').write_text(json.dumps(receipt, indent=2)+'\n')
    (output/'test-results.json').write_text(json.dumps(test_results, indent=2)+'\n')
    junit_path = (os.environ.get('DEVFLOW_JUNIT') or '').strip()
    if junit_path:
        ts = ElementTree.Element(
            'testsuite',
            name='teams-transcription',
            tests=str(result.testsRun),
            failures=str(len(result.failures)),
            errors=str(len(result.errors)),
            skipped=str(len(result.skipped)),
        )
        for key, entry in sorted(result.per_test.items()):
            parts = key.split('::')
            tc = ElementTree.SubElement(
                ts,
                'testcase',
                classname=parts[1] if len(parts) >= 3 else parts[0],
                name=parts[-1],
            )
            st = entry['status']
            if st == 'failed':
                el = ElementTree.SubElement(tc, 'failure', message='assertion failed')
                el.text = entry['error']
            elif st == 'error':
                el = ElementTree.SubElement(tc, 'error', message='test error')
                el.text = entry['error']
            elif st == 'skipped':
                el = ElementTree.SubElement(tc, 'skipped', message=entry['error'] or 'skipped')
        jp = Path(junit_path)
        jp.parent.mkdir(parents=True, exist_ok=True)
        ElementTree.ElementTree(ts).write(jp, encoding='utf-8', xml_declaration=True)
        jp.chmod(0o644)
    # Some legacy tests change process umask. Evidence is synthetic/public-only;
    # the hosted uploader has a different UID from the nonroot app container.
    for name in ('regression.json','regression.log','progress.json','test-results.json'):
        (output/name).chmod(0o644)
    print(json.dumps(receipt))
    return 0 if receipt['success'] else 1

if __name__ == '__main__':
    raise SystemExit(main())

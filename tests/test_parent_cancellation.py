"""Reported orphan workers: Super message 15365592, parent runs 52572186453/52572416527.

https://github.com/QualityCopperShovel/client-builds/actions/runs/52572186453
Cleanup must never dispatch, cancel a sibling, or delete existing logs/artifacts.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('fallback', ROOT / 'scripts/macos_runner_fallback.py')
fallback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fallback)

BASE = 'repos/o/r/actions'
WORKFLOW = 'apple-client-validation-worker.yml'
OWNER = {'GITHUB_RUN_ID': '5', 'GITHUB_RUN_ATTEMPT': '2', 'GITHUB_JOB': 'core'}
REQUEST = 'mac-check-5-unique'


def run(status='queued', **changes):
    return dict(id=7, display_title=REQUEST, path=f'.github/workflows/{WORKFLOW}',
                status=status, conclusion='success' if status == 'completed' else None, **changes)


class ParentCancellationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name) / 'worker.json'
        self.environment = dict(OWNER, WORKER_STATE=str(self.state), WORKER_WORKFLOW=WORKFLOW,
                                GITHUB_REPOSITORY='o/r')
        self.env = patch.dict(os.environ, self.environment)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.record = dict(owner=OWNER, workflow=WORKFLOW, request_id=REQUEST, run_id=7)
        fallback.save_worker(self.record)

    def cleanup(self, responses):
        with patch.object(fallback, 'api', side_effect=responses) as api, \
                patch.object(fallback, 'note'), patch.object(fallback.time, 'sleep'):
            result = fallback.cleanup(BASE, WORKFLOW, sleep=lambda _: None)
        # No dispatch, artifact deletion, or unowned cancellation is permitted.
        for call in api.call_args_list:
            if len(call.args) > 1 and call.args[1] != 'GET':
                self.assertEqual(call.args, (BASE + '/runs/7/cancel', 'POST'))
        return result, api

    def test_cancel_only_owned_queued_or_running_child(self):
        for status in ('queued', 'in_progress', 'waiting', 'pending'):
            with self.subTest(status=status):
                result, api = self.cleanup([run(status), run(status), None, run('completed')])
                self.assertEqual(result, 0)
                self.assertEqual(api.call_count, 4)

    def test_completed_evidence_is_preserved(self):
        result, api = self.cleanup([run('completed'), run('completed')])
        self.assertEqual(result, 0)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(self.state.read_text(), json.dumps(self.record))

    def test_completion_between_listing_and_cancel_is_preserved(self):
        result, api = self.cleanup([run(), run('completed')])
        self.assertEqual(result, 0)
        self.assertEqual(api.call_count, 2)

    def test_completion_racing_cancel_is_benign(self):
        error = subprocess.CalledProcessError(1, ['gh', 'api'])
        result, _ = self.cleanup([run(), run(), error, run('completed'), run('completed')])
        self.assertEqual(result, 0)

    def test_api_cancel_failure_is_not_hidden(self):
        error = subprocess.CalledProcessError(1, ['gh', 'api'])
        with self.assertRaises(subprocess.CalledProcessError):
            self.cleanup([run(), run(), error, run()])

    def test_discovery_recovers_dispatch_window_and_ignores_sibling(self):
        self.record.pop('run_id')
        fallback.save_worker(self.record)
        sibling = dict(run(), id=8, display_title='mac-check-5-sibling')
        result, api = self.cleanup([
            {'workflow_runs': []}, {'workflow_runs': [sibling, run()]},
            run(), None, run('completed')])
        self.assertEqual(result, 0)
        self.assertIn('/workflows/' + WORKFLOW + '/runs?', api.call_args_list[0].args[0])

    def test_wrong_owner_attempt_job_workflow_or_child_are_refused(self):
        for key, value in [('GITHUB_RUN_ID', '6'), ('GITHUB_RUN_ATTEMPT', '3'),
                           ('GITHUB_JOB', 'simulator')]:
            with self.subTest(key=key), patch.dict(os.environ, {key: value}), \
                    patch.object(fallback, 'api') as api:
                with self.assertRaisesRegex(RuntimeError, 'ownership mismatch'):
                    fallback.cleanup(BASE, WORKFLOW)
                api.assert_not_called()
        for foreign in (dict(run(), display_title='mac-check-5-sibling'),
                        dict(run(), path='.github/workflows/iphone-launch-worker.yml')):
            with self.assertRaisesRegex(RuntimeError, 'identity mismatch'):
                self.cleanup([foreign])

    def test_no_dispatch_record_means_no_api_call(self):
        self.state.unlink()
        result, api = self.cleanup([])
        self.assertEqual(result, 0)
        api.assert_not_called()

    def test_cleanup_entry_point_never_dispatches(self):
        with patch.object(sys, 'argv', ['fallback.py', '--cleanup']), \
                patch.object(fallback, 'cleanup', return_value=0) as cleanup, \
                patch.object(fallback, 'dispatch') as dispatch:
            self.assertEqual(fallback.main(), 0)
        cleanup.assert_called_once_with(BASE, WORKFLOW)
        dispatch.assert_not_called()

    def test_ownership_is_durable_before_dispatch_and_before_wait(self):
        env = dict(GITHUB_REF_NAME='main', GITHUB_SHA='c' * 40)
        response = dict(run(), head_sha='c' * 40, html_url='https://example.test/7')
        def api(path, method='GET', body=None):
            state = json.loads(self.state.read_text())
            self.assertEqual(state['owner'], OWNER)
            self.assertEqual(state['request_id'], REQUEST)
            if method == 'POST':
                self.assertNotIn('run_id', state)
                return None
            return {'workflow_runs': [response]}
        with patch.dict(os.environ, env), patch.object(fallback.uuid, 'uuid4', return_value='unique'), \
                patch.object(fallback, 'api', side_effect=api), patch.object(fallback, 'note'):
            fallback.dispatch(BASE, WORKFLOW, {}, 'macos-15')
        self.assertEqual(json.loads(self.state.read_text())['run_id'], 7)

    def test_all_wrapper_jobs_run_cleanup_even_on_cancellation(self):
        for filename, names in [('apple-client-validation.yml', ('core', 'simulator')),
                                ('iphone-launch-check.yml', ('launch',))]:
            workflow = yaml.safe_load((ROOT / '.github/workflows' / filename).read_text())
            for name in names:
                job = workflow['jobs'][name]
                self.assertEqual(job['env']['WORKER_STATE'], '.mac-worker.json')
                self.assertIn('WORKER_WORKFLOW', job['env'])
                cleanup = job['steps'][-1]
                self.assertEqual(cleanup['if'], '${{ always() }}')
                self.assertEqual(cleanup['run'], 'python3 scripts/macos_runner_fallback.py --cleanup')
                self.assertLessEqual(cleanup['timeout-minutes'], 4)


if __name__ == '__main__':
    unittest.main()

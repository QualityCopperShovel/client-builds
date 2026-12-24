import importlib.util
import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('fallback', ROOT / 'scripts/macos_runner_fallback.py')
fallback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fallback)


def job(status='queued', conclusion=None, runner=0):
    return dict(status=status, conclusion=conclusion, runner_id=runner, steps=[])


class FallbackTests(unittest.TestCase):
    def test_verdict_decides_only_when_a_mac_ran(self):
        dropped = dict(job('completed', 'cancelled'), name='launch')
        ran = dict(job('completed', 'success', runner=5), name='retry_runner')
        verdict = lambda result: dict(job('completed', result, runner=9), name='verdict')
        run = {'conclusion': 'failure'}
        self.assertEqual(fallback.decided(run, [dropped, ran, verdict('success')]), 'success')
        self.assertEqual(fallback.decided(run, [dropped, ran, verdict('failure')]), 'failure')
        self.assertEqual(fallback.decided(run, [dropped, verdict('success')]), 'failure')

    def exercise(self, responses, runner='macos-15', age=0):
        now = datetime.now(timezone.utc).timestamp()
        run = {'id': 7, 'created_at': datetime.fromtimestamp(now-age, timezone.utc).isoformat()}
        tick = [0]
        def sleep(seconds):
            tick[0] += seconds
        with patch.object(fallback, 'api', side_effect=responses) as api, patch.object(fallback, 'note'):
            result = fallback.wait('repos/o/r/actions', run, runner, clock=lambda: tick[0], sleep=sleep)
        return result, tick[0], api

    def test_falls_back_only_after_five_minutes_and_cancellation(self):
        queued = {'status': 'queued', 'conclusion': None}
        completed = {'status': 'completed', 'conclusion': 'cancelled'}
        responses = [queued, {'jobs': [job()]}] * 31
        responses += [{'jobs': [job()]}, None, completed,
                      {'jobs': [job('completed', 'cancelled')]}]
        result, seconds, api = self.exercise(responses)
        self.assertEqual(result, 'fallback')
        self.assertEqual(seconds, 300)
        self.assertEqual(sum(call.args[-1] == 'POST' for call in api.call_args_list), 1)

    def test_started_test_failure_is_never_retried(self):
        result, _, api = self.exercise([
            {'status': 'completed', 'conclusion': 'failure'},
            {'jobs': [job('completed', 'failure', 42)]}], age=600)
        self.assertEqual(result, 'failure')
        self.assertFalse(any('/cancel' in c.args[0] for c in api.call_args_list))

    def test_completed_success_and_intel_failure_propagate(self):
        for runner, conclusion in [('macos-15', 'success'), ('macos-15-intel', 'failure')]:
            with self.subTest(runner=runner):
                result, _, api = self.exercise([
                    {'status': 'completed', 'conclusion': conclusion},
                    {'jobs': [job('completed', conclusion, 42)]}], runner=runner)
                self.assertEqual(result, conclusion)
                self.assertEqual(api.call_count, 2)

    def test_assignment_during_resample_preserves_failure(self):
        result, _, api = self.exercise([
            {'status': 'queued'}, {'jobs': [job()]},
            {'jobs': [job('in_progress', runner=42)]},
            {'status': 'completed', 'conclusion': 'failure'},
            {'jobs': [job('completed', 'failure', 42)]}], age=600)
        self.assertEqual(result, 'failure')
        self.assertFalse(any('/cancel' in c.args[0] for c in api.call_args_list))

    def test_assignment_during_cancel_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, 'during cancellation'):
            self.exercise([
                {'status': 'queued'}, {'jobs': [job()]}, {'jobs': [job()]}, None,
                {'status': 'completed', 'conclusion': 'cancelled'},
                {'jobs': [job('completed', 'cancelled', 42)]}], age=600)

    def test_missing_jobs_are_not_evidence_of_starvation(self):
        self.assertFalse(fallback.unassigned([]))
        self.assertFalse(fallback.unassigned([job('completed', 'skipped')]))
        self.assertFalse(fallback.unassigned([job('completed', 'failure', 42)]))

    def test_dispatch_keeps_exact_source_and_explicit_runner(self):
        inputs = {'source_commit': 'a'*40, 'source_revision': 'b'*40, 'verify_watchdog': True}
        env = {'GITHUB_RUN_ID': '5', 'GITHUB_REF_NAME': 'main', 'GITHUB_SHA': 'c'*40}
        response = {'workflow_runs': [{'display_title': 'mac-check-5-unique', 'head_sha': 'c'*40,
                                     'id': 7, 'html_url': 'https://example.test/7'}]}
        with patch.dict(os.environ, env), patch.object(fallback.uuid, 'uuid4', return_value='unique'), \
                patch.object(fallback, 'api', side_effect=[None, response]) as api, patch.object(fallback, 'note'):
            fallback.dispatch('base', 'iphone-launch-worker.yml', inputs, 'macos-15-intel')
        payload = api.call_args_list[0].args[2]['inputs']
        self.assertEqual(payload['source_commit'], inputs['source_commit'])
        self.assertEqual(payload['source_revision'], inputs['source_revision'])
        self.assertEqual(payload['runner'], 'macos-15-intel')
        self.assertEqual(payload['verify_watchdog'], 'true')

    def test_validation_workers_are_isolated_and_exclusion_is_intel_only(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/apple-client-validation-worker.yml').read_text())['jobs']
        for name in ('core', 'simulator'):
            self.assertEqual(jobs[name]['if'], f"inputs.check == '{name}'")
        script = next(s['run'] for s in jobs['simulator']['steps']
                      if s.get('name') == 'Test simulator interactions on that device')
        self.assertIn('if [ "$(uname -m)" = x86_64 ]; then', script)
        self.assertEqual(script.count('-skip-testing:'), 1)
        self.assertIn('-skip-testing:ExcessiveCodeUITests/ExcessiveCodeUITests/test4ClipboardMenuPastesWithOneTap', script)
        self.assertIn('screenshots/test-exclusions.txt', script)
        self.assertIn('"${exclusions[@]}" test-without-building', script)
        self.assertNotIn('continue-on-error', jobs['simulator'])


if __name__ == '__main__':
    unittest.main()

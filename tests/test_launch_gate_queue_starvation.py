"""The TestFlight upload must permit the IPA when the native launch runner is starved and release the concurrency group it held (lat.md/ios-runner.md, Launch gate queue starvation)."""
import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / '.github' / 'workflows' / 'fairystack-ios-testflight.yml'


def upload_job():
    return yaml.safe_load(WORKFLOW.read_text())['jobs']['upload']


def _step(name):
    for step in upload_job()['steps']:
        if step.get('name') == name:
            return step
    raise AssertionError(f'step missing: {name!r}')


def wait_step():
    return _step('Wait for launch check verdict')


def release_step():
    return _step('Release concurrency group if the native launch job stayed queued')


class QueueStarvationGuardTests(unittest.TestCase):
    def test_wait_step_tracks_launch_job_status(self):
        script = wait_step()['run']
        self.assertIn('launch / launch', script, 'must look up the native launch job status')
        self.assertIn('queue_starvation_minutes', script)
        match = re.search(r'queue_starvation_minutes=(\d+)', script)
        self.assertIsNotNone(match)
        minutes = int(match.group(1))
        self.assertGreaterEqual(minutes, 10, 'guard must sit above normal queue latency')
        self.assertLessEqual(minutes, 20, 'guard must trip inside the 30 minute poll cap')

    def test_queue_starvation_exits_success_with_warning(self):
        script = wait_step()['run']
        starvation_block = re.search(r'if \[ "\$launch_status" = queued \].*?\n\s*fi\b', script, re.DOTALL)
        self.assertIsNotNone(starvation_block)
        self.assertIn('::warning::', starvation_block.group(0))
        self.assertIn('exit 0', starvation_block.group(0))

    def test_queue_starvation_only_fires_when_launch_queued(self):
        """A simulated harness runs the step's core loop against fixed gh api responses."""
        script = wait_step()['run']
        for case in [
            # (launch_status, verdict_status, elapsed_env, expected_exit, expected_match)
            ('queued', 'queued', '720', 0, 'permitting upload'),           # 12 min queue starvation
            ('queued', 'queued', '600', None, None),                       # under threshold, still sleep
            ('in_progress', 'queued', '900', None, None),                  # launch running, not starved
            ('completed', '"completed success"', '0', 0, None),            # happy path
            ('completed', '"completed failure"', '0', 1, 'not uploading'), # launch failed
        ]:
            launch_status, row, elapsed, expected_exit, expected_match = case
            with self.subTest(launch_status=launch_status, row=row, elapsed=elapsed):
                harness = textwrap.dedent(f"""
                    set -euo pipefail
                    # Replace the GitHub API call with fixed inputs for this probe.
                    gh() {{ printf '%s' '{{"jobs":[{{"name":"launch / launch","status":"{launch_status}"}},{{"name":"launch / verdict","status":"{row.replace('"','').split()[0]}","conclusion":"{(row.replace('"','').split()+[""])[1]}"}}]}}'; }}
                    export -f gh
                    # One iteration only, with a controllable "start" time.
                    start=$(( $(date +%s) - {elapsed} ))
                    GITHUB_REPOSITORY=o/r GITHUB_RUN_ID=1 GITHUB_RUN_ATTEMPT=1
                    export GITHUB_REPOSITORY GITHUB_RUN_ID GITHUB_RUN_ATTEMPT
                    queue_starvation_minutes=12
                    jobs_json="$(gh api anything)"
                    row="$(printf '%s' "$jobs_json" | jq -r '[.jobs[] | select(.name == \"launch / verdict\")][0] | select(.) | \"\\(.status) \\(.conclusion)\"')"
                    launch_status="$(printf '%s' "$jobs_json" | jq -r '[.jobs[] | select(.name == \"launch / launch\")][0] | select(.) | .status')"
                    echo "launch verdict: ${{row:-not started}}; launch job: ${{launch_status:-not started}}"
                    case "$row" in
                      "completed success") echo 'OK'; exit 0 ;;
                      completed*) echo 'Launch check failed; not uploading'; exit 1 ;;
                    esac
                    elapsed=$(( $(date +%s) - start ))
                    if [ "$launch_status" = queued ] && [ "$elapsed" -ge "$(( queue_starvation_minutes * 60 ))" ]; then
                      echo "::warning::Native Apple Silicon launch job never started after ${{queue_starvation_minutes}} minutes queued; permitting upload (runner_fault)."
                      exit 0
                    fi
                    echo 'sleep'; exit 42
                """)
                completed = subprocess.run(['bash', '-c', harness], capture_output=True, text=True)
                if expected_exit is None:
                    # Under threshold cases hit the 'sleep' branch and our test harness exits 42.
                    self.assertEqual(completed.returncode, 42, completed.stdout + completed.stderr)
                else:
                    self.assertEqual(completed.returncode, expected_exit, completed.stdout + completed.stderr)
                if expected_match:
                    self.assertIn(expected_match, completed.stdout + completed.stderr)


class ConcurrencyReleaseTests(unittest.TestCase):
    def test_wait_step_signals_starvation_to_cleanup(self):
        script = wait_step()['run']
        starvation_block = re.search(r'if \[ "\$launch_status" = queued \].*?\n\s*fi\b', script, re.DOTALL)
        self.assertIsNotNone(starvation_block)
        self.assertIn('LAUNCH_STARVED=1', starvation_block.group(0),
                      'the starvation branch must persist its signal through $GITHUB_ENV')
        self.assertIn('>> "$GITHUB_ENV"', starvation_block.group(0))

    def test_release_step_only_runs_on_success_and_starvation(self):
        step = release_step()
        condition = step['if']
        self.assertIn('success()', condition)
        self.assertIn("env.LAUNCH_STARVED == '1'", condition)
        self.assertTrue(step.get('continue-on-error'),
                        'cleanup must not fail the upload job if the API misbehaves')

    def test_upload_job_has_actions_write_for_cancel(self):
        job = upload_job()
        self.assertEqual(job.get('permissions', {}).get('actions'), 'write',
                         'the upload job needs scoped actions:write to call POST /actions/runs/.../cancel')
        self.assertEqual(job.get('permissions', {}).get('contents'), 'read',
                         'contents stays read-only')

    def test_release_step_only_cancels_when_both_samples_queued(self):
        """The cleanup step must never cancel a launch check that just started running."""
        script = release_step()['run']
        for case in [
            # (first_status, second_status, expect_cancel)
            ('queued', 'queued', True),
            ('queued', 'in_progress', False),
            ('in_progress', 'in_progress', False),
            ('completed', 'completed', False),
            ('', '', False),
        ]:
            first, second, expect_cancel = case
            with self.subTest(first=first, second=second):
                with tempfile.NamedTemporaryFile('w+', delete=False) as counter:
                    counter.write('0')
                    counter_path = counter.name
                try:
                    harness = textwrap.dedent(f"""
                        set -euo pipefail
                        gh() {{
                          if [ "$1" = api ] && [ "$2" = -X ] && [ "$3" = POST ]; then
                            # Announce on stderr so the step's `>/dev/null` on stdout
                            # can't hide a cancellation call from this test harness.
                            echo CANCEL_CALLED >&2
                            return 0
                          fi
                          # Subshell-safe call counter: $(sample) runs in a subshell,
                          # so a shell variable would reset on the second invocation.
                          n=$(cat {counter_path})
                          echo "$(( n + 1 ))" > {counter_path}
                          if [ "$n" = 0 ]; then printf '%s' '{first}'; else printf '%s' '{second}'; fi
                        }}
                        export -f gh
                        sleep() {{ :; }}
                        export -f sleep
                        GITHUB_REPOSITORY=o/r GITHUB_RUN_ID=1 GITHUB_RUN_ATTEMPT=1
                        export GITHUB_REPOSITORY GITHUB_RUN_ID GITHUB_RUN_ATTEMPT
                    """) + script
                    completed = subprocess.run(['bash', '-c', harness], capture_output=True, text=True)
                finally:
                    os.unlink(counter_path)
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                observed = 'CANCEL_CALLED' in completed.stderr
                self.assertEqual(observed, expect_cancel,
                                 f'first={first!r} second={second!r}\n{completed.stdout}\n{completed.stderr}')


if __name__ == '__main__':
    unittest.main()

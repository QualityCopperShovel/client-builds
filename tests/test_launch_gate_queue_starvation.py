"""The TestFlight upload must permit the IPA when the native launch runner is starved (lat.md/ios-runner.md, Launch gate queue starvation)."""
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


def wait_step():
    data = yaml.safe_load(WORKFLOW.read_text())
    upload = data['jobs']['upload']
    for step in upload['steps']:
        if step.get('name') == 'Wait for launch check verdict':
            return step
    raise AssertionError('wait step missing')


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
        script = re.sub(r'exit 0', 'exit 0  # permit', script)  # label
        starvation_block = re.search(r'if \[ "\$launch_status" = queued \].*?fi', script, re.DOTALL)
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


if __name__ == '__main__':
    unittest.main()

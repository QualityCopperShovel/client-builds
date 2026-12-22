"""Each validation job's cap must exceed the sum of its bounded step deadlines (lat.md/ios-runner.md, Job budget)."""
import re
import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / '.github' / 'workflows' / 'apple-client-validation-worker.yml'
# `python3 .../run_with_timeout.py 300 cmd` and the `bounded 300 cmd` shorthand defined in several steps.
DEADLINE = re.compile(r'(?:run_with_timeout\.py"?|(?<![\w$])bounded)\s+(\d+)\b')
# capture_input wraps one bounded call; each call site spends that bound once more.
HELPER_CALL = re.compile(r'^\s*capture_input\s+\S', re.MULTILINE)
HELPER_DEF = re.compile(r'capture_input\(\)\s*\{.*?\n\s*\}', re.DOTALL)


def bounded_seconds(script):
    total = 0
    for definition in HELPER_DEF.findall(script):
        bounds = [int(n) for n in DEADLINE.findall(definition)]
        total += sum(bounds) * (len(HELPER_CALL.findall(script)) - 1)
    return total + sum(int(n) for n in DEADLINE.findall(script))


def jobs():
    data = yaml.safe_load(WORKFLOW.read_text())
    return data['jobs']


class ValidationBudgetTests(unittest.TestCase):
    def test_every_job_has_a_cap(self):
        for name, job in jobs().items():
            with self.subTest(job=name):
                self.assertIsInstance(job.get('timeout-minutes'), int)

    def test_job_cap_exceeds_summed_step_deadlines(self):
        for name, job in jobs().items():
            scripts = [step['run'] for step in job['steps'] if 'run' in step]
            total = sum(bounded_seconds(script) for script in scripts)
            with self.subTest(job=name, bounded_seconds=total):
                self.assertGreater(total, 0)
                self.assertLess(total, job['timeout-minutes'] * 60)

    def test_runtime_discovery_is_one_bounded_query(self):
        script = next(step['run'] for step in jobs()['simulator']['steps']
                      if step.get('name') == 'Discover simulator runtimes')
        query = re.search(r'bounded (\d+) "\$simctl" list runtimes -j', script)
        self.assertIsNotNone(query, 'the runtime query must run through the timeout helper')
        self.assertEqual(script.count('list runtimes'), 1, 'no retry or fallback query')
        self.assertGreaterEqual(int(query[1]), 420, 'measured cold-start mount time needs at least 420 s')

    def test_helper_accounting_counts_each_call_site(self):
        script = 'capture_input() {\n  python3 x/run_with_timeout.py 15 "$@"\n}\ncapture_input a cmd\ncapture_input b cmd\nbounded 100 cmd\n'
        self.assertEqual(bounded_seconds(script), 15 * 2 + 100)

    def test_core_tests_stream_output_and_allow_intel_fallback_budget(self):
        step = next(step for step in jobs()['core']['steps']
                    if step.get('name') == 'Test core contracts')
        self.assertEqual(step.get('env', {}).get('NSUnbufferedIO'), 'YES')
        self.assertIn('--verbose', step['run'])
        bounds = [int(n) for n in DEADLINE.findall(step['run'])]
        self.assertEqual(len(bounds), 1)
        self.assertGreaterEqual(bounds[0], 600, 'macos-15-intel fallback needs >= 600s for 30 core tests')


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3
"""Run one isolated Mac check; replace only an unassigned arm64 run after 5m.

Separate child runs let GitHub's supported run-cancel API retire the queued job
without interrupting a sibling validation job that already acquired a runner.
"""
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

QUEUE_SECONDS = 300
# The launch check times the app against 2-second limits. Intel Macs failed it 7 times out of 7 on
# Dec 22-23 while the same build opened normally on arm64, so wait longer for arm64 before settling.
LAUNCH_QUEUE_SECONDS = 1500
POLL_SECONDS = 10


def api(path, method='GET', body=None):
    command = ['gh', 'api', '--method', method, path]
    if body is not None:
        command += ['--input', '-']
    result = subprocess.run(command, input=json.dumps(body) if body is not None else None,
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        print(f'GitHub API {method} {path} failed: {(result.stderr or result.stdout).strip()[:500]}', flush=True)
        result.check_returncode()
    return json.loads(result.stdout) if result.stdout.strip() else None


def assigned(jobs):
    return any(j.get('runner_id') or j.get('runner_name') or j.get('steps')
               for j in jobs if j['conclusion'] != 'skipped')


def unassigned(jobs):
    active = [j for j in jobs if j['conclusion'] != 'skipped']
    return bool(active) and not assigned(active) and all(
        j['status'] == 'queued' or
        (j['status'] == 'completed' and j['conclusion'] in ('cancelled', 'failure', 'timed_out'))
        for j in active)


def decided(state, jobs):
    """The launch worker's verdict job decides when a Mac really ran the check.

    Its run still reads as failed when GitHub dropped the first job unassigned and
    the retry reached a verdict (run 51468609925).
    """
    verdict = next((j for j in jobs if j.get('name') == 'verdict' and j['status'] == 'completed'), None)
    macs = [j for j in jobs if j.get('name') != 'verdict']
    return verdict['conclusion'] if verdict and assigned(macs) else state['conclusion']


def note(message):
    print(message, flush=True)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as out:
            out.write(message + '\n\n')


def save_worker(state):
    """Persist ownership before dispatch so cancellation can recover an in-flight POST."""
    if not os.environ.get('WORKER_STATE'):
        return
    path = Path(os.environ['WORKER_STATE'])
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(state))
    temporary.replace(path)


def cleanup(base, workflow, sleep=time.sleep):
    """Retire only this job's unfinished child; never dispatch or remove evidence."""
    path = Path(os.environ['WORKER_STATE'])
    if not path.exists():
        note('No worker dispatch recorded; nothing to retire.')
        return 0
    state = json.loads(path.read_text())
    owner = {key: os.environ[key] for key in
             ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'GITHUB_JOB')}
    if state['owner'] != owner or state['workflow'] != workflow:
        raise RuntimeError('Worker cleanup ownership mismatch; refusing cancellation')
    request_id = state['request_id']
    if not request_id.startswith(f"mac-check-{owner['GITHUB_RUN_ID']}-"):
        raise RuntimeError('Worker request does not belong to this parent')
    # A cancelled dispatch step may not have observed the accepted run yet.
    # Match its unique persisted request, never all children of the parent.
    for attempt in range(18):
        if state.get('run_id'):
            runs = [api(f"{base}/runs/{state['run_id']}")]
        else:
            runs = api(f'{base}/workflows/{workflow}/runs?event=workflow_dispatch&per_page=100')['workflow_runs']
        matches = [run for run in runs if run['display_title'] == request_id and
                   run['path'] == f'.github/workflows/{workflow}']
        if len(matches) > 1:
            raise RuntimeError('Ambiguous worker ownership; refusing cancellation')
        if matches:
            run = matches[0]
            run_path = f"{base}/runs/{run['id']}"
            # Resample even after listing: evidence may have completed meanwhile.
            run = api(run_path)
            if run['display_title'] != request_id or run['path'] != f'.github/workflows/{workflow}':
                raise RuntimeError('Worker identity changed; refusing cancellation')
            if run['status'] == 'completed':
                note(f"Owned worker {run['id']} already completed ({run['conclusion']}); preserving evidence.")
                return 0
            try:
                api(run_path + '/cancel', 'POST')
            except subprocess.CalledProcessError:
                # GitHub rejects cancel if the worker completed between GET and POST.
                if api(run_path)['status'] != 'completed':
                    raise
            for _ in range(18):
                if api(run_path)['status'] == 'completed':
                    break
                sleep(2)
            else:
                raise RuntimeError(f"Owned worker {run['id']} has not finished cancelling; inspect Actions")
            note(f"Retired unfinished owned worker {run['id']}; logs and artifacts remain available.")
            return 0
        if state.get('run_id'):
            raise RuntimeError('Recorded worker identity mismatch; refusing cancellation')
        if attempt < 17:
            sleep(POLL_SECONDS)
    raise RuntimeError(f'Could not locate recorded worker {request_id}; inspect Actions')


def dispatch(base, workflow, inputs, runner):
    request_id = f"mac-check-{os.environ['GITHUB_RUN_ID']}-{uuid.uuid4()}"
    state = {'owner': {key: os.environ.get(key, '') for key in
                       ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'GITHUB_JOB')},
             'workflow': workflow, 'request_id': request_id}
    save_worker(state)
    payload = dict(inputs, runner=runner, request_id=request_id)
    if os.environ.get('WORKER_CHECK'):
        payload['check'] = os.environ['WORKER_CHECK']
    # Dispatch booleans must be strings. No credentials or private source enter this payload.
    payload = {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in payload.items()}
    api(f'{base}/workflows/{workflow}/dispatches', 'POST',
        {'ref': os.environ['GITHUB_REF_NAME'], 'inputs': payload})
    for _ in range(18):
        runs = api(f'{base}/workflows/{workflow}/runs?event=workflow_dispatch&per_page=100')['workflow_runs']
        matches = [r for r in runs if r['display_title'] == request_id]
        if len(matches) == 1:
            run = matches[0]
            save_worker(dict(state, run_id=run['id']))
            if run['head_sha'] != os.environ['GITHUB_SHA']:
                api(f"{base}/runs/{run['id']}/cancel", 'POST')
                raise RuntimeError('Workflow ref changed during dispatch; rerun from the current revision')
            note(f"{runner}: [worker run]({run['html_url']})")
            return run
        time.sleep(POLL_SECONDS)
    raise RuntimeError(f'Could not locate dispatched worker {request_id}; inspect Actions before retrying')


def wait(base, run, runner, clock=time.monotonic, sleep=time.sleep):
    path = f"{base}/runs/{run['id']}"
    created = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
    limit = LAUNCH_QUEUE_SECONDS if os.environ.get('WORKER_WORKFLOW') == 'iphone-launch-worker.yml' else QUEUE_SECONDS
    deadline = clock() + max(0, limit - (datetime.now(timezone.utc) - created).total_seconds())
    started = False
    while True:
        state = api(path)
        jobs = api(path + '/jobs?filter=latest&per_page=100')['jobs']
        started = started or assigned(jobs)
        if runner == 'macos-15' and not started and clock() >= deadline and unassigned(jobs):
            # Resample before cancelling. A runner assigned at any observed point
            # owns the result, even if its test immediately fails.
            fresh = api(path + '/jobs?filter=latest&per_page=100')['jobs']
            if not unassigned(fresh):
                started = started or assigned(fresh)
                continue
            if state['status'] != 'completed':
                api(path + '/cancel', 'POST')
                for _ in range(18):
                    state = api(path)
                    if state['status'] == 'completed':
                        break
                    sleep(POLL_SECONDS)
                else:
                    raise RuntimeError('Queued arm64 worker did not cancel; no duplicate dispatched')
            final = api(path + '/jobs?filter=latest&per_page=100')['jobs']
            if assigned(final):
                raise RuntimeError('Mac acquired a runner during cancellation; inspect result before rerunning')
            note(f'Arm64 had no runner after {limit // 60} minutes; retired its queued run and selecting Intel.')
            return 'fallback'
        if state['status'] == 'completed':
            # A platform may terminate an unassigned job before our five-minute
            # sample. It still qualifies, but a started failure never does.
            if runner == 'macos-15' and not started and unassigned(jobs):
                sleep(POLL_SECONDS)
                continue
            conclusion = decided(state, jobs)
            note(f"Worker conclusion: {conclusion}")
            return conclusion
        sleep(POLL_SECONDS)


def main():
    base = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions"
    workflow = os.environ['WORKER_WORKFLOW']
    if workflow not in ('apple-client-validation-worker.yml', 'iphone-launch-worker.yml'):
        raise ValueError('Unsupported worker workflow')
    if sys.argv[1:] == ['--cleanup']:
        return cleanup(base, workflow)
    if sys.argv[1:]:
        raise ValueError('Unsupported arguments')
    inputs = json.loads(os.environ['WORKER_INPUTS'])
    runner = inputs.pop('runner', None) or 'macos-15'
    # A called workflow also sees its caller's inputs; the TestFlight upload's own one is refused by the worker.
    inputs.pop('build_number', None)
    if runner not in ('macos-15', 'macos-15-intel'):
        raise ValueError('Unsupported runner')
    for selected in ([runner, 'macos-15-intel'] if runner == 'macos-15' else [runner]):
        run = dispatch(base, workflow, inputs, selected)
        outcome = wait(base, run, selected)
        if outcome != 'fallback':
            return 0 if outcome == 'success' else 1
    return 1


if __name__ == '__main__':
    raise SystemExit(main())

"""Manual desktop RPC. No watcher, network listener, scheduler or GPU process."""
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import time
from .io import Invalid, atomic_json, checked_path, digest, read_json, task_lock

RUNTIME = Path(os.environ.get('KYNO_METRICS_RUNTIME', Path.home() / '.local/state/kyno/interface-metrics'))
ACTIVE = {'starting', 'preparing', 'running'}


def root_path(value):
    if not isinstance(value, str) or not value.startswith('/') or len(value) > 4096:
        raise Invalid('invalid_task_root')
    root = Path(value)
    checked_path(root, 'analysis/interface_metrics')
    if not root.is_dir() or root == Path('/'):
        raise Invalid('task_directory_missing')
    return root


def job_path(runtime, root):
    return checked_path(runtime, 'jobs/' + digest(str(root)) + '.json')


def process_identity(pid):
    try:
        # /proc/<pid>/stat field 22; comm may contain spaces and parentheses.
        fields = Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()
        return fields[19] if fields[0] != 'Z' else None
    except (OSError, IndexError):
        return None


def state(root, runtime=RUNTIME):
    path = job_path(runtime, root)
    if not path.exists():
        return {'state': 'not_started'}
    job = read_json(path, 128 * 1024**2)
    result = {k: job[k] for k in ('state', 'operation_id', 'reason', 'exit_code') if k in job}
    result['skipped_models'] = len(job.get('skipped', []))
    if job['state'] in ACTIVE:
        if not job.get('process_identity') or process_identity(job['pid']) != job['process_identity']:
            result.update(state='interrupted', reason='worker_exited_without_terminal_state')
        else:
            progress = checked_path(root, 'analysis/interface_metrics/status.json')
            if progress.exists() and job.get('request_sha256'):
                detail = read_json(progress)
                if detail.get('request_sha256') == job['request_sha256']:
                    result.update({k: detail[k] for k in ('processed', 'total', 'cache_hits', 'partial') if k in detail})
    return result


def start(root, payload, runtime=RUNTIME, spawn=subprocess.Popen):
    operation = payload.get('operation_id')
    if not isinstance(operation, str) or not re.fullmatch('[a-f0-9]{32}', operation):
        raise Invalid('invalid_operation_id')
    if not runtime.is_dir():
        raise Invalid('component_not_installed')
    path = job_path(runtime, root)
    if path.exists() and state(root, runtime)['state'] in ACTIVE:
        return state(root, runtime)
    with task_lock(runtime, str(root) + '/desktop-launch'):
        if path.exists():
            old = read_json(path, 128 * 1024**2)
            current = state(root, runtime)
            # A retry of a lost acknowledgement never starts another worker.
            if old['operation_id'] == operation or current['state'] in ACTIVE:
                return current
        job = {'component': 'interface-metrics', 'state': 'starting', 'operation_id': operation,
               'task_root': str(root), 'payload': payload}
        atomic_json(path, job)
        worker = Path(__file__).parents[1] / 'run.py'
        try:
            process = spawn([sys.executable, '-B', str(worker), 'desktop-worker', '--task-root', str(root),
                             '--runtime', str(runtime)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
            job.update(pid=process.pid, process_identity=process_identity(process.pid))
            atomic_json(path, job)
        except Exception:
            job.update(state='failed', reason='worker_launch_failed', exit_code=1)
            atomic_json(path, job)
            raise Invalid('worker_launch_failed') from None
    return {'state': 'starting', 'operation_id': operation}


def worker(root, runtime, params):
    from .batch import run, validate_request
    from .desktop_request import prepare
    path = job_path(runtime, root)
    # Parent publishes PID before releasing this lock. Keep it for the whole run;
    # another start uses nonblocking locking and cannot replace an active request.
    lock = None
    for attempt in range(100):
        candidate = task_lock(runtime, str(root) + '/desktop-launch')
        try:
            candidate.__enter__()
            lock = candidate
            break
        except Invalid as exc:
            if str(exc) != 'task_already_running':
                raise
            time.sleep(.05)
    if lock is None:
        raise Invalid('launch_handshake_timeout')
    try:
        job = read_json(path, 128 * 1024**2)
        try:
            job.update(state='preparing')
            atomic_json(path, job)
            request, skipped = prepare(root, job['payload'], params)
            validate_request(request, params)
            job.update(state='running', request_sha256=digest(request), skipped=skipped)
            atomic_json(path, job)
            result = run(root, request, runtime, params)
            job.update(state=result['state'], exit_code=result['exit_code'])
            if skipped and job['state'] == 'complete':
                job.update(state='partial', exit_code=2)
        except Exception as exc:
            job.update(state='failed', exit_code=1, reason=str(exc) if isinstance(exc, Invalid) else type(exc).__name__)
        atomic_json(path, job)
        return {k: job[k] for k in ('state', 'exit_code')}
    finally:
        lock.__exit__(None, None, None)


def rpc(payload, runtime=RUNTIME):
    if not isinstance(payload, dict):
        raise Invalid('invalid_desktop_request')
    root = root_path(payload.get('task_root'))
    action = payload.get('action')
    if action == 'model_scores':
        from .score_index import lookup
        return lookup(root, payload.get('paths'))
    if action == 'register_scores':
        if os.geteuid() == 0:
            raise Invalid('run_as_task_owner_not_root')
        from .score_jobs import register
        return register(root, runtime, payload)
    if action == 'start':
        if os.geteuid() == 0:
            raise Invalid('run_as_task_owner_not_root')
        return start(root, payload, runtime)
    current = state(root, runtime)
    if action == 'status':
        return current
    if action in {'results', 'summary'}:
        from .batch import verify_results
        if current['state'] in ACTIVE:
            raise Invalid('calculation_still_running')
        if current['state'] not in {'complete', 'partial'}:
            raise Invalid('results_not_ready')
        output = checked_path(root, 'analysis/interface_metrics')
        job = read_json(job_path(runtime, root), 128 * 1024**2)
        status = read_json(checked_path(output, 'status.json'))
        if status['request_sha256'] != job.get('request_sha256'):
            raise Invalid('result_job_identity_mismatch')
        from .io import sha
        if action == 'summary':
            summary = checked_path(output, 'summary.csv')
            expected = status.get('summary_sha256')
            if not expected:
                manifest = checked_path(output, 'manifest.json')
                if sha(manifest) != status.get('manifest_sha256'):
                    raise Invalid('manifest_changed')
                expected = read_json(manifest, 128 * 1024**2)['summary_sha256']
            if sha(summary) != expected:
                raise Invalid('summary_changed')
            return {'size_bytes': summary.stat().st_size, 'sha256': expected}
        verify_results(output)
        return {'state': current['state'], 'files': [
            {'name': name, 'sha256': sha(output / name), 'size_bytes': (output / name).stat().st_size}
            for name in ('metrics.jsonl', 'summary.csv', 'manifest.json', 'status.json')]}
    raise Invalid('unsupported_desktop_action')

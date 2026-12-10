IN_PROCESS = True
MODE = 'snapshot'
SELECTED = {}
PREVIEW_LIMIT = 100000
VERIFY_NATIVE_INPUTS = False
COMPRESS = False
PROGRESS_CURSOR = None
MAX_FILE_RECORDS = 500000
SELECTED_REVISION = None
PERSISTENT = False
EXPECTED_ARCHIVE_SHA = ''

import hashlib as _al_hashlib
import json as _al_jsonlib
import os as _al_os
from pathlib import Path as _al_Path
import re as _al_re
import stat as _al_stat

_AL_MANIFEST_CACHE = {}
_AL_CHECK_HOOK = None
_AL_UUID = '933c9d0b-20c3-4508-829b-213ad398f17f'

def _al_need(ok, code):
    if not ok:
        raise ValueError('archive_' + code)

def _al_check():
    if callable(_AL_CHECK_HOOK):
        _AL_CHECK_HOOK()

def _al_pairs(items):
    result = {}
    for key, value in items:
        _al_need(key not in result, 'duplicate_json_key')
        result[key] = value
    return result

def _al_parse(raw):
    def reject(value):
        raise ValueError('archive_nonfinite_json')
    try:
        value = _al_jsonlib.loads(raw, object_pairs_hook=_al_pairs, parse_constant=reject)
    except (UnicodeError, _al_jsonlib.JSONDecodeError, RecursionError):
        raise ValueError('archive_invalid_json') from None
    _al_need(isinstance(value, dict), 'json_object_required')
    return value

def _al_absolute(value):
    _al_need(isinstance(value, (str, _al_Path)), 'invalid_path')
    path = _al_Path(value)
    _al_need(path.is_absolute() and '..' not in path.parts, 'invalid_absolute_path')
    _al_need(str(path) == str(value), 'noncanonical_path')
    return path

def _al_nolinks(path, kind=None):
    path = _al_absolute(path)
    try:
        for parent in reversed([path, *path.parents]):
            s = parent.lstat()
            _al_need(not _al_stat.S_ISLNK(s.st_mode), 'symlink')
        if kind == 'file':
            _al_need(_al_stat.S_ISREG(s.st_mode) and s.st_nlink == 1, 'nonregular_or_linked_file')
        elif kind == 'dir':
            _al_need(_al_stat.S_ISDIR(s.st_mode), 'directory_required')
        return path
    except OSError:
        raise ValueError('archive_path_unavailable') from None

def _al_sha(value):
    _al_need(isinstance(value, str) and _al_re.fullmatch('[a-f0-9]{64}', value), 'invalid_sha')
    return value

def _al_stamp(path):
    s = path.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

def _al_raw(path, limit=8 * 1024 * 1024):
    path = _al_nolinks(path, 'file')
    stamp = _al_stamp(path)
    _al_need(stamp[2] <= limit, 'json_too_large')
    try:
        with path.open('rb') as stream:
            raw = stream.read(limit + 1)
    except OSError:
        raise ValueError('archive_read_failed') from None
    _al_nolinks(path, 'file')
    _al_need(len(raw) <= limit and stamp == _al_stamp(path), 'file_changed')
    return raw, _al_hashlib.sha256(raw).hexdigest()

def _al_checked_json(path, expected=''):
    raw, digest = _al_raw(path)
    if expected:
        _al_need(digest == _al_sha(expected), 'sha_mismatch')
    return _al_parse(raw), digest

def _al_relative(value):
    _al_need(isinstance(value, str) and value and '\\' not in value, 'invalid_relative_path')
    parts = value.split('/')
    _al_need(not value.startswith('/') and all(p not in ('', '.', '..') for p in parts), 'path_traversal')
    _al_need(not _al_re.match(r'^[A-Za-z]:', value), 'absolute_manifest_path')
    return value

def _al_file_digest(path):
    path = _al_nolinks(path, 'file'); before = _al_stamp(path)
    h = _al_hashlib.sha256()
    try:
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                _al_check()
                h.update(block)
    except OSError:
        raise ValueError('archive_read_failed') from None
    _al_nolinks(path, 'file')
    _al_need(before == _al_stamp(path), 'file_changed')
    return h.hexdigest()

def _al_manifest(path, expected, required):
    path = _al_nolinks(path, 'file'); stamp = _al_stamp(path)
    _al_need(stamp[2] <= 512 * 1024 * 1024, 'manifest_too_large')
    key = (str(path), stamp, expected, tuple(sorted(required)))
    if key in _AL_MANIFEST_CACHE:
        return _AL_MANIFEST_CACHE[key]
    h = _al_hashlib.sha256(); seen = set(); selected = {}; identity = []; root_row = None
    try:
        with path.open('rb') as stream:
            while True:
                line = stream.readline(65537)
                if not line: break
                _al_need(len(line) <= 65536 and line.endswith(b'\n'), 'manifest_line')
                h.update(line); row = _al_parse(line); rel = row.get('path')
                if rel == '.':
                    _al_need(row.get('kind') == 'dir', 'manifest_root')
                    root_row = row
                else:
                    _al_relative(rel)
                _al_need(rel not in seen and len(seen) < 1000000, 'manifest_duplicate_or_limit')
                seen.add(rel); kind = row.get('kind')
                if len(seen) % 256 == 0: _al_check()
                _al_need(kind in ('file', 'dir'), 'manifest_special_file')
                if kind == 'file':
                    _al_need(row.get('nlink') == 1, 'manifest_hardlink')
                    _al_sha(row.get('sha256'))
                    if rel in required or rel.rsplit('/', 1)[-1] in ('contract.json', 'contract.public.json', 'job.json'):
                        selected[rel] = row['sha256']
                    if rel in ('contract.json', 'contract.public.json', 'job.json'):
                        identity.append(rel)
        _al_nolinks(path, 'file')
        _al_need(h.hexdigest() == _al_sha(expected) and stamp == _al_stamp(path), 'manifest_sha_mismatch')
        _al_need('.' in seen and all(p in selected for p in required), 'manifest_required_missing')
        _al_need(identity, 'identity_contract_missing')
    except OSError:
        raise ValueError('archive_manifest_unavailable') from None
    if len(_AL_MANIFEST_CACHE) >= 16:
        _AL_MANIFEST_CACHE.clear()
    _AL_MANIFEST_CACHE[key] = (selected, root_row)
    return selected, root_row

def archive_location(root, expected_archive_sha=''):
    """Resolve only a verified archive; never read the old provenance root."""
    _al_check()
    physical = _al_nolinks(_al_absolute(root), 'dir')
    if expected_archive_sha:
        _al_sha(expected_archive_sha)
    looks_archived = any(p.name == 'archive_001' or p.name.startswith('.archive_001.') for p in [physical, *physical.parents])
    if not looks_archived:
        _al_need(not expected_archive_sha, 'pin_requires_archive')
        return dict(physical_root=str(physical), provenance_root=str(physical), archive_sha256='', read_only=False)
    _al_need(physical.name == 'payload' and physical.parent.name == 'archive_001', 'payload_root_required')
    _al_need(len(physical.parents) >= 6 and physical.parents[4].name == 'projects', 'layout')
    archive, base, archive_root = physical.parent, physical.parents[1], physical.parents[5]
    final, final_sha = _al_checked_json(archive / 'archive_verified.json', expected_archive_sha)
    _al_need(final.get('passed') is True and final.get('source_retained') is True and final.get('paths_switched') is False, 'not_verified')
    _al_need(final.get('destination') == str(archive) and final.get('target_uuid') == _AL_UUID, 'destination_binding')
    _al_sha(final.get('worker_sha256'))
    source = str(_al_absolute(final.get('source')))
    _al_need(source != str(physical) and not _al_Path(source).is_relative_to(archive_root), 'source_binding')
    transaction = final.get('transaction_id')
    _al_need(isinstance(transaction, str) and _al_re.fullmatch('[A-Za-z0-9_-]{1,100}', transaction), 'transaction_id')
    proof, unused = _al_checked_json(archive / 'verification_proof.json', _al_sha(final.get('proof_sha256')))
    for field in ('source', 'destination', 'transaction_id', 'manifest_sha256', 'config_sha256', 'worker_sha256', 'target_uuid'):
        _al_need(proof.get(field) == final.get(field), 'proof_binding')
    _al_need(proof.get('payload_verified') is True and proof.get('archive_published') is False and proof.get('passed') is False, 'proof_stage')
    config_path = archive_root / '.tools' / transaction / 'config.public.json'
    config, unused = _al_checked_json(config_path, _al_sha(final.get('config_sha256')))
    _al_need(config.get('schema') == 'kyno.copy_only.archive.v1', 'config_schema')
    _al_need(config.get('archive_root') == str(archive_root) and config.get('transaction_id') == transaction and config.get('expected_uuid') == _AL_UUID, 'config_binding')
    tasks = config.get('tasks'); _al_need(isinstance(tasks, list) and len(tasks) <= 10000, 'config_tasks')
    matches = [t for t in tasks if isinstance(t, dict) and (t.get('source') == source or t.get('destination') == str(base))]
    _al_need(len(matches) == 1, 'config_task_not_unique')
    task = matches[0]
    _al_need(task.get('source') == source and task.get('destination') == str(base), 'config_task_binding')
    _al_need(task.get('project') == physical.parents[3].name and str(task.get('year')) == physical.parents[2].name and task.get('task_id') == base.name, 'config_layout_binding')
    terminal_rel = _al_relative(task.get('terminal_rel'))
    required = {terminal_rel}
    if task.get('completed_rel'):
        required.add(_al_relative(task['completed_rel']))
    selected, root_row = _al_manifest(archive / 'manifest.jsonl', _al_sha(final.get('manifest_sha256')), required)
    _al_need(root_row.get('device') == task.get('source_device') and isinstance(task.get('source_device'), int)
             and root_row.get('inode') == task.get('source_inode') and isinstance(task.get('source_inode'), int), 'source_manifest_identity')
    for rel, expected in selected.items():
        _al_check()
        _al_need(_al_file_digest(physical / rel) == expected, 'identity_or_receipt_changed')
    _al_need(selected[terminal_rel] == _al_sha(task.get('terminal_sha256')), 'terminal_manifest_binding')
    terminal, unused = _al_checked_json(physical / terminal_rel, task['terminal_sha256'])
    exitcode = terminal.get('worker_exit_code', terminal.get('exit_code', terminal.get('worker_exit')))
    _al_need((terminal.get('passed') is True or terminal.get('status') == 'completed') and exitcode == 0, 'terminal_not_successful')
    if task.get('completed_rel'):
        rel = task['completed_rel']; expected = _al_sha(task.get('completed_sha256'))
        _al_need(selected[rel] == expected, 'completed_manifest_binding')
        completed, unused = _al_checked_json(physical / rel, expected)
        _al_need(completed.get('passed') is True, 'completed_not_passed')
        if terminal.get('completed_sha256'):
            _al_need(terminal['completed_sha256'] == expected, 'terminal_completed_binding')
        if completed.get('finished_sha256'):
            _al_need(completed['finished_sha256'] == task['terminal_sha256'], 'completed_terminal_binding')
    return dict(physical_root=str(physical), provenance_root=source, archive_sha256=final_sha, read_only=True)

import math
from collections.abc import Mapping

SEED_STATISTIC_METRICS = (
    'iptm', 'ptm', 'ranking_score', 'confidence_score', 'complex_plddt',
    'mean_plddt', 'mean_plddt_atom', 'plddt', 'plddt_mean', 'plddt_mean_percent',
    'complex_iplddt', 'complex_pde', 'complex_ipde', 'protein_iptm', 'ligand_iptm',
)
SEED_STATISTIC_SCOPE = ('engine', 'task_id', 'batch_id', 'reference_id',
                        'scientific_parameters_sha256')
SEED_QUANTILE_METHOD = 'linear_interpolation_p_times_n_minus_one'

def _seed_valid_score(value):
    if type(value) not in (int, float):
        return None
    try:
        value = float(value)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None

def _seed_index(value):
    return value if type(value) is int and value >= 0 else None

def _seed_quantile(ordered, probability):
    position = probability * (len(ordered) - 1)
    lower = math.floor(position)
    fraction = position - lower
    if fraction == 0:
        return ordered[lower]
    return math.fsum(((1 - fraction) * ordered[lower], fraction * ordered[lower + 1]))

def _seed_mean(values):
    if all(value == values[0] for value in values):
        return values[0]
    try:
        return math.fsum(values) / len(values)
    except OverflowError:
        return math.fsum(value / len(values) for value in values)

def _seed_summary(values, total):
    count = len(values)
    result = dict(n=count, missing=total - count)
    if not count:
        result.update(dict.fromkeys(('mean', 'median', 'std', 'min', 'max', 'q1', 'q3', 'iqr')))
        return result
    ordered = sorted(values)
    mean = _seed_mean(values)
    scale = max(abs(value) for value in values)
    deviation = (scale * math.sqrt(math.fsum(
        (value / scale - mean / scale) ** 2 for value in values
    ) / count)) if scale and count > 1 else 0.0
    first, third = _seed_quantile(ordered, 0.25), _seed_quantile(ordered, 0.75)
    result.update(mean=mean, median=_seed_quantile(ordered, 0.5), std=deviation,
                  min=ordered[0], max=ordered[-1], q1=first, q3=third, iqr=third - first)
    if any(not math.isfinite(value) for key, value in result.items()
           if key not in ('n', 'missing')):
        raise ValueError('指标超出可计算范围')
    return result

def _seed_scope(row):
    values = []
    for field in SEED_STATISTIC_SCOPE:
        value = row.get(field)
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError('候选来源标识无效')
        values.append(value)
    return tuple(values)

def _seed_best_key(row):
    seed, sample = _seed_index(row.get('seed')), _seed_index(row.get('sample'))
    score = _seed_valid_score(row.get('iptm'))
    return (-score, seed is None, seed or 0, sample is None, sample or 0,
            str(row.get('model_id', '')))

def _seed_aggregate_candidate(candidate, rows, scope, metric_names=SEED_STATISTIC_METRICS):
    pairs, model_ids = set(), set()
    seed_rows, observed_seed_rows = {}, {}
    unknown, unknown_sample, unidentified = 0, 0, 0
    for row in rows:
        seed, sample = _seed_index(row.get('seed')), _seed_index(row.get('sample'))
        if seed is not None and sample is not None:
            pair = (seed, sample)
            if pair in pairs:
                raise ValueError('候选包含重复 Seed/Sample')
            pairs.add(pair)
        model_id = row.get('model_id')
        if model_id is not None:
            if not isinstance(model_id, str) or not model_id:
                raise ValueError('模型标识无效')
            if model_id in model_ids:
                raise ValueError('候选包含重复模型')
            model_ids.add(model_id)
        if seed is None:
            unknown += 1
        else:
            observed_seed_rows.setdefault(seed, []).append(row)
        if sample is None:
            unknown_sample += 1
        if seed is None or sample is None:
            unidentified += 1
        else:
            seed_rows.setdefault(seed, []).append(row)
    metrics = {}
    for name in metric_names:
        if not any(name in row for row in rows):
            continue
        values = [_seed_valid_score(row.get(name)) for row in rows]
        valid = [value for value in values if value is not None]
        seed_values, means = [], []
        for seed in sorted(seed_rows):
            members = seed_rows[seed]
            scores = [_seed_valid_score(row.get(name)) for row in members]
            scores = [value for value in scores if value is not None]
            mean = _seed_mean(scores) if scores else None
            unidentified_models = len(observed_seed_rows[seed]) - len(members)
            seed_values.append(dict(seed=seed, n=len(scores), mean=mean,
                                    missing=len(members) - len(scores),
                                    unidentified_models=unidentified_models))
            if mean is not None:
                means.append(mean)
        metrics[name] = dict(models=_seed_summary(valid, len(rows)),
                             seeds=_seed_summary(means, len(seed_rows)),
                             seed_values=seed_values)
    scored = [row for row in rows if _seed_valid_score(row.get('iptm')) is not None]
    best = min(scored, key=_seed_best_key) if scored else None
    result = dict(candidate_id=candidate, model_count=len(rows), seed_count=len(seed_rows),
                  observed_seed_count=len(observed_seed_rows),
                  samples_per_seed={str(seed): len(seed_rows[seed]) for seed in sorted(seed_rows)},
                  model_counts_per_seed={str(seed): len(observed_seed_rows[seed])
                                         for seed in sorted(observed_seed_rows)},
                  unknown_seed_models=unknown, unknown_sample_models=unknown_sample,
                  unidentified_sampling_models=unidentified, metrics=metrics,
                  quantile_method=SEED_QUANTILE_METHOD, std_definition='population_ddof0',
                  aggregation_scope='observed_task_ensemble_only',
                  missing_definition='observed_models_or_identified_seeds_without_valid_metric',
                  seed_weighting='equal_weight_of_per_seed_sample_means',
                  best_model=(dict(model_id=best.get('model_id'),
                                   seed=_seed_index(best.get('seed')),
                                   sample=_seed_index(best.get('sample')),
                                   iptm=_seed_valid_score(best.get('iptm'))) if best else None))
    for field, value in zip(SEED_STATISTIC_SCOPE, scope):
        if value is not None:
            result[field] = value
    return result

def aggregate_seed_statistics(rows):
    grouped, scopes = {}, {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError('模型评分记录格式无效')
        candidate = row.get('candidate_id')
        if not isinstance(candidate, str) or not candidate:
            raise ValueError('缺少原候选 ID')
        scope = _seed_scope(row)
        if candidate in scopes and scopes[candidate] != scope:
            raise ValueError('同候选包含不同引擎、批次或参数版本，不能合并统计')
        scopes[candidate] = scope
        grouped.setdefault(candidate, []).append(dict(row))
    return tuple(_seed_aggregate_candidate(candidate, records, scopes[candidate])
                 for candidate, records in grouped.items())
import datetime as _phase_datetime

def phase_need(value, code):
    if not value:
        raise ValueError(code)

def phase_time(claim):
    value = claim.get('utc') if isinstance(claim, dict) else None
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        value = _phase_datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
        return value.astimezone(_phase_datetime.timezone.utc).timestamp() if value.tzinfo else None
    except (ValueError, OverflowError):
        return None

def campaign_phases(identity_sha, runtime_sha, task_root,
                    phase_read, phase_resume_roots, phase_file_sha):
    roots = ['audit', 'audit/campaign', 'audit/campaign_continuation_v1']
    roots.extend(phase_resume_roots())
    phases = []
    resume_times = set()
    for rank, phase_root in enumerate(roots):
        claim_read = phase_read(phase_root + '/launch_claim.public.json')
        claim = claim_read[0] if claim_read else None
        is_resume = phase_root.startswith('resume/')
        contract_sha = runtime_sha if is_resume else identity_sha
        if phase_root != 'audit' and not isinstance(claim, dict):
            phase_need(claim_read is None and not any(phase_read(phase_root + '/' + name)
                for name in ('finished.public.json', 'failed.public.json',
                             'worker_started.public.json', 'started.public.json',
                             'execution_once.public.json', 'launched.public.json',
                             'completed.public.json')), 'phase_binding_changed')
            continue
        if phase_root != 'audit' and not is_resume and (
            not isinstance(claim, dict) or contract_sha not in (
            claim.get('contract_sha256'), claim.get('campaign_contract_sha256'))):
            continue
        if phase_root == 'audit' and claim is None and not any(phase_read(phase_root + '/' + name)
                for name in ('finished.public.json', 'failed.public.json', 'started.public.json')):
            continue
        phase_sha = None
        if is_resume:
            base = phase_root.rsplit('/', 1)[0]
            phase_reading = phase_read(base + '/contract.public.json')
            phase_need(phase_reading is not None, 'phase_binding_changed')
            phase, phase_sha = phase_reading
            if (isinstance(phase, dict) and phase.get('main_contract_sha256') is not None and
                    phase.get('main_contract_sha256') != identity_sha and
                    claim.get('contract_sha256') != runtime_sha):
                continue
            phase_need(isinstance(phase, dict) and
                 phase.get('main_contract_sha256') == identity_sha and
                 phase.get('gpu_contract_sha256') == runtime_sha and
                 claim.get('contract_sha256') == runtime_sha and
                 phase.get('root') == task_root and phase.get('phase') == base and
                 claim.get('phase_contract_sha256') == phase_sha and
                 claim.get('worker_sha256') == phase.get('worker_sha256') and
                 phase_file_sha(base + '/worker.py') == phase.get('worker_sha256'),
                 'phase_binding_changed')
        timestamp = phase_time(claim)
        if is_resume:
            phase_need(timestamp is not None, 'phase_order_ambiguous')
            phase_need(timestamp not in resume_times, 'phase_order_ambiguous')
            resume_times.add(timestamp)
        phases.append((timestamp if timestamp is not None else float('-inf'), rank,
                       phase_root, claim, contract_sha, phase_sha))
    return sorted(phases, key=lambda item: item[:2])

def campaign_terminal(claim, contract_sha, phase_sha, completed_read, finished_read, failed_read):
    completed = completed_read[0] if completed_read else None
    finished = finished_read[0] if finished_read else None
    failed = failed_read[0] if failed_read else None
    if phase_sha is not None:
        if isinstance(completed, dict):
            phase_need(completed.get('phase_contract_sha256') == phase_sha,
                       'phase_binding_changed')
        for receipt in (completed, finished, failed):
            if isinstance(receipt, dict):
                phase_need(receipt.get('contract_sha256') == contract_sha and
                     receipt.get('phase_contract_sha256', phase_sha) == phase_sha and
                     receipt.get('worker_sha256', claim.get('worker_sha256')) ==
                     claim.get('worker_sha256'), 'phase_binding_changed')
    terminal_bound = isinstance(finished, dict) and finished.get('contract_sha256') == contract_sha
    exit_code = finished.get('worker_exit_code', finished.get('exit_code')) if (
        terminal_bound) else None
    terminal_failed = terminal_bound and (finished.get('passed') is False or
        type(exit_code) is int and exit_code != 0)
    failure_bound = isinstance(failed, dict) and (failed.get('contract_sha256') == contract_sha or
        'contract_sha256' not in failed and isinstance(claim, dict))
    bound = isinstance(completed, dict) and contract_sha in (
        completed.get('contract_sha256'), completed.get('campaign_contract_sha256'))
    if terminal_failed or failure_bound:
        return 'failed'
    if bound and terminal_bound and finished.get('passed') is True and (
            type(exit_code) is int and exit_code == 0):
        phase_need(completed.get('passed', True) is True and
                   finished.get('completed_sha256') == completed_read[1],
                   'terminal_binding_changed')
        return 'completed'
    return 'unknown'

def campaign_started_bound(started, claim, contract_sha, phase_sha):
    return isinstance(started, dict) and started.get('contract_sha256') == contract_sha and (
        phase_sha is None or started.get('phase_contract_sha256', phase_sha) == phase_sha and
        started.get('worker_sha256') == claim.get('worker_sha256'))
def revised_sampling_plan(phases, source, record_mapping, original_models, task_inputs):
    if not phases or not phases[-1][2].startswith('resume/'):
        return None
    _, _, phase_root, claim, runtime_sha, phase_sha = phases[-1]
    base = phase_root.rsplit('/', 1)[0]
    phase, digest = read(base + '/contract.public.json')
    need(digest == phase_sha, 'phase_binding_changed')
    if phase.get('schema') != 'kyno.st2.reduce_seed9.phase.v1':
        need(not any(key in phase for key in (
                 'future_seeds', 'skipped_group_keys', 'retained_seed9_models')) and
             phase.get('expected_models', len(original_models or ())) ==
             len(original_models or ()), 'unsupported_sampling_revision')
        return None
    need(original_models is not None and task_inputs is not None,
         'phase_sampling_plan_changed')
    seeds = phase.get('future_seeds')
    original_seeds = source.get('seeds')
    need(isinstance(seeds, list) and seeds and
         all(type(s) is int and s >= 0 for s in seeds) and
         len(seeds) == len(set(seeds)) and set(seeds) < set(original_seeds) and
         type(phase.get('sample')) is int and phase['sample'] == 0 and
         source.get('samples_per_seed') == 1 and
         phase.get('preserve_existing_models') is True and
         phase.get('parameters') == source.get('parameters') and
         type(phase.get('candidate_count')) is int and
         phase['candidate_count'] == len(record_mapping), 'phase_sampling_plan_changed')
    adoption_path = base + '/adoption.public.json'
    adoption, adoption_sha = read(adoption_path)
    need(adoption_sha == phase.get('adoption_sha256') and
         adoption.get('schema') == 'kyno.st2.reduce_seed9.adoption.v1' and
         adoption.get('passed') is True and
         adoption.get('root') == (globals().get('provenance_root') or sys.argv[1]) and
         adoption.get('phase') == base and isinstance(adoption.get('groups'), list) and
         len(adoption['groups']) <= MAX_FILES,
         'phase_adoption_changed')
    adopted, adopted_groups = set(), {}
    for group in adoption['groups']:
        need(isinstance(group, dict), 'phase_adoption_changed')
        path = relative(group.get('path'))
        need(path.endswith('/whole_chunk_seed_verified.json') and path not in adopted_groups,
             'phase_adoption_changed')
        seal, seal_sha = read(path, MAX_SCORE)
        need(seal_sha == group.get('sha256') and seal.get('status') == 'verified' and
             isinstance(seal.get('native_models'), list), 'phase_adoption_changed')
        adopted_groups[path] = seal_sha
        count = 0
        for item in seal['native_models']:
            need(isinstance(item, dict), 'phase_adoption_changed')
            key = model_key(item.get('candidate_id'), item.get('seed'), item.get('sample'))
            need(key in original_models and key not in adopted, 'phase_adoption_changed')
            adopted.add(key)
            count += 1
        need(type(group.get('models')) is int and group['models'] == count,
             'phase_adoption_changed')
    uniform = {model_key(cid, seed, 0) for cid in record_mapping for seed in seeds}
    allowed = uniform | adopted
    checks = ((adoption, 'groups_count', len(adopted_groups)),
              (adoption, 'models', len(adopted)),
              (phase, 'adopted_groups', len(adopted_groups)),
              (phase, 'adopted_models', len(adopted)),
              (phase, 'uniform_9_seed_models', len(uniform)),
              (phase, 'retained_seed9_models', len(adopted - uniform)),
              (phase, 'new_models', len(allowed - adopted)),
              (phase, 'skipped_models', len(original_models - allowed)),
              (phase, 'expected_models', len(allowed)))
    for document, key, expected in checks:
        need(type(document.get(key)) is int and document[key] == expected,
             'phase_sampling_plan_changed')
    need(type(phase.get('new_groups')) is int and phase['new_groups'] >= 0 and
         type(phase.get('expected_groups')) is int and
         phase['expected_groups'] == len(adopted_groups) + phase['new_groups'],
         'phase_sampling_plan_changed')
    per_candidate = {cid: set(seeds) for cid in record_mapping}
    for key in adopted:
        cid, seed, sample = json.loads(key)
        per_candidate[cid].add(seed)
    task_inputs['sampling_plan'] = dict(seeds=seeds, samples=[0])
    for candidate in task_inputs['candidates']:
        candidate['sampling_plan'] = dict(
            seeds=sorted(per_candidate[candidate['record_id']]), samples=[0])
    input_binding.update(phase_sha256=phase_sha, adoption_sha256=adoption_sha)
    sampling_controls.update({base + '/contract.public.json': phase_sha,
                              adoption_path: adoption_sha})
    task_inputs['source_paths'].update(phase_sha256=base + '/contract.public.json',
                                       adoption_sha256=adoption_path)
    return dict(allowed=allowed, expected=len(allowed), adopted_groups=adopted_groups,
                phase=phase, phase_root=phase_root)
import hashlib as _plan_hashlib, json as _plan_json, re as _plan_re

PLAN_SCHEMA = 'kyno.task_plan_revision.v1'
PLAN_INDEX_SCHEMA = 'kyno.task_plan_index.v1'
PLAN_GROUP_SCHEMA = 'kyno.task_model_group.v1'
PLAN_PROGRESS_SCHEMA = 'kyno.task_plan_progress.v1'
PLAN_MAX_MODELS = 100000
PLAN_MAX_REVISIONS = 64
_PLAN_HASH = _plan_re.compile('[0-9a-f]{64}')
_PLAN_ID = _plan_re.compile('[A-Za-z0-9][A-Za-z0-9_-]{0,63}')

def plan_need(ok, code='invalid_plan_revision'):
    if not ok:
        raise ValueError(code)

def canonical_plan_bytes(value):
    return _plan_json.dumps(value, sort_keys=True, ensure_ascii=False,
                            allow_nan=False, separators=(',', ':')).encode('utf-8')

def plan_digest(value):
    return _plan_hashlib.sha256(canonical_plan_bytes(value)).hexdigest()

def plan_text(value, maximum=256):
    return (isinstance(value, str) and 0 < len(value) <= maximum and
            not any(ord(char) < 32 for char in value))

def plan_hash(value):
    return isinstance(value, str) and bool(_PLAN_HASH.fullmatch(value))

def plan_id(value):
    return isinstance(value, str) and bool(_PLAN_ID.fullmatch(value))

def plan_fact(value):
    plan_need(isinstance(value, dict) and set(value) == {'path','sha256','bytes'})
    path = value['path']
    plan_need(plan_text(path, 4096) and not path.startswith('/') and
              not any(c in path for c in ('\\', ':')) and
              all(p not in ('', '.', '..') for p in path.split('/')) and
              plan_hash(value['sha256']) and type(value['bytes']) is int and
              0 <= value['bytes'] <= 32 * 1024 * 1024)
    return dict(value)

def plan_model_key(revision_id, candidate_id, seed, sample):
    plan_need(plan_id(revision_id) and plan_text(candidate_id) and
              type(seed) is int and 0 <= seed <= 10**12 and
              type(sample) is int and 0 <= sample <= 10**12)
    return _plan_json.dumps([revision_id, candidate_id, seed, sample], separators=(',', ':'))

def scientific_group_sha(engine, input_sha, parameters):
    plan_need(engine in ('af3','boltz2','esmfold2','openfold3') and plan_hash(input_sha) and
              isinstance(parameters, dict) and set(parameters) == {
                  'engine_version','model_version','parameters'} and
              plan_text(parameters['engine_version']) and plan_text(parameters['model_version'])
              and isinstance(parameters['parameters'], dict))
    raw = canonical_plan_bytes(parameters)
    plan_need(len(raw) <= 65536)
    return plan_digest(dict(engine=engine, input_identity_sha256=input_sha,
                            scientific_parameters=parameters))

def validate_plan_revision(value):
    plan_need(isinstance(value, dict) and value.get('schema') == PLAN_SCHEMA,
              'unsupported_sampling_revision')
    fields = {'schema','revision_id','label','engine','task_identity_sha256','input',
              'scientific_parameters','scientific_parameters_sha256','parent',
              'candidates','inherited_groups','expected_models'}
    plan_need(isinstance(value, dict) and set(value) == fields and
              value['schema'] == PLAN_SCHEMA and plan_id(value['revision_id']) and
              plan_text(value['label'], 128) and plan_hash(value['task_identity_sha256']))
    input_file = plan_fact(value['input'])
    plan_need(value['scientific_parameters_sha256'] == scientific_group_sha(
        value['engine'], input_file['sha256'], value['scientific_parameters']))
    parent = value['parent']
    if parent is not None:
        plan_fact(parent)
    candidates = value['candidates']
    plan_need(isinstance(candidates, list) and 0 < len(candidates) <= PLAN_MAX_MODELS)
    seen, total, inherited = set(), 0, False
    for candidate in candidates:
        plan_need(isinstance(candidate, dict) and set(candidate) == {'candidate_id','models'} and
                  plan_text(candidate['candidate_id']) and candidate['candidate_id'] not in seen)
        seen.add(candidate['candidate_id'])
        models = candidate['models']
        plan_need(isinstance(models, list) and 0 < len(models) <= PLAN_MAX_MODELS)
        pairs = set()
        for model in models:
            plan_need(isinstance(model, dict) and set(model) == {'revision_id','seed','sample'})
            plan_model_key(model['revision_id'], candidate['candidate_id'],
                           model['seed'], model['sample'])
            pair = (model['seed'], model['sample'])
            plan_need(pair not in pairs, 'duplicate_plan_model')
            pairs.add(pair)
            inherited = inherited or model['revision_id'] != value['revision_id']
        total += len(models)
        plan_need(total <= PLAN_MAX_MODELS)
    plan_need(type(value['expected_models']) is int and value['expected_models'] == total)
    groups = value['inherited_groups']
    plan_need(isinstance(groups, list) and len(groups) <= PLAN_MAX_MODELS)
    paths = [plan_fact(group)['path'] for group in groups]
    plan_need(len(paths) == len(set(paths)) and (not inherited or parent is not None and groups))
    plan_need(parent is not None or not groups)
    return _plan_json.loads(canonical_plan_bytes(value))

def revision_models(plan):
    return {plan_model_key(model['revision_id'], candidate['candidate_id'],
                            model['seed'], model['sample']): model
            for candidate in plan['candidates'] for model in candidate['models']}

def plan_input_candidates(payload):
    records = payload
    if isinstance(payload, dict):
        records = payload.get('records')
        if records is None and isinstance(payload.get('input'), dict):
            records = payload['input'].get('records')
        if records is None and isinstance(payload.get('name'), str):
            records = [payload]
    plan_need(isinstance(records, list) and 0 < len(records) <= PLAN_MAX_MODELS,
              'invalid_plan_input')
    names = set()
    for item in records:
        plan_need(isinstance(item, dict), 'invalid_plan_input')
        cid = item.get('original_candidate_id', item.get('candidate_id',
            item.get('id', item.get('name'))))
        plan_need(plan_text(cid) and cid not in names, 'invalid_plan_input')
        names.add(cid)
    return names

def load_plan_revisions(index, read_fact, task_sha, engine, selected=None):
    plan_need(isinstance(index, dict) and index.get('schema') == PLAN_INDEX_SCHEMA,
              'unsupported_sampling_revision')
    plan_need(isinstance(index, dict) and set(index) == {
        'schema','task_identity_sha256','current_revision','revisions'} and
        index['schema'] == PLAN_INDEX_SCHEMA and index['task_identity_sha256'] == task_sha and
        plan_id(index['current_revision']) and isinstance(index['revisions'], list) and
        0 < len(index['revisions']) <= PLAN_MAX_REVISIONS)
    plans, hashes, facts, paths = {}, {}, {}, set()
    for entry in index['revisions']:
        fact = plan_fact(entry)
        plan_need(fact['path'] not in paths, 'duplicate_plan_revision')
        paths.add(fact['path'])
        plan = validate_plan_revision(read_fact(fact))
        rid = plan['revision_id']
        plan_need(rid not in plans and plan['task_identity_sha256'] == task_sha and
                  plan['engine'] == engine, 'plan_identity_changed')
        plan_need(fact['path'] == 'task-plan/revisions/' + rid + '/plan.public.json')
        plans[rid], hashes[rid], facts[rid] = plan, fact['sha256'], fact
    plan_need(index['current_revision'] in plans)
    selected = index['current_revision'] if selected is None else selected
    plan_need(selected in plans, 'plan_revision_missing')
    plan_need(sum(plan['expected_models'] for plan in plans.values()) <= 1000000,
              'plan_read_limit')
    model_sets = {rid: revision_models(plan) for rid, plan in plans.items()}
    ancestors = {}
    for rid, plan in plans.items():
        chain, current = [], rid
        while current is not None:
            plan_need(current not in chain and len(chain) < PLAN_MAX_REVISIONS,
                      'plan_revision_cycle')
            chain.append(current)
            parent = plans[current]['parent']
            if parent is None:
                break
            matches = [key for key, fact in facts.items() if fact == parent]
            plan_need(len(matches) == 1, 'plan_parent_changed')
            current = matches[0]
        ancestors[rid] = chain[1:]
        parent = plans[chain[1]] if len(chain) > 1 else None
        if parent is not None:
            plan_need(plan['input'] == parent['input'] and
                      {c['candidate_id'] for c in plan['candidates']} ==
                      {c['candidate_id'] for c in parent['candidates']}, 'plan_input_changed')
        for key, model in model_sets[rid].items():
            if model['revision_id'] == rid:
                continue
            origin = model['revision_id']
            plan_need(origin in ancestors[rid] and key in model_sets[origin] and
                      plan['scientific_parameters_sha256'] ==
                      plans[origin]['scientific_parameters_sha256'],
                      'incompatible_inherited_model')
    plan_need(set(ancestors[index['current_revision']]) | {index['current_revision']} == set(plans),
              'plan_revision_branch')
    return dict(plan=plans[selected], plan_sha256=hashes[selected], plans=plans,
                hashes=hashes, facts=facts, ancestors=ancestors[selected], model_sets=model_sets)
def inspect_versioned_plan(identity_sha, engine):
    global task_inputs
    budget = [0]

    def read_fact(fact):
        fact = plan_fact(fact)
        budget[0] += fact['bytes']
        need(budget[0] <= 128 * 1024**2, 'plan_read_limit')
        payload, digest = read(fact['path'], MAX_CONTRACT)
        need(digest == fact['sha256'] and safe(fact['path']).stat().st_size == fact['bytes'],
             'plan_sealed_source_changed')
        sampling_controls[fact['path']] = digest
        return payload

    index_path = 'task-plan/index.public.json'
    index, index_sha = read(index_path, MAX_CONTRACT)
    sampling_controls[index_path] = index_sha
    resolved = load_plan_revisions(index, read_fact, identity_sha, engine, SELECTED_REVISION)
    plan, plan_sha = resolved['plan'], resolved['plan_sha256']
    rid, allowed = plan['revision_id'], revision_models(plan)
    parameters_sha = plan['scientific_parameters_sha256']
    source = plan['input']
    need(plan_input_candidates(read_fact(source)) ==
         {item['candidate_id'] for item in plan['candidates']}, 'plan_input_changed')
    phase_binding = dict(records_sha256=source['sha256'], plan_sha256=plan_sha)
    input_binding.update(phase_binding)
    base = 'task-plan/revisions/' + rid
    progress_path = base + '/progress.public.json'
    state = optional(progress_path, MAX_CONTRACT)
    current_groups = []
    status = 'pending'
    if state is not None:
        state, state_sha = read(progress_path, MAX_CONTRACT)
        sampling_controls[progress_path] = state_sha
        need(isinstance(state, dict) and set(state) == {
            'schema','revision_id','plan_sha256','status','groups','actual_models',
            'expected_models','passed'} and state['schema'] == PLAN_PROGRESS_SCHEMA and
            state['revision_id'] == rid and state['plan_sha256'] == plan_sha and
            state['status'] in ('pending','running','paused','failed','completed') and
            type(state['actual_models']) is int and
            0 <= state['actual_models'] <= plan['expected_models'] and
            state['expected_models'] == plan['expected_models'] and
            type(state['passed']) is bool and isinstance(state['groups'], list),
            'invalid_plan_progress')
        current_groups, status = state['groups'], state['status']
        need((state['passed'] is True) == (status == 'completed'), 'invalid_plan_progress')
    all_groups, inherited_paths = {}, set()
    for fact in plan['inherited_groups']:
        fact = plan_fact(fact)
        all_groups[fact['path']] = fact
        inherited_paths.add(fact['path'])
    for fact in current_groups:
        fact = plan_fact(fact)
        need(fact['path'] not in all_groups, 'duplicate_plan_group')
        all_groups[fact['path']] = fact
    need(len(all_groups) <= MAX_FILES and (MODE != 'page' or set(SELECTED) <= set(all_groups)),
         'invalid_plan_progress')
    observed, inherited, seal_hashes = set(), set(), {}
    for path, fact in all_groups.items():
        seal = read_fact(fact)
        need(isinstance(seal, dict) and set(seal) == {
            'schema','revision_id','plan_sha256','scientific_parameters_sha256','models'} and
            seal['schema'] == PLAN_GROUP_SCHEMA and seal['revision_id'] in resolved['plans'] and
            seal['plan_sha256'] == resolved['hashes'][seal['revision_id']] and
            seal['scientific_parameters_sha256'] == parameters_sha and
            isinstance(seal['models'], list) and 0 < len(seal['models']) <= MAX_FILES,
            'invalid_plan_model_group')
        origin = seal['revision_id']
        need(origin == rid if path not in inherited_paths else origin in resolved['ancestors'],
             'invalid_plan_model_group')
        origin_models = resolved['model_sets'][origin]
        count, seen = 0, set()
        selected = MODE == 'snapshot' or MODE == 'page' and path in SELECTED
        if MODE == 'page' and selected:
            need(SELECTED[path] == fact['sha256'], 'sealed_group_changed')
        for item in seal['models']:
            need(isinstance(item, dict) and set(item) == {
                'candidate_id','seed','sample','structure','score','files'},
                'invalid_plan_model_group')
            key = plan_model_key(origin, item['candidate_id'], item['seed'], item['sample'])
            need(key not in seen and key in origin_models, 'unexpected_model_identity')
            seen.add(key)
            need(key in allowed or path in inherited_paths, 'unexpected_model_identity')
            if key not in allowed:
                continue
            need(key not in observed, 'duplicate_model_identity')
            observed.add(key)
            if origin != rid:
                inherited.add(key)
            count += 1
            if not selected:
                continue
            model(key)
            structure, score = plan_fact(item['structure']), plan_fact(item['score'])
            need(structure['path'].lower().endswith(('.cif','.pdb','.mmcif')) and
                 score['path'].endswith('.json'), 'invalid_plan_model_group')
            add_file(structure['path'], 'structure', key, structure['sha256'])
            need(files[structure['path']]['size_bytes'] == structure['bytes'], 'file_changed')
            values = read_fact(score)
            add_file(score['path'], 'score', key, score['sha256'])
            score_row(key, item['candidate_id'], values, item['seed'], item['sample'])
            for row in (full_rows[-1:], rows[-1:]):
                if row and row[0]['model_id'] == key:
                    row[0].update(revision_id=origin, scientific_parameters_sha256=parameters_sha)
            need(isinstance(item['files'], list) and len(item['files']) <= 20,
                 'invalid_plan_model_group')
            for extra in item['files']:
                extra = plan_fact(extra)
                add_file(extra['path'], 'score', key, extra['sha256'])
                need(files[extra['path']]['size_bytes'] == extra['bytes'], 'file_changed')
        need(count > 0, 'unused_plan_group')
        if MODE != 'page' or selected:
            seal_hashes[path] = fact['sha256']
            groups.append(dict(path=path, sha256=fact['sha256'], model_count=count))
            if selected:
                add_file(path, 'report', expected=fact['sha256'])
    inherited_expected = {key for key, model_info in allowed.items()
                          if model_info['revision_id'] != rid}
    need(inherited == inherited_expected, 'inherited_model_missing')
    if state is not None:
        need(len(observed) == state['actual_models'], 'invalid_plan_progress')
    if status == 'completed':
        need(observed == set(allowed), 'completion_model_set_changed')
    if MODE == 'progress':
        models.update(observed)
    candidates = [dict(candidate_id=item['candidate_id'], record_id=item['candidate_id'],
                       sampling_plan=None, models=item['models']) for item in plan['candidates']]
    task_inputs = dict(schema_version=2, identity_sha256=identity_sha,
        bindings=dict(phase_binding), source_paths=dict(records_sha256=source['path'],
            plan_sha256=base + '/plan.public.json'), sampling_plan=None, candidates=candidates,
        plan_revision=dict(revision_id=rid, plan_sha256=plan_sha,
            parent_plan_sha256=plan['parent']['sha256'] if plan['parent'] else None,
            input_identity_sha256=source['sha256'], engine=engine,
            scientific_parameters_sha256=parameters_sha,
            ancestor_plan_sha256s=[resolved['hashes'][key] for key in resolved['ancestors']]),
        revisions=[dict(revision_id=key, label=value['label'], plan_sha256=resolved['hashes'][key],
            planned_models=value['expected_models'],
            scientific_parameters_sha256=value['scientific_parameters_sha256'])
            for key, value in resolved['plans'].items()])
    return status, plan['expected_models'], seal_hashes
def candidate_scalar_scores(payload):
    native = payload.get('native_metrics', {})
    need(isinstance(native, dict), 'invalid_scores')
    merged = {name: payload[name] for name in METRICS if name in payload}
    for name in METRICS:
        if name not in native:
            continue
        value = native[name]
        if value == 'not_available':
            value = None
        if name in merged:
            existing = merged[name]
            need((scalar(existing) and scalar(value) and existing == value) or
                 (existing is None and value is None), 'invalid_scores')
        else:
            merged[name] = value
    return merged

def prepare_candidate_context(metadata, identity_sha, bounded_read):
    global SESSION_CAPTURING, SESSION_CANDIDATE_CONTEXT
    if PERSISTENT and SESSION_CANDIDATE_CONTEXT is not None:
        context = SESSION_CANDIDATE_CONTEXT
        need(context['identity_sha'] == identity_sha and (context['status'] != 'running' or
             process_alive(context['running_receipt'])), 'task_source_changed')
        return context
    SESSION_CAPTURING = PERSISTENT
    try:
        # A new plan index, phase or completion receipt invalidates this read round.
        safe('task-plan/index.public.json', False)
        candidate_rows, candidate_sha = bounded_read('input/candidates.json', MAX_CONTRACT)
        need(candidate_sha == metadata.get('candidate_manifest_sha256') and
             isinstance(candidate_rows, list) and 0 < len(candidate_rows) <= MAX_FILES and
             type(metadata.get('candidate_count')) is int and
             len(candidate_rows) == metadata['candidate_count'], 'input_records_changed')
        bindings = dict(records_sha256=candidate_sha)
        seeds, samples = metadata.get('seeds'), metadata.get('samples')
        need(isinstance(seeds, list) and seeds and len(seeds) <= 10000 and
             all(type(n) is int and 0 <= n <= 10**12 for n in seeds) and
             len(set(seeds)) == len(seeds) and samples == [0] and
             metadata.get('samples_per_seed') == 1, 'invalid_seed_plan')
        expected = len(candidate_rows) * len(seeds)
        need(expected <= MAX_FILES and expected_count(metadata) == expected,
             'expected_model_set_changed')
        candidates = {}
        for row in candidate_rows:
            need(isinstance(row, dict), 'invalid_input_records')
            cid = row.get('candidate_id')
            model_key(cid, 0, 0)
            need('/' not in relative(cid) and cid not in candidates and
                 isinstance(row.get('sequence_sha256'), str) and
                 hash_pattern.fullmatch(row['sequence_sha256']), 'invalid_input_records')
            sequence = row.get('sequence')
            need(isinstance(sequence, str) and
                 hashlib.sha256(sequence.encode('ascii')).hexdigest() == row['sequence_sha256'],
                 'input_records_changed')
            candidates[cid] = row['sequence_sha256']
        inputs = input_plan_manifest(candidate_rows, seeds, samples,
                                    'input/candidates.json', candidate_sha, identity_sha)
        status, completed, running_receipt = 'unknown', None, None
        phases = campaign_phases(identity_sha, identity_sha,
                                 globals().get('provenance_root') or sys.argv[1],
                                 phase_read, phase_resume_roots, phase_file_sha)
        for _, _, phase_root, claim, contract, phase_sha in phases[-1:]:
            completed_read = phase_read(phase_root + '/completed.public.json')
            status = campaign_terminal(claim, contract, phase_sha, completed_read,
                phase_read(phase_root + '/finished.public.json'),
                phase_read(phase_root + '/failed.public.json'))
            if status == 'completed':
                completed = completed_read[0]
                bindings['completion_sha256'] = completed_read[1]
            elif status == 'unknown':
                for name in ('worker_started.public.json', 'started.public.json',
                             'execution_once.public.json', 'launch.public.json'):
                    running = optional(phase_root + '/' + name)
                    if campaign_started_bound(running, claim, contract, phase_sha) and (
                            process_alive(running)):
                        status, running_receipt = 'running', running
                        break
        paths = {'audit/candidates/' + cid + '.public.json': cid for cid in candidates}
        declared, model_bindings = {}, {}
        if completed is not None:
            need(completed.get('candidate_count') == len(candidates) and
                 completed.get('formal_models') == completed.get('expected_models') == expected,
                 'completion_model_set_changed')
            closed = completed.get('closed_groups')
            need(isinstance(closed, list), 'completion_groups_missing')
            for item in closed:
                need(isinstance(item, dict) and type(item.get('bytes')) is int and
                     item['bytes'] >= 0 and isinstance(item.get('sha256'), str) and
                     hash_pattern.fullmatch(item['sha256']), 'invalid_model_seal')
                path = relative(item.get('path'))
                need(path not in declared, 'completion_groups_duplicate')
                declared[path] = item['sha256']
            need(set(declared) == set(paths), 'completion_groups_changed')
            values = completed.get('model_bindings')
            need(isinstance(values, list) and len(values) == expected,
                 'completion_model_set_changed')
            for item in values:
                need(isinstance(item, dict), 'completion_model_set_changed')
                key = model_key(item.get('candidate_id'), item.get('seed'), item.get('sample'))
                need(key not in model_bindings and item.get('candidate_id') in candidates and
                     item.get('seed') in seeds and item.get('sample') == 0 and
                     all(isinstance(item.get(k), str) and hash_pattern.fullmatch(item[k])
                         for k in ('seal_sha256', 'cif_sha256', 'score_sha256')),
                     'completion_model_set_changed')
                model_bindings[key] = tuple(item[k] for k in (
                    'seal_sha256', 'cif_sha256', 'score_sha256'))
        context = dict(identity_sha=identity_sha, candidates=candidates, paths=paths,
            seeds=seeds, samples=samples, expected=expected, inputs=inputs,
            input_binding=bindings, status=status, completed=completed is not None,
            declared=declared, model_bindings=model_bindings, running_receipt=running_receipt)
        if PERSISTENT:
            SESSION_CANDIDATE_CONTEXT = context
        return context
    finally:
        SESSION_CAPTURING = False

def inspect_candidate_campaign(metadata, identity_sha):
    import time
    global task_inputs, candidate_inventory
    started_at = time.monotonic()
    consumed = 0
    read_budget = 128 * 1024 * 1024

    def bounded_read(path, limit=MAX_JSON):
        nonlocal consumed
        size = safe(path).stat().st_size
        consumed += size
        need(consumed <= read_budget and time.monotonic() - started_at < 90,
             'candidate_read_budget')
        return read(path, limit)

    def fact(value):
        need(isinstance(value, dict) and type(value.get('bytes')) is int and
             value['bytes'] >= 0 and isinstance(value.get('sha256'), str) and
             hash_pattern.fullmatch(value['sha256']), 'invalid_model_seal')
        return relative(value.get('path'))

    def read_fact(value):
        path = fact(value)
        payload, digest = bounded_read(path)
        need(digest == value['sha256'] and safe(path).stat().st_size == value['bytes'],
             'sealed_group_changed')
        return payload, digest

    def source_file(value, kind, key):
        path = fact(value)
        add_file(path, kind, key, value['sha256'])
        need(files[path]['size_bytes'] == value['bytes'], 'file_changed')
        return path

    context = prepare_candidate_context(metadata, identity_sha, bounded_read)
    candidates, paths = context['candidates'], context['paths']
    seeds, samples, expected = context['seeds'], context['samples'], context['expected']
    status, completed = context['status'], context['completed']
    task_inputs = context['inputs']
    input_binding.update(context['input_binding'])
    need(MODE != 'page' or set(SELECTED) <= set(paths), 'sealed_group_changed')
    inventory = MODE == 'progress' and PROGRESS_CURSOR is not None
    cursor = PROGRESS_CURSOR if inventory else 0
    need(not inventory or cursor < len(paths), 'invalid_inventory_cursor')
    scanned_until = cursor
    seal_hashes, seed_hashes, loaded_bindings = {}, {}, {}
    for index, (path, cid) in enumerate(paths.items()):
        if inventory and index < cursor:
            continue
        if MODE == 'page' and path not in SELECTED:
            continue
        if inventory and index > cursor and (
                index - cursor >= 256 or time.monotonic() - started_at >= 75):
            break
        target = safe(path, False)
        if target is None:
            need(MODE != 'page', 'sealed_group_changed')
            need(not completed, 'completion_groups_changed')
            scanned_until = index + 1
            continue
        if inventory and index > cursor and consumed + target.stat().st_size > read_budget:
            break
        receipt, digest = bounded_read(path)
        scanned_until = index + 1
        need(isinstance(receipt, dict) and receipt.get('passed') is True and
             receipt.get('contract_sha256') == identity_sha and
             receipt.get('candidate_id') == cid and receipt.get('engine') == 'graph' and
             receipt.get('sequence_sha256') == candidates[cid] and
             receipt.get('seeds') == seeds and receipt.get('samples') == samples and
             type(receipt.get('actual_models')) is int and
             receipt['actual_models'] == len(seeds), 'invalid_model_seal')
        seal_hashes[path] = digest
        groups.append(dict(path=path, sha256=digest, model_count=len(seeds)))
        need(MODE != 'page' or SELECTED[path] == digest, 'sealed_group_changed')
        seed_receipts = receipt.get('seed_receipts')
        need(isinstance(seed_receipts, list) and len(seed_receipts) == len(seeds),
             'invalid_model_seal')
        facts = {}
        for item in seed_receipts:
            seed_path = fact(item)
            need(seed_path not in facts, 'duplicate_model_identity')
            facts[seed_path] = item
        seed_paths = {'models/' + cid + '/seed' + str(n) + '.complete.json': n for n in seeds}
        need(set(facts) == set(seed_paths), 'unexpected_model_identity')
        if MODE != 'progress':
            add_file(path, 'report', expected=digest)
        for seed_path, seed in seed_paths.items():
            key = model_key(cid, seed, 0)
            model(key)
            seed_hashes[key] = facts[seed_path]['sha256']
            if MODE == 'progress':
                continue
            seal, seed_sha = read_fact(facts[seed_path])
            need(isinstance(seal, dict) and seal.get('passed') is True and
                 seal.get('contract_sha256') == identity_sha and
                 seal.get('candidate_id') == cid and seal.get('seed') == seed and
                 type(seal.get('seed')) is int and seal.get('sample') == 0 and
                 type(seal.get('sample')) is int and seal.get('engine') == 'graph' and
                 seal.get('sequence_sha256') == candidates[cid] and
                 seal.get('sequence_verified') is True and
                 isinstance(seal.get('models'), list) and len(seal['models']) == 1,
                 'invalid_model_seal')
            item = seal['models'][0]
            need(isinstance(item, dict) and item.get('sample') == 0 and
                 type(item.get('sample')) is int, 'invalid_model_seal')
            add_file(seed_path, 'report', key, seed_sha)
            structure = source_file(item.get('cif_file'), 'structure', key)
            need(structure == item.get('cif') and structure.endswith('.cif') and
                 item['cif_file']['sha256'] == item.get('cif_sha256'), 'invalid_model_seal')
            scores = fact(item.get('score_json'))
            need(scores == str(PurePosixPath(structure).with_suffix('.json')),
                 'invalid_model_seal')
            score, score_sha = read_fact(item['score_json'])
            need(score == {k:v for k,v in item.items() if k not in ('score_json', 'cif_file')},
                 'sealed_score_changed')
            source_file(item['score_json'], 'score', key)
            loaded_bindings[key] = (seed_sha, item['cif_sha256'], score_sha)
            array = source_file(item.get('confidence_npz'), 'score', key)
            need(array.endswith('.npz'), 'invalid_score_array')
            score_row(key, cid, candidate_scalar_scores(score), seed, 0)
    if completed:
        need(MODE == 'page' or inventory or len(models) == expected,
             'completion_model_set_changed')
        declared, model_bindings = context['declared'], context['model_bindings']
        need((declared == seal_hashes if not (
             MODE == 'page' or inventory) else
             all(declared.get(path) == sha for path, sha in seal_hashes.items())),
             'completion_groups_changed')
        for key in models:
            need(key in model_bindings and model_bindings[key][0] == seed_hashes[key],
                 'completion_model_set_changed')
            if key in loaded_bindings:
                need(loaded_bindings[key] == model_bindings[key], 'completion_model_set_changed')
    if inventory:
        candidate_inventory = dict(cursor=cursor, candidate_count=len(paths),
            next_cursor=scanned_until if scanned_until < len(paths) else None)
    return ('unknown' if MODE == 'page' else status), expected, seal_hashes

import re as _result_re

RESULT_ENGINE_ALIASES = {
    'af3': 'af3', 'alphafold3': 'af3', 'alphafold_3': 'af3', 'alphafold 3': 'af3',
    'b2': 'boltz2', 'boltz2': 'boltz2', 'boltz-2': 'boltz2',
    'esmfull': 'esmfold2', 'esmfold2': 'esmfold2',
    'esmfold2_full': 'esmfold2', 'esmfold2-full': 'esmfold2', 'esmfold2 full': 'esmfold2',
    'of3': 'openfold3', 'openfold3': 'openfold3', 'openfold 3': 'openfold3',
    'opendde': 'opendde', 'protenix': 'protenix', 'pxdesign': 'pxdesign',
}
SAMPLE_SUMMARY_ENGINES = ('opendde', 'protenix')

def result_engine(value):
    return RESULT_ENGINE_ALIASES.get(value.strip().casefold()) if isinstance(value, str) else None

def model_folder_slot(path, engine):
    parts = path.split('/')
    if (len(parts) != 5 or parts[0] != 'output' or result_engine(parts[1]) != engine
            or not parts[2] or parts[2].startswith('.') or parts[4] != 'score.json'):
        return None
    match = _result_re.fullmatch(r'seed([0-9]{1,13})_sample([0-9]{1,13})', parts[3])
    if match:
        return parts[2], int(match[1]), int(match[2])
    return None

def af3_companion_paths(structure, label):
    folder, separator, filename = structure.rpartition('/')
    stem = filename.rsplit('.', 1)[0]
    prefix = folder + separator
    indexed = _result_re.fullmatch(r'(.+)_model_([0-9]+)', stem, _result_re.I)
    if indexed:
        base, sample = indexed.groups()
        names = [f'{base}_{label}_{sample}.json']
        if label == 'confidences':
            names.append(f'{base}_full_data_{sample}.json')
        if label == 'data':
            names.extend([f'{base}_data.json', f'{base}_job_request.json'])
    elif stem == 'model':
        names = [label + '.json']
    else:
        names = [stem.removesuffix('_model') + '_' + label + '.json']
    return [prefix + name for name in names]

def af3_score_paths(structure):
    return af3_companion_paths(structure, 'summary_confidences')

def boltz2_score_paths(structure):
    folder, separator, name = structure.rpartition('/')
    return [folder + separator + 'confidence_' + name.rsplit('.', 1)[0] + '.json']

def esmfold2_score_paths(structure):
    stem = structure.rsplit('.', 1)[0]
    return [stem + '.score.json', stem + '.scores.json']

def openfold3_score_paths(structure):
    stem = structure.rsplit('.', 1)[0]
    return [stem + '_scores.json', stem + '.scores.json', stem + '.score.json']

def sample_summary_paths(structure):
    match = _result_re.fullmatch(r'(.*)_sample_([0-9]+)\.cif', structure)
    return [match[1] + '_summary_confidence_sample_' + match[2] + '.json'] if match else []

RESULT_SCORE_PATHS = {'af3': af3_score_paths, 'boltz2': boltz2_score_paths,
                      'esmfold2': esmfold2_score_paths, 'openfold3': openfold3_score_paths,
                      'opendde': sample_summary_paths, 'protenix': sample_summary_paths}

def result_score_path(engine, structure, available, declared=None):
    if declared is not None:
        if not isinstance(declared, str) or declared not in available:
            raise ValueError('model_file_missing')
        return declared
    adapter = RESULT_SCORE_PATHS.get(engine)
    matches = [p for p in adapter(structure) if p in available] if adapter else []
    sibling = structure.rpartition('/')[0] + '/score.json'
    if structure.endswith('/model.cif') and model_folder_slot(sibling, engine) and sibling in available:
        matches.append(sibling)
    if len(matches) != 1:
        raise ValueError('ambiguous_model_score' if matches else 'model_score_missing')
    return matches[0]

def result_scores(engine, payload):
    if not isinstance(payload, dict):
        raise ValueError('invalid_scores')
    result = dict(payload)
    # Preserve original numbers and scales. Never infer a scale from magnitude.
    if engine == 'esmfold2' and payload.get('native_scale') == '0_to_1':
        if 'plddt' in payload:
            result['plddt_mean'] = payload['plddt']
    return result


import codecs as _cj_codecs
import hashlib as _cj_hashlib
import json as _cj_json
import math as _cj_math
import re as _cj_re


class _CompletionJSON:
    _spaces = _cj_re.compile(r"[ \t\r\n]*")
    _string_end = _cj_re.compile(r'["\\\x00-\x1f]')
    _number_chars = _cj_re.compile(r"[0-9eE.+-]*")
    _number = _cj_re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")

    def __init__(self, chunks, max_items, max_depth, max_string_chars, max_number_chars):
        if any(type(n) is not int or n < 1 for n in
               (max_items, max_depth, max_string_chars, max_number_chars)):
            raise ValueError("invalid JSON limits")
        self.chunks = iter(chunks)
        self.decoder = _cj_codecs.getincrementaldecoder("utf-8")("strict")
        self.digest = _cj_hashlib.sha256()
        self.pending = memoryview(b"")
        self.buffer, self.pos, self.eof = "", 0, False
        self.max_items, self.max_depth = max_items, min(max_depth, 128)
        self.max_string_chars, self.max_number_chars = max_string_chars, max_number_chars
        self.open_key_chars = self.captured_items = self.captured_chars = 0

    def _fill(self):
        while self.pos == len(self.buffer) and not self.eof:
            if not self.pending:
                try:
                    chunk = next(self.chunks)
                except StopIteration:
                    self.buffer = self.decoder.decode(b"", final=True)
                    self.pos, self.eof = 0, True
                    break
                if not isinstance(chunk, bytes):
                    raise ValueError("JSON chunks must be bytes")
                self.digest.update(chunk)
                self.pending = memoryview(chunk)
            part, self.pending = self.pending[:65536], self.pending[65536:]
            self.buffer, self.pos = self.decoder.decode(part), 0
        return self.pos < len(self.buffer)

    def _peek(self):
        return self.buffer[self.pos] if self._fill() else ""

    def _take(self):
        char = self._peek()
        if not char:
            raise ValueError("truncated JSON")
        self.pos += 1
        return char

    def _space(self):
        while self._fill():
            self.pos = self._spaces.match(self.buffer, self.pos).end()
            if self.pos < len(self.buffer):
                break

    def _expect(self, char):
        self._space()
        if self._take() != char:
            raise ValueError("invalid JSON punctuation")

    def _string(self):
        if self._take() != '"':
            raise ValueError("JSON object keys must be strings")
        parts, length = ['"'], 0
        while self._fill():
            match = self._string_end.search(self.buffer, self.pos)
            end = match.start() if match else len(self.buffer)
            part = self.buffer[self.pos:end]
            length += len(part)
            if length > self.max_string_chars:
                raise ValueError("JSON string exceeds limit")
            parts.append(part)
            self.pos = end
            if match is None:
                continue
            char = self._take()
            parts.append(char)
            if char == '"':
                return _cj_json.loads("".join(parts))
            if char != "\\":
                raise ValueError("JSON string contains a control character")
            parts.append(self._take())
            length += 2
            if length > self.max_string_chars:
                raise ValueError("JSON string exceeds limit")
        raise ValueError("truncated JSON string")

    def _numeric(self):
        parts, length = [], 0
        while self._fill():
            end = self._number_chars.match(self.buffer, self.pos).end()
            part = self.buffer[self.pos:end]
            length += len(part)
            if length > self.max_number_chars:
                raise ValueError("JSON number exceeds limit")
            parts.append(part)
            self.pos = end
            if end < len(self.buffer):
                break
        raw = "".join(parts)
        if self._number.fullmatch(raw) is None:
            raise ValueError("invalid JSON number")
        value = _cj_json.loads(raw)
        if isinstance(value, float) and not _cj_math.isfinite(value):
            raise ValueError("non-finite JSON number")
        return value

    def _capture(self, value):
        self.captured_items += 1
        if isinstance(value, str):
            self.captured_chars += len(value)
        if self.captured_items > self.max_items * 16 or self.captured_chars > 64 * 1024 * 1024:
            raise ValueError("JSON projection exceeds limit")

    def _value(self, capture, depth):
        if depth > self.max_depth:
            raise ValueError("JSON nesting exceeds limit")
        self._space()
        char = self._peek()
        if not char:
            raise ValueError("truncated JSON value")
        if capture:
            self._capture(None)
        if char == "{":
            return self._object(capture, depth)
        if char == "[":
            return self._array(capture, depth)
        if char == '"':
            value = self._string()
        elif char in "-0123456789":
            value = self._numeric()
        else:
            words = {"t": ("true", True), "f": ("false", False), "n": ("null", None)}
            if char not in words:
                raise ValueError("invalid JSON value")
            word, value = words[char]
            if "".join(self._take() for _ in word) != word:
                raise ValueError("invalid JSON literal")
        if capture and isinstance(value, str):
            self._capture(value)
        return value if capture else None

    def _array(self, capture, depth):
        self._expect("[")
        output, count = ([] if capture else None), 0
        self._space()
        if self._peek() == "]":
            self._take()
            return output
        while True:
            count += 1
            if count > self.max_items:
                raise ValueError("JSON array exceeds item limit")
            value = self._value(capture, depth + 1)
            if capture:
                output.append(value)
            self._space()
            char = self._take()
            if char == "]":
                return output
            if char != ",":
                raise ValueError("invalid JSON array")

    def _object(self, capture, depth, selected=None):
        self._expect("{")
        output = {} if capture or selected is not None else None
        seen, key_chars = set(), 0
        try:
            self._space()
            if self._peek() == "}":
                self._take()
                return output
            while True:
                self._space()
                key = self._string()
                if key in seen:
                    raise ValueError("duplicate JSON object key")
                seen.add(key)
                key_chars += len(key)
                self.open_key_chars += len(key)
                if len(seen) > self.max_items or self.open_key_chars > 4 * 1024 * 1024:
                    raise ValueError("JSON object exceeds key limit")
                self._expect(":")
                keep = capture or (selected is not None and key in selected)
                if keep:
                    self._capture(key)
                value = self._value(keep, depth + 1)
                if keep:
                    output[key] = value
                self._space()
                char = self._take()
                if char == "}":
                    return output
                if char != ",":
                    raise ValueError("invalid JSON object")
        finally:
            self.open_key_chars -= key_chars


def completion_json_project(chunks, selected_fields, max_items=100000, *,
                            max_depth=64, max_string_chars=1048576, max_number_chars=256):
    """Return selected top-level fields and SHA-256 of the complete raw document.

    max_items bounds each container, including skipped containers. A fixed 64 MiB
    retained-text budget and max_items * 16 retained-node budget bound projection
    memory separately; skipped model arrays never accumulate. Token lengths are
    measured in serialized characters. No selected-field schema is inferred.
    """
    selected = frozenset(selected_fields)
    if any(not isinstance(key, str) for key in selected):
        raise ValueError("selected JSON field names must be strings")
    reader = _CompletionJSON(chunks, max_items, max_depth, max_string_chars, max_number_chars)
    output = reader._object(False, 0, selected)
    reader._space()
    if reader._peek():
        raise ValueError("trailing JSON data")
    return output, reader.digest.hexdigest()

import re as _result_re

RESULT_ENGINE_ALIASES = {
    'af3': 'af3', 'alphafold3': 'af3', 'alphafold_3': 'af3', 'alphafold 3': 'af3',
    'b2': 'boltz2', 'boltz2': 'boltz2', 'boltz-2': 'boltz2',
    'esmfull': 'esmfold2', 'esmfold2': 'esmfold2',
    'esmfold2_full': 'esmfold2', 'esmfold2-full': 'esmfold2', 'esmfold2 full': 'esmfold2',
    'of3': 'openfold3', 'openfold3': 'openfold3', 'openfold 3': 'openfold3',
    'opendde': 'opendde', 'protenix': 'protenix', 'pxdesign': 'pxdesign',
}
SAMPLE_SUMMARY_ENGINES = ('opendde', 'protenix')

def result_engine(value):
    return RESULT_ENGINE_ALIASES.get(value.strip().casefold()) if isinstance(value, str) else None

def model_folder_slot(path, engine):
    parts = path.split('/')
    if (len(parts) != 5 or parts[0] != 'output' or result_engine(parts[1]) != engine
            or not parts[2] or parts[2].startswith('.') or parts[4] != 'score.json'):
        return None
    match = _result_re.fullmatch(r'seed([0-9]{1,13})_sample([0-9]{1,13})', parts[3])
    if match:
        return parts[2], int(match[1]), int(match[2])
    return None

def af3_companion_paths(structure, label):
    folder, separator, filename = structure.rpartition('/')
    stem = filename.rsplit('.', 1)[0]
    prefix = folder + separator
    indexed = _result_re.fullmatch(r'(.+)_model_([0-9]+)', stem, _result_re.I)
    if indexed:
        base, sample = indexed.groups()
        names = [f'{base}_{label}_{sample}.json']
        if label == 'confidences':
            names.append(f'{base}_full_data_{sample}.json')
        if label == 'data':
            names.extend([f'{base}_data.json', f'{base}_job_request.json'])
    elif stem == 'model':
        names = [label + '.json']
    else:
        names = [stem.removesuffix('_model') + '_' + label + '.json']
    return [prefix + name for name in names]

def af3_score_paths(structure):
    return af3_companion_paths(structure, 'summary_confidences')

def boltz2_score_paths(structure):
    folder, separator, name = structure.rpartition('/')
    return [folder + separator + 'confidence_' + name.rsplit('.', 1)[0] + '.json']

def esmfold2_score_paths(structure):
    stem = structure.rsplit('.', 1)[0]
    return [stem + '.score.json', stem + '.scores.json']

def openfold3_score_paths(structure):
    stem = structure.rsplit('.', 1)[0]
    return [stem + '_scores.json', stem + '.scores.json', stem + '.score.json']

def sample_summary_paths(structure):
    match = _result_re.fullmatch(r'(.*)_sample_([0-9]+)\.cif', structure)
    return [match[1] + '_summary_confidence_sample_' + match[2] + '.json'] if match else []

RESULT_SCORE_PATHS = {'af3': af3_score_paths, 'boltz2': boltz2_score_paths,
                      'esmfold2': esmfold2_score_paths, 'openfold3': openfold3_score_paths,
                      'opendde': sample_summary_paths, 'protenix': sample_summary_paths}

def result_score_path(engine, structure, available, declared=None):
    if declared is not None:
        if not isinstance(declared, str) or declared not in available:
            raise ValueError('model_file_missing')
        return declared
    adapter = RESULT_SCORE_PATHS.get(engine)
    matches = [p for p in adapter(structure) if p in available] if adapter else []
    sibling = structure.rpartition('/')[0] + '/score.json'
    if structure.endswith('/model.cif') and model_folder_slot(sibling, engine) and sibling in available:
        matches.append(sibling)
    if len(matches) != 1:
        raise ValueError('ambiguous_model_score' if matches else 'model_score_missing')
    return matches[0]

def result_scores(engine, payload):
    if not isinstance(payload, dict):
        raise ValueError('invalid_scores')
    result = dict(payload)
    # Preserve original numbers and scales. Never infer a scale from magnitude.
    if engine == 'esmfold2' and payload.get('native_scale') == '0_to_1':
        if 'plddt' in payload:
            result['plddt_mean'] = payload['plddt']
    return result

SOURCE_IDENTITY_FILE_LIMIT = 32 * 1024 * 1024
SOURCE_IDENTITY_TOTAL_LIMIT = 64 * 1024 * 1024
SOURCE_BOLTZ_CAMPAIGNS = {
    'kyno.dog_threechain.campaign.v1': (('A', 'B', 'C'), 'id'),
    'kyno.taci_twochain.campaign.v1': (('A', 'B'), None),
}
_SOURCE_IDENTITY_FIELDS = frozenset((
    'schema', 'engine', 'implementation', 'dialect', 'parameters', 'input', 'files',
    'server_root', 'canonical_server_root', 'task_id', 'job_id', 'records_sha256',
    'input_records_sha256', 'records_path', 'record_file', 'candidate_count',
    'expected_models', 'expected_groups', 'seeds', 'samples', 'samples_per_seed',
    'chain_order', 'sampling_identity', 'b2_parameters',
    'identity', 'runtime_identity', 'active_phase', 'arm', 'root', 'task', 'groups', 'candidates', 'models',
))


class _SourceIdentityJSON(_CompletionJSON):
    def _object(self, capture, depth, selected=None):
        if depth != 0 and selected != 'input-marker':
            return super()._object(capture, depth, selected)
        self._expect('{')
        output, seen, key_chars = {}, set(), 0
        try:
            self._space()
            if self._peek() == '}':
                self._take()
                return output
            while True:
                self._space()
                key = self._string()
                if key in seen:
                    raise ValueError('duplicate JSON object key')
                seen.add(key)
                key_chars += len(key)
                self.open_key_chars += len(key)
                if len(seen) > self.max_items or self.open_key_chars > 4 * 1024 * 1024:
                    raise ValueError('JSON object exceeds key limit')
                self._expect(':')
                self._space()
                if selected == 'input-marker':
                    is_records = key == 'records' and self._peek() == '['
                    self._value(False, depth + 1)
                    if key == 'records':
                        output[key] = [] if is_records else None
                elif key in selected:
                    self._capture(key)
                    if key in ('files', 'input'):
                        if self._peek() == '{':
                            projection = ({'runtime/b2/contract.json', 'work/b2/worker.py',
                                           'runtime/b2/chunks.public.json',
                                           'input/records.private.json', 'input/chunks.public.json',
                                           'input/identity.public.json'} if key == 'files'
                                          else 'input-marker')
                            output[key] = self._object(False, depth + 1, projection)
                        else:
                            self._value(False, depth + 1)
                            output[key] = None
                    else:
                        output[key] = self._value(True, depth + 1)
                else:
                    self._value(False, depth + 1)
                self._space()
                char = self._take()
                if char == '}':
                    return output
                if char != ',':
                    raise ValueError('invalid JSON object')
        finally:
            self.open_key_chars -= key_chars


def source_identity_project(chunks, selected_fields=None):
    selected = (_SOURCE_IDENTITY_FIELDS if selected_fields is None
                else frozenset(selected_fields))
    if any(not isinstance(key, str) for key in selected):
        raise ValueError('invalid source identity fields')
    reader = _SourceIdentityJSON(chunks, 200000, 64, 1048576, 256)
    if reader._peek() == '\ufeff':
        reader._take()
    output = reader._object(False, 0, selected)
    reader._space()
    if reader._peek():
        raise ValueError('trailing JSON data')
    return output, reader.digest.hexdigest()


def source_per_model(payload):
    return (isinstance(payload.get('arm'),dict) and result_engine(payload['arm'].get('engine'))
            and isinstance(payload.get('groups'),list) and type(payload.get('candidates')) is int)

def source_model_folders(payload):
    if payload.get('schema') == 'kyno.model-folders.v1':
        return True
    return (not payload.get('schema') and isinstance(payload.get('job_id'), str)
            and isinstance(payload.get('files'), dict)
            and isinstance(payload['files'].get('input/records.private.json'), str)
            and type(payload.get('candidates')) is int and type(payload.get('models')) is int
            and isinstance(payload.get('seeds'), list) and isinstance(payload.get('samples'), list)
            and bool(result_engine(payload.get('engine'))))

def source_sealed_batch(payload):
    """Recognize a data layout, not a project name, chain count or scientific mode."""
    return (isinstance(payload.get('identity'), dict) and
            isinstance(payload.get('files'), dict) and
            {'input/records.private.json', 'input/chunks.public.json'} <= set(payload['files']))


def source_batch_roots(payload):
    """Follow the contract's effective phase, never infer it from folder order."""
    phase = payload.get('active_phase', 'initial')
    if not isinstance(phase, str) or not _cj_re.fullmatch(r'[A-Za-z0-9_-]{1,80}', phase):
        raise ValueError('phase_binding_changed')
    suffix = '' if phase == 'initial' else '/' + phase
    return 'output' + suffix, 'audit' + suffix


def source_identity_engine(payload, root, read_document):
    """Infer only explicit evidence or a known schema with a SHA-bound runtime.

    read_document(relative_path) returns (projection_or_full_payload, SHA, size).
    Callers enforce safe paths, unchanged files, deadlines and aggregate budgets.
    The returned engine never replaces the root document's identity SHA.
    """
    def named(value):
        return result_engine(value)
    def require(value):
        if not value:
            raise ValueError('source_identity_binding')
    def same(left, right):
        return _cj_json.dumps(left, sort_keys=True, separators=(',', ':'), allow_nan=False) == (
            _cj_json.dumps(right, sort_keys=True, separators=(',', ':'), allow_nan=False))
    if source_per_model(payload):
        require(payload.get('root',payload.get('server_root')) == root)
        engine=result_engine(payload['arm']['engine'])
        require(payload.get('engine') is None or result_engine(payload['engine']) == engine)
        return engine
    if source_model_folders(payload):
        engine = named(payload.get('engine'))
        require(engine and payload.get('root') == root)
        return engine
    shape = SOURCE_BOLTZ_CAMPAIGNS.get(payload.get('schema'))
    if shape is not None:
        files = payload.get('files')
        pin = files.get('runtime/b2/contract.json') if isinstance(files, dict) else None
        require(isinstance(pin, dict))
        require(type(pin.get('bytes')) is int and 0 < pin['bytes'] <= SOURCE_IDENTITY_FILE_LIMIT)
        require(isinstance(pin.get('sha256'), str) and
                _cj_re.fullmatch('[0-9a-f]{64}', pin['sha256']) is not None)
        read = read_document('runtime/b2/contract.json')
        require(isinstance(read, tuple) and len(read) == 3)
        runtime, digest, size = read
        require(isinstance(runtime, dict) and digest == pin['sha256'] and size == pin['bytes'])
        require(payload.get('server_root') == root == runtime.get('canonical_server_root'))
        require(named(runtime.get('engine')) == 'boltz2')
        require(payload.get('engine') is None or named(payload['engine']) == 'boltz2')
        for key in ('task_id', 'records_sha256', 'candidate_count', 'expected_groups',
                    'expected_models', 'seeds', 'samples_per_seed', 'chain_order'):
            require(key in payload and key in runtime and same(payload[key], runtime[key]))
        require(isinstance(payload['task_id'], str) and bool(payload['task_id']))
        require(isinstance(payload['records_sha256'], str) and
                _cj_re.fullmatch('[0-9a-f]{64}', payload['records_sha256']) is not None)
        require(all(type(payload[k]) is int and payload[k] > 0 for k in
                    ('candidate_count', 'expected_groups', 'expected_models', 'samples_per_seed')))
        seeds = payload['seeds']
        require(isinstance(seeds, list) and bool(seeds) and
                all(type(seed) is int and seed >= 0 for seed in seeds) and
                len(set(seeds)) == len(seeds))
        require(payload['expected_models'] ==
                payload['candidate_count'] * len(seeds) * payload['samples_per_seed'])
        require(payload['chain_order'] == list(shape[0]))
        sampling = runtime.get('sampling_identity')
        require(isinstance(sampling, str) and bool(sampling))
        if payload['schema'] == 'kyno.dog_threechain.campaign.v1':
            require(payload.get('sampling_identity') == sampling)
        else:
            require(sampling == 'official_CLI_global_seed_sequential_stream')
            require('sampling_identity' not in payload or payload['sampling_identity'] == sampling)
        params = payload.get('b2_parameters')
        require(isinstance(params, dict) and same(params, runtime.get('parameters')))
        require(type(params.get('diffusion_samples')) is int and
                params['diffusion_samples'] == payload['samples_per_seed'])
        return 'boltz2'
    if source_sealed_batch(payload):
        source_batch_roots(payload)
        runtime = payload.get('runtime_identity', {})
        require(isinstance(runtime, dict) and payload.get('server_root') == root)
        engines = {value for value in (named(payload.get('engine')), named(runtime.get('engine')))
                   if value is not None}
        if isinstance(runtime.get('boltz_version'), str) and (
                _cj_re.fullmatch(r'2\.[0-9]+(?:\.[0-9]+)*(?:[a-zA-Z0-9.+-]*)',
                                 runtime['boltz_version'])):
            engines.add('boltz2')
        require(len(engines) <= 1)
        engine = next(iter(engines), None)
        for path in ('input/records.private.json', 'input/chunks.public.json'):
            pin = payload['files'][path]
            require(isinstance(pin, dict) and type(pin.get('bytes')) is int and
                    0 < pin['bytes'] <= SOURCE_IDENTITY_FILE_LIMIT and
                    isinstance(pin.get('sha256'), str) and
                    _cj_re.fullmatch('[0-9a-f]{64}', pin['sha256']) is not None)
        return engine
    engine = named(payload.get('engine'))
    if engine is None and payload.get('implementation') == (
            'official_native_Boltz_CLI_with_native_score_CUDA_Graph'):
        engine = 'boltz2'
    if engine is None and payload.get('dialect') == 'alphafold3':
        engine = 'af3'
    return engine

def dog_phase_state(metadata, identity_sha, runtime, runtime_sha, task_root,
                    read_optional, file_sha, alive):
    if metadata.get('schema') == 'kyno.taci_twochain.campaign.v1':
        return taci_phase_state(metadata, identity_sha, runtime, runtime_sha,
                                read_optional, file_sha, alive)
    def require(value):
        if not value:
            raise ValueError('phase_binding_changed')
    def payload(path):
        result = read_optional(path)
        if result is None:
            return None
        require(isinstance(result[0], dict))
        return result[0]
    original = metadata.get('files', {}).get('work/b2/worker.py', {})
    original_sha = original.get('sha256')
    require(isinstance(original_sha, str) and len(original_sha) == 64 and
            file_sha('work/b2/worker.py') == original_sha)
    allowed_workers = {original_sha}
    manifest_path = 'maintenance/boltz_resume01/package/manifest.public.json'
    manifest_read = read_optional(manifest_path)
    manifest_sha = None
    if manifest_read is not None:
        manifest, manifest_sha = manifest_read
        require(isinstance(manifest, dict) and
                manifest.get('schema') == 'kyno.dog.boltz_resume01.v1' and
                manifest.get('root') == task_root and
                manifest.get('phase') == task_root + '/maintenance/boltz_resume01' and
                manifest.get('contract_sha256') == identity_sha and
                manifest.get('old_worker_sha256') == original_sha and
                manifest.get('automatic_retry') is False)
        package = manifest.get('files')
        require(isinstance(package, dict) and
                set(package) == {'resume_worker.py', 'pause_proof.public.json'})
        for name, fact in package.items():
            require(isinstance(fact, dict) and type(fact.get('bytes')) is int and
                    fact['bytes'] >= 0 and file_sha('maintenance/boltz_resume01/package/' +
                    name) == fact.get('sha256'))
        worker_sha = package['resume_worker.py']['sha256']
        claim = payload('maintenance/boltz_resume01/audit/launch_claim.public.json')
        if claim is not None:
            require(claim.get('passed') is True and
                    claim.get('contract_sha256') == identity_sha and
                    claim.get('manifest_sha256') == manifest_sha and
                    claim.get('pause_marker_sha256') == manifest.get('pause_marker_sha256'))
        phase = 'audit/b2/resume01'
        once = payload(phase + '/execution_once.public.json')
        # A prepared resume package is not itself a launch.
        if once is not None:
            require(claim is not None)
            allowed_workers.add(worker_sha)
        else:
            require(not any(payload(phase + '/' + name) for name in (
                'worker_started.public.json', 'completed.public.json', 'finished.public.json')))
            phase = None
    else:
        phase, once, worker_sha = None, None, original_sha
        require(read_optional('audit/b2/resume01/execution_once.public.json') is None)
    if phase is None:
        for name in ('rest', 'gate'):
            current = 'audit/b2/' + name
            once = payload(current + '/execution_once.public.json')
            if once is not None:
                phase, worker_sha, manifest_sha = current, original_sha, None
                break
    result = dict(status='unknown', phase=phase, completed=None,
                  completion_sha256=None, worker_sha256=worker_sha,
                  allowed_workers=allowed_workers)
    if phase is None:
        return result
    require(once.get('contract_sha256') == identity_sha and
            once.get('worker_sha256') == worker_sha and
            (manifest_sha is None or once.get('manifest_sha256') == manifest_sha))
    started = payload(phase + '/worker_started.public.json')
    if started is not None:
        require(started.get('contract_sha256') == runtime_sha and
                started.get('campaign_contract_sha256') == identity_sha and
                started.get('worker_sha256') == worker_sha and
                started.get('worker_pid') == once.get('worker_pid') and
                started.get('worker_start_ticks') == once.get('worker_start_ticks') and
                (manifest_sha is None or started.get('manifest_sha256') == manifest_sha))
    finished = payload(phase + '/finished.public.json')
    completed_read = read_optional(phase + '/completed.public.json')
    if finished is not None:
        require(finished.get('contract_sha256') == identity_sha and
                (manifest_sha is None or finished.get('manifest_sha256') == manifest_sha))
        exit_code = finished.get('worker_exit_code')
        require(type(exit_code) is int)
        if exit_code != 0 or finished.get('passed') is False:
            result['status'] = 'failed'
            return result
        if finished.get('passed') is True and completed_read is not None:
            completed, digest = completed_read
            require(isinstance(completed, dict) and completed.get('passed') is True and
                    completed.get('contract_sha256') == identity_sha and
                    completed.get('runtime_contract_sha256') == runtime_sha and
                    finished.get('completed_sha256') == digest and
                    (manifest_sha is None or completed.get('manifest_sha256') == manifest_sha))
            # Gate/rest completion is not completion of the entire campaign.
            if completed.get('phase') == 'all':
                require(completed.get('formal_models') == runtime.get('expected_models') and
                        completed.get('candidate_count') == runtime.get('candidate_count'))
                result.update(status='completed', completed=completed, completion_sha256=digest)
            return result
        return result
    if started is not None and alive(started):
        result['status'] = 'running'
    return result


def taci_phase_state(metadata, identity_sha, runtime, runtime_sha,
                     read_optional, file_sha, alive):
    def require(value):
        if not value:
            raise ValueError('phase_binding_changed')
    def read(path):
        result = read_optional(path)
        if result is not None:
            require(isinstance(result[0], dict))
        return result
    def payload(path):
        result = read(path)
        return result[0] if result else None
    original = metadata.get('files', {}).get('work/b2/worker.py', {})
    worker_sha = original.get('sha256')
    require(isinstance(worker_sha, str) and len(worker_sha) == 64 and
            file_sha('work/b2/worker.py') == worker_sha)
    result = dict(status='unknown', phase=None, completed=None,
                  completion_sha256=None, worker_sha256=worker_sha,
                  allowed_workers={worker_sha})
    phases, closed = {}, {}
    total = runtime['expected_models']
    for name, expected in (('gate', min(3, runtime['candidate_count'])),
                           ('rest', total - min(3, runtime['candidate_count']))):
        base = 'audit/b2/' + name
        once = payload(base + '/execution_once.public.json')
        started = payload(base + '/worker_started.public.json')
        finished = payload(base + '/finished.public.json')
        completion = read(base + '/completed.public.json')
        if once is None:
            require(started is None and finished is None and completion is None)
            continue
        require(once.get('contract_sha256') == identity_sha and
                once.get('worker_sha256') == worker_sha)
        if name == 'rest':
            require(phases.get('gate') == 'completed')
        result.update(phase=base, status='unknown')
        if started is not None:
            require(started.get('contract_sha256') == runtime_sha and
                    started.get('campaign_contract_sha256') == identity_sha and
                    started.get('worker_sha256') == worker_sha and
                    started.get('worker_pid') == once.get('worker_pid') and
                    started.get('worker_start_ticks') == once.get('worker_start_ticks'))
            if alive(started):
                result['status'] = 'running'
        if finished is None:
            require(completion is None or completion[0].get('contract_sha256') == identity_sha)
            continue
        require(finished.get('contract_sha256') == identity_sha and
                finished.get('phase') == name and type(finished.get('worker_exit_code')) is int)
        if finished['worker_exit_code'] != 0 or finished.get('passed') is False:
            result['status'] = 'failed'
            return result
        require(started is not None and finished.get('passed') is True and completion is not None)
        done, done_sha = completion
        require(finished.get('completed_sha256') == done_sha and done.get('passed') is True and
                done.get('contract_sha256') == identity_sha and
                done.get('runtime_contract_sha256') == runtime_sha and done.get('phase') == name and
                type(done.get('formal_models')) is int and done['formal_models'] == expected and
                done.get('candidate_count') == runtime['candidate_count'] and
                isinstance(done.get('closed_groups'), list))
        for group in done['closed_groups']:
            require(isinstance(group, dict) and isinstance(group.get('run'), str) and
                    group['run'].startswith('output/gpu_v1/boltz2/') and
                    '..' not in group['run'].split('/') and '\\' not in group['run'] and
                    group['run'] not in closed and isinstance(group.get('sha256'), str) and
                    len(group['sha256']) == 64)
            closed[group['run']] = group['sha256']
        phases[name] = 'completed'
        result['status'] = 'unknown'
    final = payload('audit/campaign/finished.public.json')
    complete_read = read('audit/campaign/completed.public.json')
    if final is None:
        return result
    require(final.get('contract_sha256') == identity_sha and
            type(final.get('worker_exit_code')) is int)
    if final['worker_exit_code'] != 0 or final.get('passed') is False:
        result['status'] = 'failed'
        return result
    require(final.get('passed') is True and complete_read is not None and
            phases == {'gate': 'completed', 'rest': 'completed'})
    complete, complete_sha = complete_read
    require(final.get('completed_sha256') == complete_sha and complete.get('passed') is True and
            complete.get('contract_sha256') == identity_sha and
            type(complete.get('formal_models')) is int and complete['formal_models'] == total and
            complete.get('candidate_count') == runtime['candidate_count'] and
            complete.get('engine_models') == {'boltz2': total} and
            complete.get('full_actual_source_verification') is True and
            len(closed) == runtime['expected_groups'])
    for key, expected in (
        ('terminals', {'audit/b2/gate/finished.public.json', 'audit/b2/rest/finished.public.json'}),
        ('verification_terminals', {'audit/campaign/b2_all_verify.terminal.public.json'})):
        facts = complete.get(key)
        require(isinstance(facts, list) and len(facts) == len(expected) and
                all(isinstance(fact, dict) for fact in facts) and
                {fact.get('path') for fact in facts} == expected)
        for fact in facts:
            require(type(fact.get('bytes')) is int and fact['bytes'] > 0 and
                    file_sha(fact['path']) == fact.get('sha256'))
    verify = payload('audit/campaign/b2_all_verify.terminal.public.json')
    require(verify.get('terminal') is True and type(verify.get('exit_code')) is int and
            verify['exit_code'] == 0 and verify.get('phase') == 'b2_all_verify')
    combined = dict(complete, phase='all', runtime_contract_sha256=runtime_sha,
                    closed_groups=[dict(run=path, sha256=digest)
                                   for path, digest in closed.items()])
    result.update(status='completed', completed=combined, completion_sha256=complete_sha)
    return result
DOG_SESSION_CONTEXT = None

def dog_document(path):
    value, digest = read(path, MAX_CONTRACT)
    return value, digest, safe(path).stat().st_size

def dog_pinned(metadata, path, limit=None):
    limit = MAX_CONTRACT if limit is None else limit
    fact = metadata.get('files', {}).get(path)
    need(isinstance(fact, dict) and type(fact.get('bytes')) is int and
         fact['bytes'] >= 0, 'runtime_contract_changed')
    value, digest = read(path, limit)
    need(digest == fact.get('sha256') and safe(path).stat().st_size == fact['bytes'],
         'runtime_contract_changed')
    return value, digest

def dog_context(metadata, identity_sha):
    global DOG_SESSION_CONTEXT, SESSION_CAPTURING
    if PERSISTENT and DOG_SESSION_CONTEXT is not None:
        need(DOG_SESSION_CONTEXT['identity_sha'] == identity_sha, 'task_source_changed')
        return DOG_SESSION_CONTEXT
    SESSION_CAPTURING = PERSISTENT
    try:
        runtime, runtime_sha = dog_pinned(metadata, 'runtime/b2/contract.json')
        need(source_identity_engine(metadata, provenance_root, dog_document) == 'boltz2',
             'missing_engine_evidence')
        records_path = relative(metadata.get('records_path'))
        records, records_sha = dog_pinned(metadata, records_path, MAX_CONTRACT)
        need(isinstance(records, list) and records_sha == metadata.get('input_records_sha256') ==
             runtime.get('records_sha256') and len(records) == runtime.get('candidate_count'),
             'input_records_changed')
        seeds = runtime.get('seeds')
        need(isinstance(seeds, list) and seeds and all(type(s) is int and 0 <= s < 10000
             for s in seeds) and len(set(seeds)) == len(seeds) and
             runtime.get('samples_per_seed') == 1 and
             runtime.get('expected_models') == len(records) * len(seeds), 'invalid_seed_plan')
        candidates, chain_map = {}, {}
        for record in records:
            need(isinstance(record, dict), 'invalid_input_records')
            cid = record.get('candidate_id')
            model_key(cid, 0, 0)
            shape = SOURCE_BOLTZ_CAMPAIGNS[metadata['schema']]
            # TACI's name is a source label, while candidate_id/original_id are
            # the frozen model identities. DOG additionally binds its id field.
            need((shape[1] is None or record.get(shape[1]) == cid) and
                 record.get('original_id') == cid and
                 cid not in candidates, 'invalid_input_records')
            chains = record.get('chains')
            need(isinstance(chains, list) and len(chains) == len(shape[0]) and
                 [c.get('id') for c in chains] == list(shape[0]), 'invalid_input_records')
            verified = {}
            for chain in chains:
                seq, digest = chain.get('sequence'), chain.get('sequence_sha256')
                need(isinstance(seq, str) and seq and isinstance(digest, str) and
                     hash_pattern.fullmatch(digest) and
                     hashlib.sha256(seq.encode('ascii')).hexdigest() == digest and
                     chain.get('length') == len(seq) and isinstance(chain.get('role'), str),
                     'input_records_changed')
                verified[chain['id']] = dict(length=len(seq), role=chain['role'],
                                             sequence_sha256=digest)
            chain_map[cid] = verified
            source = record.get('source', {})
            candidates[cid] = dict(candidate_id=cid, record_id=cid,
                source_file=source.get('file', source.get('workbook')),
                source_sheet=source.get('sheet'), source_row=source.get('row'),
                chains=[dict(chain_id=k, role=v['role'], sequence_sha256=v['sequence_sha256'])
                        for k,v in verified.items()])
        need(list(candidates) == metadata.get('original_ordered_candidate_ids'),
             'input_records_changed')
        chunks, chunks_sha = dog_pinned(metadata, 'runtime/b2/chunks.public.json')
        # The pinned schedule is authoritative: a gate can deliberately sample
        # non-adjacent candidates. Validate its exact partition and safe paths,
        # then bind each actual group seal to that schedule below.
        need(isinstance(chunks, list) and 0 < len(chunks) <= len(candidates) and
             type(runtime.get('expected_groups')) is int and
             runtime['expected_groups'] == len(chunks)*len(seeds),
             'expected_model_set_changed')
        scheduled, chunk_ids = set(), set()
        for chunk in chunks:
            need(isinstance(chunk, dict) and set(chunk) ==
                 {'chunk_id', 'ordered_input_ids', 'yaml_directory'},
                 'expected_model_set_changed')
            cid, members = chunk['chunk_id'], chunk['ordered_input_ids']
            need(isinstance(cid, str) and re.fullmatch(r'chunk[0-9]{3,8}', cid) and
                 cid not in chunk_ids and
                 chunk['yaml_directory'] == 'runtime/b2/yaml/' + cid and
                 isinstance(members, list) and 0 < len(members) <= len(candidates) and
                 all(isinstance(member, str) and member in candidates for member in members),
                 'expected_model_set_changed')
            need(len(set(members)) == len(members) and not scheduled.intersection(members),
                 'expected_model_set_changed')
            chunk_ids.add(cid)
            scheduled.update(members)
        need(scheduled == set(candidates), 'expected_model_set_changed')
        paths = {'output/gpu_v1/boltz2/' + ch['chunk_id'] + '/seed%02d'%seed +
                 '/whole_chunk_seed_verified.json': (ch['chunk_id'], seed, ch['ordered_input_ids'])
                 for ch in chunks for seed in seeds}
        inputs = dict(schema_version=1, identity_sha256=identity_sha,
            bindings=dict(records_sha256=records_sha),
            source_paths=dict(records_sha256=records_path),
            sampling_plan=dict(seeds=seeds, samples=[0]), candidates=list(candidates.values()))
        context = dict(identity_sha=identity_sha, runtime=runtime, runtime_sha=runtime_sha,
            records_sha=records_sha, chunks_sha=chunks_sha, candidates=candidates,
            chain_map=chain_map, paths=paths, inputs=inputs)
        if PERSISTENT:
            DOG_SESSION_CONTEXT = context
        return context
    finally:
        SESSION_CAPTURING = False

def inspect_dog_campaign(metadata, identity_sha):
    global task_inputs, candidate_inventory
    context = dog_context(metadata, identity_sha)
    runtime, runtime_sha = context['runtime'], context['runtime_sha']
    # Legacy snapshot callers must use the incremental public-reader fallback
    # for large campaigns instead of serializing every native artifact at once.
    need(MODE != 'snapshot' or runtime['expected_models'] <= 3200, 'candidate_read_budget')
    task_inputs = context['inputs']
    input_binding.update(runtime_sha256=runtime_sha, records_sha256=context['records_sha'])
    # Freeze phase metadata for a persistent read round, including absent terminal
    # receipts. An actual completion/restart requires a new read round.
    global SESSION_CAPTURING
    SESSION_CAPTURING = PERSISTENT
    try:
        phase = dog_phase_state(metadata, identity_sha, runtime, runtime_sha, provenance_root,
                                phase_read, phase_file_sha, process_alive)
    finally:
        SESSION_CAPTURING = False
    completed = phase['completed']
    declared = None
    if completed is not None:
        declared = {}
        need(isinstance(completed.get('closed_groups'), list), 'completion_groups_missing')
        for group in completed['closed_groups']:
            need(isinstance(group, dict), 'completion_groups_invalid')
            path = relative(group.get('run')) + '/whole_chunk_seed_verified.json'
            need(path not in declared and path in context['paths'], 'completion_groups_changed')
            declared[path] = group.get('sha256')
        need(set(declared) == set(context['paths']), 'completion_groups_changed')
        input_binding['completion_sha256'] = phase['completion_sha256']
    paths = sorted(SELECTED) if MODE == 'page' else list(context['paths'])
    if MODE == 'progress':
        cursor = PROGRESS_CURSOR if PROGRESS_CURSOR is not None else 0
        need(type(cursor) is int and 0 <= cursor < len(paths), 'invalid_read_session')
        end = min(cursor + 32, len(paths))
        candidate_inventory = dict(cursor=cursor, next_cursor=end if end < len(paths) else None,
                                   candidate_count=len(paths))
        paths = paths[cursor:end]
    seals = {}
    consumed = 0
    import time
    read_started = time.monotonic()
    def bounded_read(path, limit=MAX_SCORE):
        nonlocal consumed
        consumed += safe(path).stat().st_size
        need(consumed <= 128 * 1024 * 1024 and time.monotonic() - read_started < 90,
             'candidate_read_budget')
        return read(path, limit)
    for path in paths:
        need(path in context['paths'], 'unexpected_model_identity')
        if safe(path, False) is None:
            need(declared is None and MODE != 'page', 'completion_groups_changed')
            continue
        seal, digest = bounded_read(path)
        chunk, seed, cids = context['paths'][path]
        need(isinstance(seal, dict) and seal.get('status') == 'verified' and
             seal.get('formal_models') is True and seal.get('contract_sha256') == runtime_sha and
             seal.get('worker_sha256') in phase['allowed_workers'] and
             type(seal.get('seed')) is int and seal['seed'] == seed and
             seal.get('record_count') == len(cids) and
             isinstance(seal.get('actual_ordered_record_ids'), list) and
             len(seal['actual_ordered_record_ids']) == len(cids) and
             all(isinstance(cid, str) for cid in seal['actual_ordered_record_ids']) and
             set(seal['actual_ordered_record_ids']) == set(cids) and
             isinstance(seal.get('native_models'), list) and
             len(seal['native_models']) == len(cids), 'invalid_model_seal')
        need((declared is None or declared[path] == digest) and
             (MODE != 'page' or SELECTED[path] == digest), 'sealed_group_changed')
        seals[path] = digest
        groups.append(dict(path=path, sha256=digest, model_count=len(cids)))
        selected = MODE != 'progress'
        if selected:
            add_file(path, 'report', expected=digest)
        actual_ids = []
        for position, item in enumerate(seal['native_models']):
            need(isinstance(item, dict), 'invalid_model_seal')
            cid = item.get('candidate_id')
            need(cid in cids and type(item.get('seed')) is int and item['seed'] == seed and
                 type(item.get('sample')) is int and item['sample'] == 0 and
                 item.get('original_candidate_id') == cid and item.get('source_id') == cid and
                 type(item.get('record_position_in_native_manifest')) is int and
                 item['record_position_in_native_manifest'] == position and
                 item.get('actual_chain_verification') == context['chain_map'][cid],
                 'candidate_mapping_changed')
            actual_ids.append(cid)
            key = model_key(cid, seed, 0)
            model(key)
            if not selected:
                continue
            structure = relative(item.get('cif_path'))
            scores = relative(item.get('confidence_path'))
            run_prefix = path.rsplit('/', 1)[0] + '/'
            need(structure.startswith(run_prefix) and scores.startswith(run_prefix),
                 'invalid_model_seal')
            need(all(isinstance(item.get(k), str) and hash_pattern.fullmatch(item[k])
                     for k in ('cif_sha256', 'confidence_sha256')), 'invalid_source_hash')
            add_file(structure, 'structure', key, item.get('cif_sha256'))
            score, score_sha = bounded_read(scores)
            need(score_sha == item.get('confidence_sha256'), 'sealed_score_changed')
            add_file(scores, 'score', key, score_sha)
            score_row(key, cid, score, seed, 0)
            for array in item.get('native_NPZ', {}).values():
                need(isinstance(array, dict) and isinstance(array.get('sha256'), str) and
                     hash_pattern.fullmatch(array['sha256']), 'invalid_score_array')
                array_path = array.get('path')
                if isinstance(array_path, str) and array_path.startswith(provenance_root + '/'):
                    array_path = array_path[len(provenance_root)+1:]
                array_path = relative(array_path)
                need(array_path.startswith(run_prefix) and array_path.endswith('.npz'),
                     'invalid_score_array')
                add_file(array_path, 'score', key, array.get('sha256'))
        need(actual_ids == seal['actual_ordered_record_ids'], 'unexpected_model_identity')
    if declared is not None and MODE == 'snapshot':
        need(declared == seals and len(models) == runtime['expected_models'],
             'completion_model_set_changed')
    return phase['status'], runtime['expected_models'], seals

def batch_phase_names(directory):
    if directory is None:
        return ()
    names = []
    with os.scandir(directory) as entries:
        for number, entry in enumerate(entries):
            if number >= 128:
                raise ValueError('phase_scan_limit')
            if entry.is_dir(follow_symlinks=False) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', entry.name):
                names.append(entry.name)
    return tuple(sorted(names))

def batch_layout(metadata, contract_sha, read_document, phases):
    output_root, audit_root = source_batch_roots(metadata)
    implicit = 'active_phase' not in metadata
    native = []
    choices = []
    for phase in phases:
        base = 'audit/' + phase
        launch = read_document(base + '/launch.public.json')
        if launch is None or not isinstance(launch[0], dict) or 'plan_sha256' not in launch[0]:
            if implicit and batch_owned_run(base, launch, contract_sha, read_document):
                native.append(phase)
            continue
        plan_read = read_document(base + '/plan.public.json')
        if plan_read is None:
            raise ValueError('phase_binding_changed')
        plan, digest = plan_read
        if not {'adopted_groups', 'remaining_groups'} <= set(plan):
            continue
        if (launch[0].get('passed') is not True or launch[0]['plan_sha256'] != digest
                or plan.get('contract_sha256') != contract_sha or plan.get('phase') != phase
                or type(launch[0].get('utc')) not in (int, float)):
            raise ValueError('phase_binding_changed')
        choices.append((launch[0]['utc'], phase, plan, digest))
    if choices:
        choices.sort(key=lambda x: (x[0], x[1]))
        if len(choices) > 1 and choices[-1][0] == choices[-2][0]:
            raise ValueError('phase_binding_changed')
        resume = choices[-1][1:]
        return output_root, 'audit/' + resume[0], resume
    if native:
        if len(native) != 1 or batch_owned_run('audit', read_document('audit/launch.public.json'),
                                               contract_sha, read_document):
            raise ValueError('ambiguous_batch_phase')
        output_root, audit_root = 'output/' + native[0], 'audit/' + native[0]
    return output_root, audit_root, None

def batch_owned_run(base, launch, contract_sha, read_document):
    # Only an immutable record belonging to this task can select a directory.
    for filename in ('launch', 'started', 'completed'):
        record = launch if filename == 'launch' else read_document(base + '/' + filename + '.public.json')
        if record is not None and isinstance(record[0], dict) and 'contract_sha256' in record[0]:
            return record[0]['contract_sha256'] == contract_sha
    return False

def batch_record_matches(value, contract_sha, resume):
    return (isinstance(value, dict) and value.get('contract_sha256', contract_sha) == contract_sha
            and ('plan_sha256' not in value or resume is not None and value['plan_sha256'] == resume[2]))

def batch_run_owner(base, contract_sha, resume, read_document):
    for name in ('started', 'launch'):
        receipt = read_document(base + '/' + name + '.public.json')
        if receipt and batch_record_matches(receipt[0], contract_sha, resume):
            if 'contract_sha256' in receipt[0] or 'plan_sha256' in receipt[0]:
                return receipt[0]
    return None

def batch_failure(base, contract_sha, resume, read_document):
    record = read_document(base + '/failed.public.json')
    if record and batch_record_matches(record[0], contract_sha, resume) and record[0].get('passed') is False:
        if 'contract_sha256' in record[0] or batch_run_owner(base, contract_sha, resume, read_document):
            return record[0]
    return None

def batch_resume_paths(plan, phase, original, samples):
    expected = {(c, s): ids for c, s, ids in original.values()}
    paths, pins, seen = {}, {}, set()
    adopted, remaining = plan.get('adopted_groups'), plan.get('remaining_groups')
    if not isinstance(adopted, list) or not isinstance(remaining, list):
        raise ValueError('phase_binding_changed')
    for group in adopted:
        pair = (group.get('chunk'), group.get('seed'))
        path, sha = group.get('path'), group.get('sha256')
        if (pair not in expected or pair in seen or not isinstance(path, str)
                or not re.fullmatch(r'output/(?:[A-Za-z0-9_-]{1,80}/)?' +
                    re.escape(pair[0]) + r'/seed%02d/verified.public.json' % pair[1], path)
                or not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha)
                or group.get('models') != len(expected[pair])*len(samples)):
            raise ValueError('phase_binding_changed')
        seen.add(pair); paths[path] = (*pair, expected[pair]); pins[path] = sha
    for item in remaining:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError('phase_binding_changed')
        pair = tuple(item)
        if pair not in expected or pair in seen:
            raise ValueError('phase_binding_changed')
        seen.add(pair)
        path = 'output/' + phase + '/' + pair[0] + '/seed%02d/verified.public.json'%pair[1]
        paths[path] = (*pair, expected[pair])
    if seen != set(expected) or plan.get('expected_models') != sum(
            len(ids)*len(samples) for ids in expected.values()):
        raise ValueError('phase_binding_changed')
    return paths, pins
BATCH_CONTEXT = None

def sealed_batch_phases():
    # The progress writer atomically replaces files in this directory. Only the
    # set of phase directories and the immutable records select the result run.
    return batch_phase_names(safe('audit', False, watch=False))

def batch_context(metadata, identity_sha):
    global BATCH_CONTEXT, SESSION_CAPTURING
    if PERSISTENT and BATCH_CONTEXT is not None:
        need(BATCH_CONTEXT['identity_sha'] == identity_sha, 'task_source_changed')
        return BATCH_CONTEXT
    SESSION_CAPTURING = PERSISTENT
    try:
        need(source_identity_engine(metadata, provenance_root, dog_document) == requested_engine,
             'engine_mismatch')
        phases = sealed_batch_phases()
        output_root, audit_root, resume = batch_layout(metadata, identity_sha, phase_read, phases)
        records_path, chunks_path = 'input/records.private.json', 'input/chunks.public.json'
        records, records_sha = dog_pinned(metadata, records_path)
        chunks, chunks_sha = dog_pinned(metadata, chunks_path)
        identity = metadata['identity']
        need(identity.get('task_root', provenance_root) == provenance_root, 'task_root_mismatch')
        if 'input/identity.public.json' in metadata['files']:
            pinned, unused = dog_pinned(metadata, 'input/identity.public.json')
            need(pinned == identity, 'input_records_changed')
        seeds, samples = identity.get('seeds'), identity.get('samples')
        for values in (seeds, samples):
            need(isinstance(values, list) and 0 < len(values) <= 10000 and
                 all(type(x) is int and 0 <= x <= 10**12 for x in values) and
                 len(set(values)) == len(values), 'invalid_seed_plan')
        need(isinstance(records, list) and 0 < len(records) <= MAX_FILES and
             identity.get('candidate_count') == len(records) and
             identity.get('expected_models') == len(records)*len(seeds)*len(samples) <= MAX_FILES,
             'invalid_expected_models')
        candidates, chain_map, record_map = {}, {}, {}
        for record in records:
            need(isinstance(record, dict), 'invalid_input_records')
            rid = record.get('id', record.get('candidate_id'))
            cid = record.get('original_id', record.get('original_candidate_id', rid))
            model_key(rid, 0, 0); model_key(cid, 0, 0)
            need(rid not in record_map and cid not in candidates, 'candidate_mapping_changed')
            record_map[rid] = cid
            chains = record.get('chains')
            need(isinstance(chains, list) and 0 < len(chains) <= 256, 'invalid_input_records')
            verified = {}
            for chain in chains:
                need(isinstance(chain, dict), 'invalid_input_records')
                name, seq = chain.get('id'), chain.get('sequence')
                digest = chain.get('sequence_sha256')
                need(isinstance(name, str) and 0 < len(name) <= 64 and name not in verified and
                     isinstance(seq, str) and seq and chain.get('length') == len(seq) and
                     hashlib.sha256(seq.encode('ascii')).hexdigest() == digest,
                     'input_records_changed')
                verified[name] = dict(length=len(seq), role=chain.get('role'),
                                      sequence_sha256=digest)
            chain_map[rid] = verified
            source = record.get('source', {})
            candidates[cid] = dict(candidate_id=cid, record_id=rid,
                source_file=source.get('file', source.get('workbook')),
                source_sheet=source.get('sheet'), source_row=source.get('row'),
                chains=[dict(chain_id=k, role=v['role'], sequence_sha256=v['sequence_sha256'])
                        for k,v in verified.items()])
        need(isinstance(chunks, list) and 0 < len(chunks) <= len(records),
             'expected_model_set_changed')
        seen, chunk_names, paths = set(), set(), {}
        for chunk in chunks:
            need(isinstance(chunk, dict), 'expected_model_set_changed')
            name, ids = chunk.get('chunk_id'), chunk.get('ids', chunk.get('ordered_input_ids'))
            need(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', name) and
                 name not in chunk_names and isinstance(ids, list) and ids and
                 all(isinstance(x, str) and x in record_map for x in ids) and
                 len(set(ids)) == len(ids) and not seen.intersection(ids),
                 'expected_model_set_changed')
            seen.update(ids); chunk_names.add(name)
            for seed in seeds:
                paths[output_root + '/' + name + '/seed%02d/verified.public.json'%seed] = (
                    name, seed, ids)
        need(seen == set(record_map), 'expected_model_set_changed')
        if 'expected_groups' in identity:
            count = identity['expected_groups']
            need(type(count) is int and count == len(paths), 'batch_group_count_mismatch')
        adopted = {}
        bindings = dict(records_sha256=records_sha, chunks_sha256=chunks_sha)
        source_paths = dict(records_sha256=records_path, chunks_sha256=chunks_path)
        if resume is not None:
            phase, plan, plan_sha = resume
            paths, adopted = batch_resume_paths(plan, phase, paths, samples)
            bindings['phase_sha256'] = plan_sha
            source_paths['phase_sha256'] = audit_root + '/plan.public.json'
        completed = phase_read(audit_root + '/completed.public.json')
        finished = phase_read(audit_root + '/finished.public.json')
        declared, state = None, 'incomplete'
        if completed is not None:
            terminal, terminal_sha = completed
            need(isinstance(terminal, dict) and terminal.get('passed') is True and
                 terminal.get('contract_sha256') == identity_sha and
                 terminal.get('formal_models') == identity['expected_models'] and
                 terminal.get('closed_groups') == len(paths) and
                 ((resume is None and terminal.get('expected_models') == identity['expected_models']
                   and terminal.get('seeds') == seeds and terminal.get('samples') == samples)
                  or (resume is not None and terminal.get('plan_sha256') == plan_sha)) and
                 isinstance(terminal.get('groups'), list),
                 'terminal_binding_changed')
            declared = {}
            for group in terminal['groups']:
                need(isinstance(group, dict) and group.get('path') in paths and
                     group['path'] not in declared and isinstance(group.get('sha256'), str) and
                     hash_pattern.fullmatch(group['sha256']), 'completion_groups_changed')
                chunk, seed, ids = paths[group['path']]
                need(group.get('chunk') == chunk and group.get('seed') == seed and
                     group.get('models') == len(ids)*len(samples), 'completion_groups_changed')
                declared[group['path']] = group['sha256']
            need(set(declared) == set(paths), 'completion_groups_changed')
            need(all(declared.get(path) == sha for path, sha in adopted.items()),
                 'completion_groups_changed')
            bindings['completion_sha256'] = terminal_sha
            source_paths['completion_sha256'] = audit_root + '/completed.public.json'
            if finished is not None:
                end, unused = finished
                need(isinstance(end, dict) and end.get('passed') is True and
                     type(end.get('exit_code')) is int and end['exit_code'] == 0 and
                     end.get('completed_sha256') == terminal_sha, 'terminal_binding_changed')
                state = 'completed'
        elif finished is not None:
            end, unused = finished
            need(isinstance(end, dict) and end.get('passed') is False and
                 type(end.get('exit_code')) is int and end['exit_code'] != 0,
                 'terminal_binding_changed')
            state = 'failed'
        elif batch_failure(audit_root, identity_sha, resume, phase_read):
            state = 'failed'
        inputs = dict(schema_version=1, identity_sha256=identity_sha,
            bindings=bindings, source_paths=source_paths,
            sampling_plan=dict(seeds=seeds, samples=samples), candidates=list(candidates.values()))
        context = dict(identity_sha=identity_sha, inputs=inputs, paths=paths, declared=declared,
                       state=state, expected=identity['expected_models'], chain_map=chain_map,
                       record_map=record_map, samples=samples, adopted=adopted, phases=phases)
        if PERSISTENT: BATCH_CONTEXT = context
        return context
    finally:
        SESSION_CAPTURING = False

def inspect_sealed_batch(metadata, identity_sha):
    global task_inputs, candidate_inventory
    context = batch_context(metadata, identity_sha)
    need(MODE != 'snapshot' or context['expected'] <= 3200, 'candidate_read_budget')
    task_inputs = context['inputs']
    input_binding.update(task_inputs['bindings'])
    paths = sorted(SELECTED) if MODE == 'page' else list(context['paths'])
    score_inventory = IN_PROCESS and MODE == 'progress'
    if MODE == 'progress':
        cursor = PROGRESS_CURSOR if PROGRESS_CURSOR is not None else 0
        need(type(cursor) is int and 0 <= cursor < len(paths), 'invalid_read_session')
        end = min(cursor + 32, len(paths))
        candidate_inventory = dict(cursor=cursor, next_cursor=end if end<len(paths) else None,
                                   candidate_count=len(paths))
        if score_inventory:
            candidate_inventory['score_stamps'] = {}
        paths = paths[cursor:end]
    seals = {}
    consumed = 0
    import time
    started = time.monotonic()
    def bounded_read(path, limit):
        nonlocal consumed
        consumed += safe(path).stat().st_size
        need(consumed <= 128 * 1024**2 and time.monotonic() - started < 90,
             'candidate_read_budget')
        return read(path, limit)
    for path in paths:
        need(path in context['paths'], 'unexpected_model_identity')
        seal_path = safe(path, False)
        if seal_path is None:
            need(context['declared'] is None and path not in context['adopted'] and MODE != 'page',
                 'completion_groups_changed')
            continue
        if score_inventory:
            SESSION_WATCHED[path] = session_signature(seal_path)
        seal, digest = bounded_read(path, MAX_CONTRACT)
        chunk, seed, ids = context['paths'][path]
        need(isinstance(seal, dict) and seal.get('passed') is True and
             type(seal.get('native_exit_code')) is int and seal['native_exit_code'] == 0 and
             seal.get('contract_sha256') == identity_sha and seal.get('chunk') == chunk and
             type(seal.get('seed')) is int and seal['seed'] == seed and
             isinstance(seal.get('models'), list) and isinstance(seal.get('files'), list),
             'invalid_model_seal')
        need((context['declared'] is None or context['declared'][path] == digest) and
             (path not in context['adopted'] or context['adopted'][path] == digest) and
             (MODE != 'page' or SELECTED[path] == digest), 'sealed_group_changed')
        run = path.rsplit('/', 1)[0] + '/'
        facts = {}
        for fact in seal['files']:
            need(isinstance(fact, dict), 'invalid_model_seal')
            name = relative(fact.get('path'))
            need(name.startswith(run) and name not in facts and type(fact.get('bytes')) is int and
                 fact['bytes'] >= 0 and isinstance(fact.get('sha256'), str) and
                 hash_pattern.fullmatch(fact['sha256']), 'invalid_source_hash')
            facts[name] = fact
        seen = set()
        selected = MODE != 'progress' or score_inventory
        terminal_path = run + 'CLI_terminal.public.json'
        terminal_missing = terminal_path not in facts
        if terminal_missing:
            # A sealed native-success result can be finalized after a pause,
            # before an OS exit receipt was written. Viewing is independent
            # of process completion; never invent an exit code or accept an
            # unbound receipt that is actually present.
            need(safe(terminal_path, False) is None, 'terminal_binding_changed')
        elif selected:
            terminal, terminal_sha = read(terminal_path)
            need(terminal_sha == facts[terminal_path]['sha256'] and
                 type(terminal.get('exit_code')) is int and terminal['exit_code'] == 0,
                 'terminal_binding_changed')
        if selected:
            add_file(path, 'report', expected=digest)
        for item in seal['models']:
            need(isinstance(item, dict), 'invalid_model_seal')
            rid, sample = item.get('candidate_id'), item.get('sample')
            need(rid in ids and type(item.get('seed')) is int and item['seed'] == seed and
                 type(sample) is int and sample in context['samples'] and
                 (rid,sample) not in seen, 'unexpected_model_identity')
            seen.add((rid,sample))
            need(item.get('actual_chains') == context['chain_map'][rid],
                 'candidate_mapping_changed')
            cid = context['record_map'][rid]
            key = model_key(cid, seed, sample); model(key)
            if not selected: continue
            structure, score_path = relative(item.get('cif_path')), relative(item.get('score_path'))
            for name, kind in ((structure,'structure'),(score_path,'score')):
                need(name in facts, 'model_file_missing')
                info = add_file(name, kind, key, facts[name]['sha256'])
                need(info.st_size == facts[name]['bytes'], 'model_file_missing')
            if score_inventory:
                need(info.st_size <= MAX_SCORE, 'metadata_too_large')
                candidate_inventory['score_stamps'][score_path] = [info.st_size, info.st_mtime_ns, info.st_ctime_ns]
                score_row(key, cid, {}, seed, sample)
                continue
            score, score_sha = bounded_read(score_path, MAX_SCORE)
            need(score_sha == facts[score_path]['sha256'], 'sealed_score_changed')
            score_row(key, cid, score, seed, sample)
        need(seen == {(rid,sample) for rid in ids for sample in context['samples']},
             'completion_model_set_changed')
        seals[path] = digest
        group = dict(path=path, sha256=digest, model_count=len(seen))
        if terminal_missing:
            group['terminal_receipt_missing'] = True
        groups.append(group)
    return context['state'], context['expected'], seals

PER_MODEL_CONTEXT = None

def per_model_context(metadata, identity_sha):
    global PER_MODEL_CONTEXT, SESSION_CAPTURING
    if PERSISTENT and PER_MODEL_CONTEXT is not None:
        need(PER_MODEL_CONTEXT['identity_sha'] == identity_sha, 'task_identity_changed')
        return PER_MODEL_CONTEXT
    SESSION_CAPTURING = PERSISTENT
    try:
        need(metadata.get('root', metadata.get('server_root')) == provenance_root,
             'task_root_mismatch')
        manifest, manifest_sha = read('manifest.public.json', MAX_CONTRACT)
        pins = manifest.get('files')
        need(isinstance(pins, dict), 'invalid_source_hash')
        def pin(path):
            value = pins.get(path)
            return value.get('sha256') if isinstance(value, dict) else value
        need(pin('contract.public.json') == identity_sha, 'task_identity_changed')
        record_path = 'input/records.private.json'
        records, records_sha = read(record_path, MAX_CONTRACT)
        need(records_sha == pin(record_path) and isinstance(records, list) and
             0 < len(records) == metadata.get('candidates') <= MAX_FILES, 'input_records_changed')
        seeds, samples = metadata.get('seeds'), metadata.get('samples')
        for values in (seeds, samples):
            need(isinstance(values, list) and values and len(set(values)) == len(values) and
                 all(type(x) is int and 0 <= x <= 10**12 for x in values), 'invalid_seed_plan')
        expected = len(records) * len(seeds) * len(samples)
        need(expected == metadata.get('models') and expected <= MAX_FILES,
             'invalid_expected_models')
        jobs = set()
        for batch in metadata['groups']:
            need(isinstance(batch, dict) and isinstance(batch.get('jobs'), list),
                 'invalid_seed_plan')
            for pair in batch['jobs']:
                need(isinstance(pair, list) and len(pair) == 2 and
                     all(type(x) is int for x in pair),
                     'invalid_seed_plan')
                key = tuple(pair)
                need(key not in jobs and 0 <= pair[0] < len(records) and pair[1] in seeds,
                     'invalid_seed_plan')
                jobs.add(key)
        need(jobs == {(i,s) for i in range(len(records)) for s in seeds}, 'invalid_seed_plan')
        candidates, record_map = {}, {}
        for record in records:
            rid = record.get('record_id', record.get('id'))
            cid = record.get('original_id', rid)
            model_key(rid,0,0); model_key(cid,0,0)
            need(rid not in record_map and cid not in candidates, 'candidate_mapping_changed')
            proteins = record.get('proteins', record.get('chains', record.get('entities')))
            need(isinstance(proteins, list) and proteins, 'invalid_input_records')
            chains = []
            for protein in proteins:
                seq = protein.get('sequence')
                sha = protein.get('sha256', protein.get('sequence_sha256'))
                name = protein.get('id', protein.get('chain_id'))
                need(isinstance(name,str) and name and isinstance(seq,str) and seq and
                     hashlib.sha256(seq.encode('ascii')).hexdigest() == sha and
                     protein.get('length',len(seq)) == len(seq), 'input_records_changed')
                chains.append(dict(chain_id=name, role=protein.get('role'), sequence_sha256=sha))
            need(len({c['chain_id'] for c in chains}) == len(chains), 'input_records_changed')
            record_map[rid] = cid
            candidates[cid] = dict(candidate_id=cid,record_id=rid,chains=chains,
                source_sheet=record.get('sheet'),source_row=record.get('row'))
        inputs = dict(schema_version=1,identity_sha256=identity_sha,
            bindings=dict(records_sha256=records_sha,artifact_manifest_sha256=manifest_sha),
            source_paths=dict(records_sha256=record_path,artifact_manifest_sha256='manifest.public.json'),
            sampling_plan=dict(seeds=seeds,samples=samples),candidates=list(candidates.values()))
    finally:
        SESSION_CAPTURING = False
    # Freeze only the inventory observed in this read round. Growing output is
    # included on the next refresh, not allowed to change pagination mid-read.
    receipts = {}; identities = set(); started = __import__('time').monotonic(); entries = 0
    output = safe('output', False)
    if output is not None:
        for folder, dirs, names in os.walk(output, followlinks=False):
            need(__import__('time').monotonic()-started < 90, 'candidate_read_budget')
            rel = Path(folder).relative_to(root).as_posix()
            need(len(Path(rel).parts) <= 20, 'scan_entry_limit')
            for name in dirs: safe(rel+'/'+name)
            entries += len(dirs)+len(names)
            need(entries <= MAX_FILE_RECORDS, 'scan_entry_limit')
            for name in names:
                if not (name.endswith('.verified.public.json') or name == 'verified.public.json'):
                    continue
                path = rel+'/'+name; value, digest = read(path, MAX_SCORE)
                # Only per-model receipts belong to this adapter; batch records
                # remain the responsibility of the batch reader.
                if not isinstance(value,dict) or 'record_id' not in value: continue
                rid, seed, sample = value.get('record_id'),value.get('seed'),value.get('sample')
                need(value.get('passed') is True and
                     value.get('contract_sha256') == identity_sha and
                     result_engine(value.get('engine')) == requested_engine,
                     'sealed_group_changed')
                need(rid in record_map and type(seed) is int and seed in seeds and
                     type(sample) is int and sample in samples, 'unexpected_model_identity')
                key = (rid,seed,sample)
                need(key not in identities, 'duplicate_file_identity'); identities.add(key)
                receipts[path] = (value,digest,session_signature(safe(path)))
    state = 'incomplete'
    finished = optional('audit/campaign/finished.public.json')
    if isinstance(finished,dict) and finished.get('passed') is False: state='failed'
    if isinstance(finished,dict) and finished.get('passed') is True:
        completed, completed_sha = read('audit/campaign/completed.public.json', MAX_CONTRACT)
        need(type(finished.get('exit_code')) is int and finished['exit_code'] == 0 and
             finished.get('completed_sha256') == completed_sha and
             completed.get('passed') is True and
             completed.get('contract_sha256') == identity_sha and
             completed.get('manifest_sha256') == manifest_sha and
             completed.get('models') == expected == len(identities), 'completion_model_set_changed')
        state = 'completed'
    context=dict(identity_sha=identity_sha,inputs=inputs,receipts=receipts,
                 records=record_map,expected=expected,state=state)
    if PERSISTENT: PER_MODEL_CONTEXT=context
    return context

def inspect_per_model(metadata, identity_sha):
    global task_inputs
    context=per_model_context(metadata,identity_sha)
    task_inputs=context['inputs']; input_binding.update(task_inputs['bindings'])
    paths=list(SELECTED) if MODE == 'page' else list(context['receipts'])
    seals={}
    for path in paths:
        need(path in context['receipts'], 'sealed_group_changed')
        value,digest,signature=context['receipts'][path]
        need(session_signature(safe(path)) == signature and
             (MODE != 'page' or SELECTED[path] == digest), 'sealed_group_changed')
        rid=value['record_id']; cid=context['records'][rid]
        key=model_key(cid,value['seed'],value['sample']); model(key)
        seals[path]=digest; groups.append(dict(path=path,sha256=digest,model_count=1))
        if MODE == 'progress':continue
        facts={}
        for fact in value.get('files',[]):
            name=relative(fact.get('path'))
            need(name not in facts and isinstance(fact.get('sha256'),str) and
                 hash_pattern.fullmatch(fact['sha256']) and type(fact.get('bytes')) is int,
                 'invalid_source_hash')
            facts[name]=fact
        structure=relative(value.get('cif',value.get('cif_path',value.get('structure_file'))))
        score_path=result_score_path(requested_engine,structure,facts,
                                     value.get('score_path',value.get('scores_file')))
        for name,kind in [(structure,'structure'),(score_path,'score')]:
            need(name in facts and safe(name).stat().st_size == facts[name]['bytes'],
                 'model_file_missing')
            add_file(name,kind,key,facts[name]['sha256'])
        score,sha=read(score_path,MAX_SCORE)
        need(sha==facts[score_path]['sha256'], 'sealed_score_changed')
        if 'iptm' in value:
            need(value['iptm']==score.get('iptm'), 'sealed_score_changed')
        for label,expected_value in [('record_id',rid),('seed',value['seed']),
                                     ('sample',value['sample'])]:
            need(label not in score or score[label]==expected_value, 'unexpected_model_identity')
        add_file(path,'report',key,digest)
        score_row(key,cid,result_scores(requested_engine,score),value['seed'],value['sample'])
    return context['state'],context['expected'],seals


FOLDER_CONTEXT = None

def folder_inputs(meta, identity_sha):
    record_path = 'input/records.private.json'
    records, digest = read(record_path, MAX_CONTRACT)
    need(isinstance(meta.get('files'), dict) and meta['files'].get(record_path) == digest
         and isinstance(records, list) and 0 < len(records) == meta.get('candidates'),
         'input_records_changed')
    seeds, samples = meta.get('seeds'), meta.get('samples')
    for values in (seeds, samples):
        need(isinstance(values, list) and values and all(type(n) is int and 0 <= n <= 10**12
             for n in values) and len(set(values)) == len(values), 'invalid_seed_plan')
    expected = len(records) * len(seeds) * len(samples)
    need(type(meta.get('models')) is int and expected == meta['models'] <= MAX_FILES,
         'invalid_expected_models')
    candidates = {}
    sequence_pins = {}
    role = meta.get('candidate_role')
    roles = meta.get('chain_roles', {})
    need(isinstance(roles, dict), 'invalid_input_records')
    chain_ids = [key for key, value in roles.items() if role and role == value]
    for record in records:
        need(isinstance(record, dict), 'invalid_input_records')
        rid = record.get('id')
        model_key(rid, 0, 0)
        need('/' not in relative(rid) and not rid.startswith('.') and rid not in candidates,
             'candidate_mapping_changed')
        compact = 'chains' not in record
        proteins = record.get('chains') if not compact else [dict(sequence=record.get('seq'),
            sequence_sha256=record.get('seq_sha'), role=role,
            chain_id=chain_ids[0] if len(chain_ids) == 1 else None)]
        need(isinstance(proteins, list) and proteins, 'invalid_input_records')
        chains = []
        for protein in proteins:
            need(isinstance(protein, dict), 'invalid_input_records')
            sequence, sha = protein.get('sequence'), protein.get('sequence_sha256')
            need(isinstance(sequence, str) and sequence and sequence.isascii() and
                 hashlib.sha256(sequence.encode('ascii')).hexdigest() == sha, 'input_records_changed')
            chains.append(dict(chain_id=protein.get('chain_id'), role=protein.get('role'),
                               sequence_sha256=sha))
        input_row = dict(candidate_id=rid, record_id=rid, chains=chains)
        row = record.get('source_row', record.get('row'))
        if type(row) is int and row > 0:
            input_row['source_row'] = row
        candidates[rid] = input_row
        if compact:
            sequence_pins[rid] = chains[0]['sequence_sha256']
    inputs = dict(schema_version=1, identity_sha256=identity_sha, bindings=dict(records_sha256=digest),
                  source_paths=dict(records_sha256=record_path), sampling_plan=dict(seeds=seeds, samples=samples),
                  candidates=list(candidates.values()))
    return inputs, candidates, sequence_pins, set(seeds), set(samples), expected

def folder_scores_on_disk(engine, candidates):
    output = safe('output', False)
    if output is None:
        return
    for entry in output.iterdir():
        if result_engine(entry.name) != engine:
            continue
        branch = safe('output/' + entry.name)
        if not branch.is_dir():
            continue
        for rid in candidates:
            base = 'output/' + entry.name + '/' + rid
            directory = safe(base, False)
            if directory is None:
                continue
            for entry_slot in directory.iterdir():
                path = base + '/' + entry_slot.name + '/score.json'
                if not model_folder_slot(path, engine):
                    continue
                if safe(base + '/' + entry_slot.name).is_dir() and safe(path, False) is not None:
                    yield path

def folder_context(meta, identity_sha):
    global FOLDER_CONTEXT, SESSION_CAPTURING
    if PERSISTENT and FOLDER_CONTEXT is not None:
        need(FOLDER_CONTEXT[0] == identity_sha, 'task_identity_changed')
        return FOLDER_CONTEXT[1]
    SESSION_CAPTURING = PERSISTENT
    try:
        inputs, records, sequence_pins, seeds, samples, expected = folder_inputs(meta, identity_sha)
        finished = optional('audit/finished.json')
        index = None
        if finished is not None:
            receipt, receipt_sha = read('audit/finished.json')
            index, index_sha = read('audit/source_index.json', MAX_CONTRACT)
            need(isinstance(receipt, dict) and receipt.get('contract_sha256') == identity_sha
                 and receipt.get('passed') is True and type(receipt.get('native_exit')) is int
                 and receipt['native_exit'] == 0 and type(receipt.get('verified')) is int
                 and receipt['verified'] == expected and type(receipt.get('candidates')) is int
                 and receipt['candidates'] == len(records) and isinstance(index, dict)
                 and len(index) == expected and index_sha == receipt.get('index_sha256'),
                 'completion_model_set_changed')
            inputs['bindings']['completion_sha256'] = receipt_sha
    finally:
        SESSION_CAPTURING = False
    # A stateless page only needs its requested slots. A streaming session freezes
    # one inventory for all its pages, including when the writer is still adding slots.
    selected_page = MODE == 'page' and not PERSISTENT
    paths = SELECTED if selected_page else folder_scores_on_disk(requested_engine, records)
    receipts, identities = {}, set()
    for path in paths:
        identity = model_folder_slot(relative(path), requested_engine)
        need(identity is not None and identity[0] in records and identity[1] in seeds
             and identity[2] in samples and identity not in identities, 'unexpected_model_identity')
        identities.add(identity)
        structure = path.rsplit('/', 1)[0] + '/model.cif'
        file = safe(structure, False)
        if file is None and index is None and not selected_page:
            continue
        need(file is not None and file.is_file() and file.stat().st_size > 0, 'model_file_missing')
        digest = file_sha(path, MAX_JSON)
        need(index is None or index.get(path) == digest, 'sealed_score_changed')
        receipts[path] = digest
    if index is not None and not selected_page:
        need(index == receipts, 'completion_model_set_changed')
    context = (inputs, sequence_pins, receipts, expected, 'completed' if index is not None else 'incomplete')
    if PERSISTENT:
        FOLDER_CONTEXT = (identity_sha, context)
    return context

def inspect_model_folders(meta, identity_sha):
    global task_inputs
    task_inputs, sequence_pins, receipts, expected, state = folder_context(meta, identity_sha)
    input_binding.update(task_inputs['bindings'])
    paths = SELECTED if MODE == 'page' else receipts
    for path in paths:
        digest = receipts.get(path)
        need(digest and (MODE != 'page' or digest == SELECTED[path]), 'sealed_group_changed')
        rid, seed, sample = model_folder_slot(path, requested_engine)
        key = model_key(rid, seed, sample)
        model(key)
        groups.append(dict(path=path, sha256=digest, model_count=1))
        if MODE == 'progress':
            continue
        score, actual = read(path, MAX_JSON)
        need(actual == digest and isinstance(score, dict) and score.get('contract_sha256') == identity_sha
             and score.get('id') == rid and type(score.get('seed')) is int and score['seed'] == seed
             and type(score.get('sample')) is int and score['sample'] == sample
             and (rid not in sequence_pins or score.get('seq_sha') == sequence_pins[rid]),
             'unexpected_model_identity')
        pins = score.get('files')
        need(isinstance(pins, dict) and isinstance(pins.get('model.cif'), str)
             and hash_pattern.fullmatch(pins['model.cif']), 'invalid_source_hash')
        structure = path.rsplit('/', 1)[0] + '/model.cif'
        add_file(structure, 'structure', key, pins['model.cif'])
        add_file(path, 'score', key, digest)
        score_row(key, rid, result_scores(requested_engine, score), seed, sample)
    return state, expected, receipts

SESSION_WATCHED = {}
SESSION_DIGESTS = {}
SESSION_JSON = {}
SESSION_CAPTURING = False
SESSION_CANDIDATE_CONTEXT = None
SESSION_MANIFEST_SHA = None

def session_compact_result(result):
    if not PERSISTENT or result.get('task_inputs') is None:
        return
    raw = json.dumps(result['task_inputs'], ensure_ascii=False, sort_keys=True,
                     separators=(',', ':'), allow_nan=False).encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    if SESSION_MANIFEST_SHA is None:
        result['task_inputs_sha256'] = digest
    else:
        need(SESSION_MANIFEST_SHA == digest, 'task_source_changed')
        del result['task_inputs']
        result['task_inputs_ref'] = digest

def session_result_sent(result):
    global SESSION_MANIFEST_SHA
    if PERSISTENT and 'task_inputs_sha256' in result:
        SESSION_MANIFEST_SHA = result['task_inputs_sha256']

def session_signature(path):
    if path is None:
        return None
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)

def session_observe(value, path):
    if PERSISTENT and SESSION_CAPTURING:
        observed = session_signature(path)
        need(value not in SESSION_WATCHED or SESSION_WATCHED[value] == observed,
             'task_source_changed')
        SESSION_WATCHED[value] = observed

def session_verify_path(value):
    need(session_signature(safe(value, False)) == SESSION_WATCHED[value],
         'task_source_changed')

def session_cached_json(value):
    if not PERSISTENT or value not in SESSION_JSON:
        return None
    session_verify_path(value)
    return SESSION_JSON[value]

def session_remember_json(value, payload, digest):
    if PERSISTENT and (SESSION_CAPTURING or value in ('contract.public.json', 'contract.json')):
        path = safe(value)
        observed = session_signature(path)
        need(value not in SESSION_WATCHED or SESSION_WATCHED[value] == observed,
             'task_source_changed')
        SESSION_WATCHED[value] = observed
        SESSION_DIGESTS[value] = digest
        SESSION_JSON[value] = (payload, digest)

def session_verify_sources(final=False):
    if globals().get('BATCH_CONTEXT') is not None:
        need(sealed_batch_phases() == BATCH_CONTEXT['phases'], 'task_source_changed')
    for value in tuple(SESSION_WATCHED):
        session_verify_path(value)
    if final:
        for value, digest in SESSION_DIGESTS.items():
            need(file_sha(value, MAX_CONTRACT) == digest, 'task_source_changed')
        for value in tuple(SESSION_WATCHED):
            session_verify_path(value)
    archive_check = globals().get('session_verify_archive_location')
    if callable(archive_check):
        archive_check()

def session_reset_page(request):
    global MODE, SELECTED, PROGRESS_CURSOR
    global files, models, rows, full_rows, groups, input_binding, sampling_controls
    global scope, task_inputs, candidate_inventory
    global native_controls, native_checked_files, native_checked_bytes
    need(isinstance(request, dict) and set(request) <= {'mode', 'groups', 'progress_cursor'}
         and request.get('mode') in ('progress', 'page', 'finish'), 'invalid_read_session')
    MODE = request['mode']
    SELECTED = request.get('groups', {})
    PROGRESS_CURSOR = request.get('progress_cursor')
    need(isinstance(SELECTED, dict) and len(SELECTED) <= 256 and
         all(isinstance(p, str) and isinstance(h, str) and hash_pattern.fullmatch(h)
             for p, h in SELECTED.items()), 'invalid_read_session')
    need((MODE == 'page' or not SELECTED) and (PROGRESS_CURSOR is None or
         MODE == 'progress' and type(PROGRESS_CURSOR) is int and
         0 <= PROGRESS_CURSOR < MAX_FILES), 'invalid_read_session')
    files, models, rows, full_rows, groups = {}, set(), [], [], []
    input_binding, sampling_controls, scope = {}, {}, {}
    task_inputs, candidate_inventory = None, None
    native_controls, native_checked_files, native_checked_bytes = {}, {}, 0

def run_read_session():
    import signal, time
    started = time.monotonic()
    # SSH channel close delivers EOF; the idle alarm also bounds abandoned clients.
    alarm = getattr(signal, 'alarm', None)
    for _ in range(4096):
        need(time.monotonic() - started < 1800, 'read_session_timeout')
        if alarm is not None:
            alarm(120)
        line = sys.stdin.readline(1024 * 1024 + 1)
        if alarm is not None:
            alarm(0)
        if not line:
            return
        need(line.endswith('\n') and len(line.encode('utf-8')) <= 1024 * 1024,
             'invalid_read_session')
        session_reset_page(json.loads(line))
        if alarm is not None:
            alarm(120)
        session_verify_sources()
        if MODE == 'finish':
            session_verify_sources(final=True)
            print(json.dumps({'session_finished':True}), flush=True)
            return
        try:
            main()
        except ValueError as exc:
            if str(exc) not in ('candidate_read_budget', 'response_size_limit'):
                raise
            print(json.dumps({'error':str(exc)}), flush=True)
        if alarm is not None:
            alarm(0)
    raise ValueError('read_session_limit')
import hashlib, json, math, os, re, stat, sys
from pathlib import Path, PurePosixPath
root = Path(sys.argv[1]) if not IN_PROCESS else Path(INVENTORY_ROOT)
requested_engine = INVENTORY_ENGINE if IN_PROCESS else sys.argv[2]
ARCHIVE_SESSION_LOCATION = None

def session_verify_archive_location():
    if ARCHIVE_SESSION_LOCATION is not None:
        need(archive_location(root, ARCHIVE_SESSION_LOCATION['archive_sha256']) ==
             ARCHIVE_SESSION_LOCATION, 'archive_location_changed')

MAX_JSON = 2 * 1024 * 1024
MAX_COMPLETION = 32 * 1024 * 1024
MAX_CONTRACT = 32 * 1024 * 1024
MAX_SCORE = 128 * 1024 * 1024
MAX_FILES = 100000
MAX_ENTRIES = 500000
METRICS = ('iptm', 'ptm', 'ranking_score', 'confidence_score', 'complex_plddt',
           'mean_plddt', 'mean_plddt_atom', 'plddt', 'complex_iplddt',
           'complex_pde', 'complex_ipde', 'protein_iptm', 'ligand_iptm',
           'plddt_mean', 'plddt_mean_percent')
hash_pattern = re.compile('[0-9a-f]{64}')

def need(value, code):
    if not value:
        raise ValueError(code)

def relative(value):
    need(isinstance(value, str) and value and len(value) <= 4096 and
         not PurePosixPath(value).is_absolute() and '\\' not in value and ':' not in value and
         all(ord(c) >= 32 for c in value) and
         all(p not in ('', '.', '..') for p in value.split('/')), 'unsafe_path')
    return value

def safe(value, required=True, *, watch=True):
    p = root.joinpath(*relative(value).split('/'))
    for part in reversed((p, *p.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if not required:
                if watch:
                    session_observe(value, None)
                return None
            raise ValueError('missing_file')
        need(not stat.S_ISLNK(info.st_mode) and
             not getattr(info, 'st_file_attributes', 0) & 0x400, 'linked_path')
    need(p.resolve() == p.absolute(), 'linked_path')
    if watch:
        session_observe(value, p)
    return p

def read(value, limit=MAX_JSON):
    cached = session_cached_json(value)
    if cached is not None:
        return cached
    p = safe(value)
    before = p.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_size <= limit, 'metadata_too_large')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(p, flags)
    with os.fdopen(fd, 'rb') as handle:
        opened = os.fstat(handle.fileno())
        need((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
             (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns), 'file_changed')
        data = handle.read(limit + 1)
    after = p.lstat()
    need(len(data) <= limit and
         (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
         (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns), 'file_changed')
    payload, digest = json.loads(data.decode('utf-8')), hashlib.sha256(data).hexdigest()
    session_remember_json(value, payload, digest)
    return payload, digest

def optional(value, limit=MAX_JSON):
    if safe(value, False) is None:
        return None
    return read(value, limit)[0]

def file_sha(value, limit=MAX_SCORE):
    p = safe(value)
    before = p.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_size <= limit, 'metadata_too_large')
    h = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(p, flags), 'rb') as handle:
        opened = os.fstat(handle.fileno())
        need((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
             (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns), 'file_changed')
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            h.update(chunk)
    after = p.lstat()
    need((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
         (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns), 'file_changed')
    digest = h.hexdigest()
    if PERSISTENT and SESSION_CAPTURING:
        SESSION_DIGESTS[value] = digest
    return digest

def native_input_files():
    folder = safe('input', False)
    if folder is None:
        return []
    need(folder.is_dir(), 'unsafe_path')
    pending, paths, entries, total = [folder], [], 0, 0
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as items:
            for entry in items:
                entries += 1
                need(entries <= 20000, 'native_input_limit')
                relative_path = Path(entry.path).relative_to(root).as_posix()
                path = safe(relative_path)
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    continue
                need(stat.S_ISREG(info.st_mode), 'non_regular_file')
                need(info.st_size <= 256 * 1024**2, 'native_input_limit')
                total += info.st_size
                need(total <= 1024**3 and len(paths) < 10000, 'native_input_limit')
                paths.append(dict(relative_path=relative_path, size_bytes=info.st_size,
                                  sha256=file_sha(relative_path, 256 * 1024**2)))
    return sorted(paths, key=lambda item: item['relative_path'])

native_controls = {}
native_checked_files = {}
native_checked_bytes = 0

def verified_native_file(path, expected=''):
    global native_checked_bytes
    size = safe(path).lstat().st_size
    native_checked_bytes += size
    need(len(native_checked_files) < 20000 and size <= 256 * 1024**2 and
         native_checked_bytes <= 8 * 1024**3, 'native_input_limit')
    digest = file_sha(path, 256 * 1024**2)
    need(not expected or digest == expected, 'sealed_score_changed')
    native_checked_files[path] = digest
    return digest

def native_control(path):
    if safe(path, False) is None:
        return None
    payload, digest = read(path)
    native_controls[path] = digest
    need(isinstance(payload, dict), 'invalid_task_metadata')
    return payload

def native_parameters(engine, metadata, task_id):
    sources = [metadata]
    job = native_control('job.json')
    if job is not None:
        need(job.get('job_id', job.get('task_id', task_id)) == task_id and
             job.get('remote_job_dir', provenance_root) == provenance_root, 'task_identity_changed')
        sources.append(job)
    filename = 'af3_run_parameters.json' if engine == 'af3' else 'run_parameters.json'
    explicit = native_control(filename)
    if explicit is not None:
        sources.append(explicit)
    values = dict(seed=None, samples=None)
    for source in sources:
        candidates = [source]
        if isinstance(source.get('parameters'), dict):
            candidates.append(source['parameters'])
        for params in candidates:
            for target, aliases in (
                    ('seed', ('seed',) if engine != 'af3' else ()),
                    ('samples', ('diffusion_samples', 'num_diffusion_samples'))):
                for alias in aliases:
                    value = params.get(alias)
                    if value is None:
                        continue
                    need(type(value) is int and
                         (0 <= value <= 10**12 if target == 'seed' else 1 <= value <= 10000),
                         'native_parameter_conflict')
                    need(values[target] in (None, value), 'native_parameter_conflict')
                    values[target] = value
    return values

def process_alive(payload):
    if not isinstance(payload, dict):
        return False
    pid = payload.get('pid', payload.get('worker_pid'))
    ticks = payload.get('start_ticks', payload.get('worker_start_ticks'))
    if type(pid) is not int or pid <= 0 or not isinstance(ticks, (int, str)):
        return False
    try:
        data = Path('/proc/' + str(pid) + '/stat').read_text().rsplit(')', 1)[1].split()
        return data[0] != 'Z' and data[19] == str(ticks)
    except (OSError, IndexError):
        return False

def engine_name(value):
    return result_engine(value)

files = {}
models = set()
rows = []
full_rows = []
groups = []
input_binding = {}
sampling_controls = {}
scope = {}
task_inputs = None
candidate_inventory = None

def input_plan_manifest(records, seed_values, sample_values, record_path, record_sha,
                        task_sha, mapping=None):
    # Source records are already SHA-bound by the caller. Return metadata only;
    # sequences, arbitrary notes and unrecognized chain schemas never leave here.
    candidates = []
    for record in records:
        rid = record.get('id', record.get('candidate_id'))
        cid = mapping[rid] if mapping is not None else rid
        need(isinstance(cid, str) and cid, 'invalid_input_records')
        candidate = dict(candidate_id=cid, record_id=rid)
        for field in ('source_file', 'source_sheet'):
            value = record.get(field)
            if isinstance(value, str) and value:
                candidate[field] = value
        if type(record.get('source_row')) is int and record['source_row'] > 0:
            candidate['source_row'] = record['source_row']
        digest = record.get('sequence_sha256')
        if isinstance(digest, str) and hash_pattern.fullmatch(digest):
            sequence = record.get('sequence')
            if isinstance(sequence, str):
                need(hashlib.sha256(sequence.encode('ascii')).hexdigest() == digest,
                     'input_records_changed')
            candidate['chains'] = [dict(chain_id=None, role=None, sequence_sha256=digest)]
        candidates.append(candidate)
    plan = (dict(seeds=seed_values, samples=sample_values)
            if seed_values is not None and sample_values is not None else None)
    return dict(schema_version=1, identity_sha256=task_sha,
                bindings=dict(records_sha256=record_sha),
                source_paths=dict(records_sha256=record_path), sampling_plan=plan,
                candidates=candidates)

def add_file(value, kind, model_id='', expected=''):
    value = relative(value)
    p = safe(value)
    info = p.lstat()
    need(stat.S_ISREG(info.st_mode), 'non_regular_file')
    need(not expected or isinstance(expected, str) and hash_pattern.fullmatch(expected),
         'invalid_source_hash')
    old = files.get(value)
    item = dict(relative_path=value, size_bytes=info.st_size, kind=kind,
                model_id=model_id, expected_sha256=expected)
    need(old is None or old == item, 'duplicate_file_identity')
    files[value] = item
    need(len(files) <= MAX_FILE_RECORDS, 'file_count_limit')
    return info

def scalar(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except (ValueError, OverflowError):
        return False

def valid_metric(name, value):
    if not scalar(value):
        return False
    if name in ('iptm', 'ptm', 'protein_iptm', 'ligand_iptm', 'confidence_score'):
        return 0 <= value <= 1
    if name in ('complex_pde', 'complex_ipde'):
        return value >= 0
    if name == 'ranking_score' and requested_engine == 'af3':
        return -100 <= value <= 1.5
    units = {
        'boltz2': {'complex_plddt':1, 'complex_iplddt':1},
        'esmfold2': {'plddt_mean':1, 'plddt_mean_percent':100},
        'openfold3': {'mean_plddt':100, 'mean_plddt_atom':100},
        'af3': {'mean_plddt':100, 'plddt':100},
    }
    maximum = units.get(requested_engine, {}).get(name)
    return maximum is None or 0 <= value <= maximum

def score_row(model_id, candidate_id, payload, seed=None, sample=None):
    need(isinstance(payload, dict), 'invalid_scores')
    need(isinstance(candidate_id, str) and candidate_id and len(candidate_id) <= 256,
         'invalid_candidate_id')
    row = {'model_id':model_id, 'candidate_id':candidate_id}
    row.update(scope)
    if type(seed) is int:
        row['seed'] = seed
    if type(sample) is int:
        row['sample'] = sample
    invalid = []
    for key in METRICS:
        if key in payload:
            value = payload[key]
            valid = valid_metric(key, value)
            row[key] = value if valid else None
            if value is not None and not valid:
                invalid.append(key)
    if invalid:
        row['invalid_metrics'] = '; '.join(invalid)
    if requested_engine == 'esmfold2' and scalar(payload.get('plddt_mean')) and (
        scalar(payload.get('plddt_mean_percent'))):
        if not math.isclose(payload['plddt_mean_percent'], payload['plddt_mean'] * 100,
                            rel_tol=1e-9, abs_tol=1e-6):
            row['plddt_mean'] = row['plddt_mean_percent'] = None
            invalid.extend(key for key in ('plddt_mean', 'plddt_mean_percent')
                           if key not in invalid)
            row['invalid_metrics'] = '; '.join(invalid)
    need(len(full_rows) < MAX_FILES, 'model_statistics_limit')
    full_rows.append(row)
    if len(rows) < PREVIEW_LIMIT:
        rows.append(row)

def walk_outputs():
    entries = 0
    found = []
    for directory in ('output', 'results'):
        start = safe(directory, False)
        if start is None:
            continue
        need(start.is_dir(), 'unsafe_output')
        for current, dirs, names in os.walk(start, followlinks=False):
            for name in dirs + names:
                entries += 1
                need(entries <= MAX_ENTRIES, 'scan_entry_limit')
                p = Path(current) / name
                if MODE != 'snapshot' and name in names:
                    if name == 'whole_chunk_seed_verified.json':
                        found.append(p.relative_to(root).as_posix())
                    continue
                info = p.lstat()
                need(not stat.S_ISLNK(info.st_mode) and
                     not getattr(info, 'st_file_attributes', 0) & 0x400, 'linked_path')
                need(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode), 'non_regular_file')
                if stat.S_ISREG(info.st_mode):
                    found.append(p.relative_to(root).as_posix())
    return sorted(found)

def model_key(candidate, seed, sample):
    need(isinstance(candidate, str) and candidate and len(candidate) <= 256 and
         all(ord(c) >= 32 for c in candidate),
         'invalid_model_identity')
    need(type(seed) is int and type(sample) is int and seed >= 0 and sample >= 0,
         'invalid_model_identity')
    return json.dumps([candidate, seed, sample], separators=(',', ':'))

def model(identity):
    need(identity not in models, 'duplicate_model_identity')
    models.add(identity)

def expected_count(payload):
    for key in ('expected_models', 'planned_models'):
        if key in payload:
            value = payload[key]
            need(type(value) is int and 0 < value <= 1000000, 'invalid_expected_models')
            return value
    return None

def state_value(payload):
    allowed = {'queued', 'pending', 'submitted', 'running', 'completed',
               'completed_with_errors', 'failed', 'cancelled', 'paused', 'held'}
    value = payload.get('status') if isinstance(payload, dict) else None
    return value if value in allowed else 'unknown'

def native_state():
    markers = (('FAILED','failed'), ('CANCELLED','cancelled'), ('COMPLETED','completed'))
    for marker, value in markers:
        p = safe(marker, False)
        if p is not None:
            need(p.is_file(), 'invalid_marker')
            return value
    for path in ('state.json', 'status.json', 'queue_status.json'):
        payload = optional(path)
        if isinstance(payload, dict):
            return state_value(payload)
    return 'unknown'

def phase_read(path):
    p = safe(path, False)
    if p is None:
        return None
    if path.endswith('/completed.public.json'):
        need(p.stat().st_size <= MAX_COMPLETION, 'completion_too_large')
        return read(path, MAX_COMPLETION)
    return read(path)

def phase_file_sha(path):
    return file_sha(path, MAX_JSON)

def phase_resume_roots():
    # Discovery stays at resume/<phase>/audit; never recurse into models or work trees.
    children = []
    resume = safe('resume', False)
    if resume is not None:
        need(resume.is_dir(), 'phase_binding_changed')
        with os.scandir(resume) as entries:
            for number, entry in enumerate(entries):
                need(number < 128, 'phase_scan_limit')
                need(len(children) < 64, 'phase_scan_limit')
                path = safe('resume/' + entry.name)
                if path.is_dir():
                    children.append('resume/' + entry.name + '/audit')
                else:
                    need(path.is_file(), 'phase_binding_changed')
    return sorted(children)

def main():
    global task_inputs, provenance_root, ARCHIVE_SESSION_LOCATION
    need(root.is_absolute() and root.exists() and root.is_dir(), 'missing_task')
    for part in (root, *root.parents):
        info = part.lstat()
        need(not stat.S_ISLNK(info.st_mode) and
             not getattr(info, 'st_file_attributes', 0) & 0x400, 'linked_path')
    need(root.resolve() == root.absolute(), 'linked_path')
    location = archive_location(root, EXPECTED_ARCHIVE_SHA)
    if ARCHIVE_SESSION_LOCATION is None:
        ARCHIVE_SESSION_LOCATION = location
    else:
        need(location == ARCHIVE_SESSION_LOCATION, 'archive_location_changed')
    provenance_root = location['provenance_root'] if location['read_only'] else (
        str(root) if IN_PROCESS else sys.argv[1])
    identity_path = None
    metadata = None
    specific = ('binding.json', 'manifest.json') if requested_engine == 'esmfold2' else ()
    if requested_engine == 'openfold3':
        specific = ('private_input/spec.json',)
    candidates = ('contract.public.json', 'contract.json', *specific, '.kyno-submission.json',
                  'manifest.json', 'job.json', 'input/request.json', 'request.json')
    for path in candidates:
        p = safe(path, False)
        if p is not None:
            large = path in ('contract.public.json', 'contract.json', 'private_input/spec.json')
            payload, digest = read(path, MAX_CONTRACT if large else MAX_JSON)
            need(isinstance(payload, dict), 'invalid_task_metadata')
            if path in ('contract.public.json', 'contract.json'):
                # Unknown wrappers are optional when another native source is
                # available. A recognized but damaged contract still raises.
                source_engine = source_identity_engine(payload, provenance_root, dog_document)
                if source_engine is None and not source_sealed_batch(payload) and not source_per_model(payload):
                    continue
            identity_path, metadata, identity_sha = path, payload, digest
            break
    need(metadata is not None, 'unsupported_task_format')
    evidence = engine_name(metadata.get('engine'))
    implementation = 'official_native_Boltz_CLI_with_native_score_CUDA_Graph'
    if evidence is None and metadata.get('implementation') == implementation:
        evidence = 'boltz2'
    task_id = metadata.get('task_id', metadata.get('job_id', metadata.get('task_name', metadata.get('task', root.name))))
    need(isinstance(task_id, str) and task_id and len(task_id) <= 256, 'invalid_task_identity')
    scope.update(engine=requested_engine, task_id=task_id)
    for key in ('server_root', 'canonical_server_root', 'remote_job_dir', 'job_dir'):
        if key in metadata:
            need(metadata[key] == provenance_root, 'task_root_mismatch')
    expected = expected_count(metadata)
    status = native_state()
    campaign = identity_path in ('contract.public.json', 'contract.json')
    per_model = campaign and source_per_model(metadata)
    model_folders = campaign and source_model_folders(metadata)
    versioned = safe('task-plan/index.public.json', False) is not None
    need(MODE == 'snapshot' or campaign or versioned, 'not_incremental_campaign')
    need(SELECTED_REVISION is None or versioned, 'plan_revision_missing')
    candidate_campaign = campaign and (metadata.get('schema') == 'kyno.candidate_campaign.v1' or hashlib.sha256(str(metadata.get('schema')).encode()).hexdigest() == '4ec439ba6239cccd0fd9610ebc1431b4dd956d3ed29c3fabd49ac3c196c00d6d')
    dog_campaign = campaign and metadata.get('schema') in SOURCE_BOLTZ_CAMPAIGNS
    sealed_batch = campaign and source_sealed_batch(metadata) and not dog_campaign
    need(not PERSISTENT or (candidate_campaign or dog_campaign or sealed_batch or per_model or model_folders) and not versioned,
         'read_session_unsupported')
    verify_native = VERIFY_NATIVE_INPUTS and not campaign and not versioned
    native_files = native_input_files() if verify_native else []
    native_hashes = {item['relative_path']: item['sha256'] for item in native_files}
    native_params = dict(seed=None, samples=None)
    output_paths = [] if candidate_campaign or dog_campaign or sealed_batch or per_model or model_folders or versioned else (
        sorted(SELECTED) if MODE == 'page' else walk_outputs())
    output_set = set(output_paths)
    if versioned:
        need(evidence == requested_engine, 'engine_mismatch')
        status, expected, seal_hashes = inspect_versioned_plan(identity_sha, evidence)
    elif candidate_campaign:
        need(evidence == 'boltz2', 'engine_mismatch')
        status, expected, seal_hashes = inspect_candidate_campaign(metadata, identity_sha)
    elif dog_campaign:
        evidence = source_identity_engine(metadata, provenance_root, dog_document)
        need(evidence == requested_engine == 'boltz2', 'engine_mismatch')
        status, expected, seal_hashes = inspect_dog_campaign(metadata, identity_sha)
    elif per_model:
        evidence = source_identity_engine(metadata, provenance_root, dog_document)
        status, expected, seal_hashes = inspect_per_model(metadata, identity_sha)
    elif sealed_batch:
        evidence = source_identity_engine(metadata, provenance_root, dog_document)
        status, expected, seal_hashes = inspect_sealed_batch(metadata, identity_sha)
    elif model_folders:
        evidence = source_identity_engine(metadata, provenance_root, dog_document)
        need(evidence == requested_engine, 'engine_mismatch')
        status, expected, seal_hashes = inspect_model_folders(metadata, identity_sha)
    elif campaign:
        need(evidence in ('boltz2', 'af3', 'esmfold2', 'openfold3'), 'missing_engine_evidence')
        status = 'unknown'
        phase = metadata.get('status_receipt')
        if isinstance(phase, str):
            receipt = optional(relative(phase))
            if isinstance(receipt, dict) and receipt.get('contract_sha256') == identity_sha:
                status = state_value(receipt)
                if status == 'completed':
                    status = 'unknown'
        seals = [p for p in output_paths if p.endswith('/whole_chunk_seed_verified.json')]
        seal_hashes = {}
        record_mapping = {}
        runtime_contract = optional('input/boltz/contract.json', MAX_CONTRACT)
        runtime_sha = identity_sha
        source_contract = metadata
        record_path = metadata.get('record_file', metadata.get('records_path'))
        if isinstance(runtime_contract, dict):
            runtime_contract, runtime_sha = read('input/boltz/contract.json', MAX_CONTRACT)
            input_binding['runtime_sha256'] = runtime_sha
            need(engine_name(runtime_contract.get('engine')) == evidence and
                 runtime_contract.get('held_submission_contract_sha256', identity_sha) ==
                 identity_sha,
                 'runtime_contract_changed')
            source_contract = runtime_contract
            record_path = 'input/boltz/records.private.json'
        if isinstance(record_path, str):
            records, records_sha = read(relative(record_path), MAX_SCORE)
            input_binding['records_sha256'] = records_sha
            need(source_contract.get('records_sha256') == records_sha, 'input_records_changed')
            if isinstance(records, dict):
                records = records.get('records')
            need(isinstance(records, list), 'invalid_input_records')
            for record in records:
                need(isinstance(record, dict), 'invalid_input_records')
                cid = record.get('id', record.get('candidate_id'))
                need(isinstance(cid, str) and cid and cid not in record_mapping,
                     'invalid_input_records')
                record_mapping[cid] = record.get('original_candidate_id',
                    record.get('source_id', record.get('original_id', cid)))
        allowed_models = None
        seed_values = source_contract.get('seeds')
        samples = source_contract.get('samples_per_seed')
        if record_mapping and isinstance(seed_values, list) and type(samples) is int:
            need(seed_values and len(seed_values) <= 10000 and 0 < samples <= 10000 and
                 all(type(seed) is int and seed >= 0 for seed in seed_values) and
                 len(seed_values) == len(set(seed_values)), 'invalid_seed_plan')
            need(len(record_mapping) * len(seed_values) * samples <= 1000000,
                 'invalid_seed_plan')
            allowed_models = {model_key(cid, seed, sample) for cid in record_mapping
                              for seed in seed_values for sample in range(samples)}
            need(expected is None or len(allowed_models) == expected, 'expected_model_set_changed')
            expected = len(allowed_models)
        if record_mapping:
            task_inputs = input_plan_manifest(records,
                seed_values if allowed_models is not None else None,
                list(range(samples)) if allowed_models is not None else None,
                record_path, records_sha, identity_sha, record_mapping)
        phases = campaign_phases(identity_sha, runtime_sha, provenance_root,
            phase_read, phase_resume_roots, phase_file_sha)
        revised_plan = revised_sampling_plan(
            phases, source_contract, record_mapping, allowed_models, task_inputs)
        if revised_plan is not None:
            allowed_models, expected = revised_plan['allowed'], revised_plan['expected']
        for seal_path in seals:
            seal, seal_sha = read(seal_path, MAX_SCORE)
            need(isinstance(seal, dict) and seal.get('status') == 'verified' and
                 isinstance(seal.get('native_models'), list), 'invalid_model_seal')
            seal_hashes[seal_path] = seal_sha
            groups.append(dict(path=seal_path, sha256=seal_sha,
                               model_count=len(seal['native_models'])))
            selected = MODE == 'snapshot' or MODE == 'page' and seal_path in SELECTED
            if MODE == 'page' and selected:
                need(SELECTED[seal_path] == seal_sha, 'sealed_group_changed')
            if selected:
                add_file(seal_path, 'report', expected=seal_sha)
            for item in seal['native_models']:
                need(isinstance(item, dict), 'invalid_model_seal')
                key = model_key(item.get('candidate_id'), item.get('seed'), item.get('sample'))
                if allowed_models is not None:
                    need(key in allowed_models, 'unexpected_model_identity')
                elif record_mapping:
                    need(item['candidate_id'] in record_mapping, 'unexpected_model_identity')
                model(key)
                candidate = item.get('original_candidate_id', item.get('source_id'))
                if record_mapping:
                    original = record_mapping[item['candidate_id']]
                    need(candidate is None or candidate == original, 'candidate_mapping_changed')
                    candidate = original
                if not selected:
                    continue
                structure = relative(item.get('cif_path'))
                scores = relative(item.get('confidence_path'))
                if MODE == 'snapshot':
                    need(structure in output_set and scores in output_set, 'model_file_missing')
                else:
                    need(safe(structure, False) is not None and safe(scores, False) is not None,
                         'model_file_missing')
                add_file(structure, 'structure', key, item.get('cif_sha256'))
                score, digest = read(scores, MAX_SCORE)
                need(digest == item.get('confidence_sha256'), 'sealed_score_changed')
                add_file(scores, 'score', key, digest)
                score_row(key, candidate if candidate is not None else item['candidate_id'],
                          score, item['seed'], item['sample'])
                for array in item.get('native_NPZ', {}).values():
                    need(isinstance(array, dict), 'invalid_score_array')
                    path = array.get('path')
                    if isinstance(path, str) and path.startswith(provenance_root + '/'):
                        path = path[len(provenance_root) + 1:]
                    path = relative(path)
                    need(path.endswith('.npz') and (path in output_set if MODE == 'snapshot'
                         else safe(path, False) is not None), 'invalid_score_array')
                    add_file(path, 'score', key, array.get('sha256'))
        # Only the latest launched, bound phase describes the current terminal state.
        terminal_phases = phases if MODE != 'page' or revised_plan is not None else []
        for _, _, phase_root, claim, phase_contract, phase_sha in terminal_phases[-1:]:
            if phase_root == 'audit/campaign_continuation_v1':
                repair, repair_sha = read('audit/repair_v1/manifest.public.json')
                need(isinstance(repair, dict) and
                     repair_sha == claim.get('repair_manifest_sha256') and
                     repair.get('main_contract_sha256') == identity_sha and
                     repair.get('server_root') == provenance_root, 'phase_binding_changed')
                bound_files = repair.get('files')
                need(isinstance(bound_files, dict), 'phase_binding_changed')
                for path, fact in bound_files.items():
                    need(isinstance(fact, dict) and file_sha(relative(path)) == fact.get('sha256'),
                         'phase_binding_changed')
                coordinator = 'audit/repair_v1/coordinator.py'
                need(coordinator in bound_files and
                     claim.get('coordinator_sha256') == bound_files[coordinator].get('sha256'),
                     'phase_binding_changed')
            completed_read = phase_read(phase_root + '/completed.public.json')
            status = campaign_terminal(claim, phase_contract, phase_sha, completed_read,
                phase_read(phase_root + '/finished.public.json'),
                phase_read(phase_root + '/failed.public.json'))
            if status == 'completed':
                completed, completed_sha = completed_read
                closed_groups = completed.get('closed_groups')
                need(isinstance(closed_groups, list), 'completion_groups_missing')
                declared = {}
                for group in closed_groups:
                    need(isinstance(group, dict), 'completion_groups_invalid')
                    path = group.get('path')
                    if path is None and isinstance(group.get('run'), str):
                        path = group['run'] + '/whole_chunk_seed_verified.json'
                    path = relative(path)
                    need(path not in declared, 'completion_groups_duplicate')
                    declared[path] = group.get('sha256')
                if revised_plan is not None:
                    input_binding['completion_sha256'] = completed_sha
                    need(len(declared) == revised_plan['phase']['expected_groups'] and
                         type(completed.get('formal_models')) is int and
                         completed['formal_models'] == expected and
                         all(declared.get(path) == digest for path, digest in
                             revised_plan['adopted_groups'].items()), 'completion_groups_changed')
                need((declared == seal_hashes if MODE != 'page' else
                      all(declared.get(path) == digest for path, digest in seal_hashes.items())),
                     'completion_groups_changed')
                if allowed_models is not None and MODE != 'page':
                    need(models == allowed_models, 'completion_model_set_changed')
                status = 'completed'
            elif status == 'unknown':
                for name in ('worker_started.public.json', 'started.public.json',
                             'execution_once.public.json'):
                    started = optional(phase_root + '/' + name)
                    if campaign_started_bound(started, claim, phase_contract, phase_sha) and (
                            process_alive(started)):
                        status = 'running'
                        break
    elif evidence == 'esmfold2':
        metadata_manifest, manifest_sha = read('manifest.json')
        binding, binding_sha = read('binding.json')
        need(isinstance(metadata_manifest, dict) and isinstance(binding, dict) and
             metadata_manifest.get('engine') == 'esmfold2' and
             binding.get('engine') == 'esmfold2' and
             binding.get('job_id') == task_id and metadata_manifest.get('job_id') == task_id and
             binding.get('job_manifest_file_sha256') == manifest_sha, 'esm_input_binding_changed')
        params = metadata_manifest.get('parameters')
        count = metadata_manifest.get('record_count')
        need(type(count) is int and isinstance(params, dict) and
             type(params.get('num_diffusion_samples')) is int, 'invalid_expected_models')
        expected = count * params['num_diffusion_samples']
        native_params = dict(seed=params.get('seed'), samples=params['num_diffusion_samples'])
        if verify_native and binding.get('request_file_sha256') is not None:
            request, request_sha = read('input/request.json', 256 * 1024**2)
            need(request_sha == native_hashes.get('input/request.json') and
                 request_sha == binding['request_file_sha256'] and
                 request.get('parameters') == params, 'esm_input_binding_changed')
        output_manifest = optional('output/output-manifest.json')
        if output_manifest is not None:
            output_manifest, output_manifest_sha = read('output/output-manifest.json', MAX_SCORE)
            need(isinstance(output_manifest, dict) and
                 output_manifest.get('engine') == 'esmfold2' and
                 output_manifest.get('job_id') == task_id and
                 output_manifest.get('job_contract_sha256') ==
                 binding.get('job_contract_sha256') and
                 isinstance(output_manifest.get('files'), list), 'esm_output_binding_changed')
            output_hashes = {}
            for entry in output_manifest['files']:
                need(isinstance(entry, dict), 'invalid_output_manifest')
                path = 'output/' + relative(entry.get('path'))
                need(path not in output_hashes and path in output_set, 'invalid_output_manifest')
                output_hashes[path] = entry.get('sha256')
            for result_path in output_paths:
                if not result_path.endswith('/result.json'):
                    continue
                record, digest = read(result_path, MAX_SCORE)
                need(isinstance(record, dict) and record.get('job_id') == task_id and
                     record.get('job_contract_sha256') == binding.get('job_contract_sha256') and
                     digest == output_hashes.get(result_path) and
                     isinstance(record.get('samples'), list), 'esm_record_binding_changed')
                add_file(result_path, 'report', expected=digest)
                for item in record['samples']:
                    key = model_key(record.get('record_id'), params.get('seed'),
                                    item.get('sample_index'))
                    model(key)
                    parent = str(PurePosixPath(result_path).parent)
                    structure = parent + '/' + relative(item.get('structure_file'))
                    confidence = parent + '/' + relative(item.get('confidence_file'))
                    need(output_hashes.get(structure) == item.get('structure_sha256') and
                         output_hashes.get(confidence) == item.get('confidence_sha256'),
                         'esm_sample_binding_changed')
                    add_file(structure, 'structure', key, item.get('structure_sha256'))
                    add_file(confidence, 'score', key, item.get('confidence_sha256'))
                    score_row(key, record['record_id'], item, params['seed'], item['sample_index'])
            add_file('output/output-manifest.json', 'report', expected=output_manifest_sha)
    elif evidence == 'openfold3' or identity_path == 'private_input/spec.json':
        if evidence is None:
            params = metadata.get('parameters')
            need(isinstance(params, dict) and 'recycling_steps' in params and
                 isinstance(params.get('seed_count'), int), 'missing_engine_evidence')
            evidence = 'openfold3'
            records = metadata.get('input', {}).get('records')
            need(isinstance(records, list), 'invalid_task_metadata')
            expected = len(records) * params['seed_count'] * params.get('num_diffusion_samples', 1)
        elif expected is None:
            records, params, seed_plan = (metadata.get('records'), metadata.get('parameters'),
                                          metadata.get('seed_plan'))
            if (isinstance(records, list) and isinstance(params, dict) and
                isinstance(seed_plan, dict)):
                count, samples = seed_plan.get('count'), params.get('num_diffusion_samples')
                need(type(count) is int and type(samples) is int and count > 0 and samples > 0,
                     'invalid_seed_plan')
                expected = len(records) * count * samples
        openfold_expected = None
        if identity_path == 'private_input/spec.json':
            params = metadata['parameters']
            start, count, samples = (params.get('seed'), params.get('seed_count'),
                                     params.get('num_diffusion_samples'))
            need(type(start) is int and start >= 0 and type(count) is int and count > 0 and
                 type(samples) is int and samples > 0 and expected <= 1000000,
                 'invalid_seed_plan')
            record_ids = []
            for record in metadata['input']['records']:
                need(isinstance(record, dict) and isinstance(record.get('id'), str),
                     'invalid_task_metadata')
                record_ids.append(record['id'])
            need(len(record_ids) == len(set(record_ids)), 'duplicate_input_identity')
            openfold_expected = {model_key(cid, seed, sample) for cid in record_ids
                                 for seed in range(start, start + count)
                                 for sample in range(samples)}
            task_inputs = input_plan_manifest(metadata['input']['records'],
                list(range(start, start + count)), list(range(samples)), identity_path,
                identity_sha, identity_sha)
        manifest = optional('results/models.json')
        if isinstance(manifest, dict):
            manifest, output_manifest_sha = read('results/models.json', MAX_SCORE)
            if identity_path == 'private_input/spec.json':
                canonical = json.dumps(metadata, sort_keys=True, separators=(',', ':'),
                                       ensure_ascii=False, allow_nan=False).encode()
                canonical_sha = hashlib.sha256(canonical).hexdigest()
                need(manifest.get('spec_sha256') == canonical_sha, 'openfold_input_changed')
            need(isinstance(manifest.get('models'), list), 'invalid_model_manifest')
            for item in manifest['models']:
                need(isinstance(item, dict) and
                     item.get('engine_score_definition') == 'openfold3_native_f16647af_protein_v1',
                     'missing_engine_evidence')
                key = model_key(item.get('record_id'), item.get('seed'), item.get('sample'))
                if openfold_expected is not None:
                    need(key in openfold_expected, 'unexpected_model_identity')
                model(key)
                structure = 'results/' + relative(item.get('structure_file'))
                scores = 'results/' + relative(item.get('scores_file'))
                add_file(structure, 'structure', key, item.get('structure_sha256'))
                score, digest = read(scores, MAX_SCORE)
                need(digest == item.get('scores_sha256'), 'sealed_score_changed')
                need(score.get('record_id') == item['record_id'] and
                     score.get('seed') == item['seed'] and score.get('sample') == item['sample'],
                     'openfold_score_identity_changed')
                add_file(scores, 'score', key, digest)
                score_row(key, item['record_id'], score, item['seed'], item['sample'])
            add_file('results/models.json', 'report', expected=output_manifest_sha)
            if status == 'completed' and openfold_expected is not None:
                need(models == openfold_expected, 'completion_model_set_changed')
    else:
        candidate_names = {}
        input_dir = safe('input', False)
        if input_dir is not None:
            for p in sorted(input_dir.rglob('*')):
                if not p.is_file():
                    continue
                relative_input = p.relative_to(root).as_posix()
                safe(relative_input)
                if p.suffix.casefold() == '.json':
                    payload, input_digest = read(relative_input, 256 * 1024**2
                                                 if verify_native else MAX_JSON)
                    need(not verify_native or native_hashes.get(relative_input) == input_digest,
                         'native_input_changed')
                    values = payload if isinstance(payload, list) else [payload]
                    for value in values:
                        if (isinstance(value, dict) and value.get('dialect') in
                                ('alphafold3', 'alphafoldserver')):
                            name = value.get('name')
                            if isinstance(name, str) and name:
                                # Exact AF3 runtime normalization, also enforced by af3_queue.
                                output_name = re.sub(r'[^A-Za-z0-9_.-]', '', name.replace(' ', '_'))
                                need(output_name and output_name not in ('.', '..'),
                                     'invalid_candidate_id')
                                for alias in (name.casefold(), output_name.casefold()):
                                    previous = candidate_names.get(alias)
                                    need(previous is None or previous == name,
                                         'candidate_id_collision')
                                    candidate_names[alias] = name
                                if evidence is None:
                                    evidence = 'af3'
                elif p.suffix.casefold() in ('.yaml', '.yml') and requested_engine == 'boltz2':
                    name = p.stem
                    previous = candidate_names.get(name.casefold())
                    need(previous is None or previous == name, 'candidate_id_collision')
                    candidate_names[name.casefold()] = name
        if evidence is None:
            input_dir = safe('input', False)
            if input_dir is not None:
                for p in sorted(input_dir.rglob('*.json')):
                    rel = p.relative_to(root).as_posix()
                    payload, input_digest = read(rel, 256 * 1024**2
                                                 if verify_native else MAX_JSON)
                    need(not verify_native or native_hashes.get(rel) == input_digest,
                         'native_input_changed')
                    values = payload if isinstance(payload, list) else [payload]
                    if values and all(isinstance(x, dict) and x.get('dialect') in
                                      ('alphafold3', 'alphafoldserver')
                                      for x in values):
                        evidence = 'af3'
                        break
        structure_paths = [p for p in output_paths if Path(p).suffix.casefold() in ('.cif','.pdb')]
        if evidence is None and requested_engine == 'boltz2':
            confidence_paths = [p for p in output_paths
                                if Path(p).name.startswith('confidence_') and p.endswith('.json')]
            if confidence_paths:
                sample, unused = read(confidence_paths[0], MAX_SCORE)
                keys = ('confidence_score', 'ptm', 'iptm')
                if isinstance(sample, dict) and all(key in sample for key in keys):
                    evidence = 'boltz2'
        need(evidence in ('af3', 'boltz2', 'esmfold2'), 'missing_engine_evidence')
        native_params = native_parameters(evidence, metadata, task_id)
        if evidence == 'esmfold2' and expected is None:
            count = metadata.get('record_count')
            params = metadata.get('parameters')
            if type(count) is int and isinstance(params, dict):
                samples = params.get('num_diffusion_samples')
                if type(samples) is int:
                    expected = count * samples
        if evidence == 'af3':
            detailed = [p for p in structure_paths
                        if any(x.startswith('seed-') for x in PurePosixPath(p).parts)]
            structure_paths = detailed or [p for p in structure_paths if p.endswith('_model.cif')]
        elif evidence == 'boltz2':
            structure_paths = [p for p in structure_paths
                               if re.search(r'_model_[0-9]+\.(cif|pdb)$', p)]
        hashes = {}
        manifest = optional('output/output-manifest.json') if evidence == 'esmfold2' else None
        if isinstance(manifest, dict) and isinstance(manifest.get('files'), list):
            for entry in manifest['files']:
                if isinstance(entry, dict):
                    name = entry.get('path', entry.get('relative_path'))
                    if isinstance(name, str):
                        hashes['output/' + relative(name)] = entry.get('sha256', '')
        for p in structure_paths:
            directory = str(PurePosixPath(p).parent)
            stem = Path(p).stem
            candidate, seed, sample_index = None, None, None
            if evidence == 'af3':
                parts = PurePosixPath(p).parts
                for index, part in enumerate(parts):
                    match = re.fullmatch(r'seed-([0-9]+)_sample-([0-9]+)', part)
                    if match is not None and index:
                        candidate = candidate_names.get(parts[index - 1].casefold())
                        seed, sample_index = int(match[1]), int(match[2])
                        break
                if candidate is None and sample_index is None:
                    candidate = candidate_names.get(PurePosixPath(directory).name.casefold())
            elif evidence == 'boltz2':
                match = re.fullmatch(r'(.+)_model_([0-9]+)', stem)
                if match is not None:
                    candidate = candidate_names.get(match[1].casefold())
                    sample_index = int(match[2])
                seed = native_params['seed']
            key = model_key(candidate, seed, sample_index) if candidate is not None and (
                seed is not None and sample_index is not None) else p
            model(key)
            structure_sha = (verified_native_file(p, hashes.get(p, ''))
                             if verify_native else hashes.get(p, ''))
            add_file(p, 'structure', key, structure_sha)
            if evidence in ('af3', 'boltz2'):
                score_candidates = [name for name in RESULT_SCORE_PATHS[evidence](p) if name in output_set]
                need(len(score_candidates) <= 1, 'ambiguous_model_score')
            else:
                score_candidates = (directory + '/' + stem + '_scores.json', directory + '/' + stem + '.json')
            for score_path in score_candidates:
                if score_path in output_paths:
                    scores, score_sha = read(score_path, MAX_SCORE)
                    if hashes.get(score_path):
                        need(score_sha == hashes[score_path], 'sealed_score_changed')
                    if verify_native:
                        need(verified_native_file(score_path, score_sha) == score_sha,
                             'sealed_score_changed')
                    add_file(score_path, 'score', key, score_sha)
                    if candidate is not None:
                        score_row(key, candidate, scores, seed, sample_index)
                    break
            if evidence == 'af3':
                companions = af3_companion_paths(p, 'confidences')
            else:
                companions = [directory + '/' + name for name in (
                    stem.replace('_model', '_confidences') + '.json', 'pae_' + stem + '.npz',
                    'pde_' + stem + '.npz', 'plddt_' + stem + '.npz')]
            for companion in companions:
                if companion in output_set and companion not in files:
                    add_file(companion, 'score', key, hashes.get(companion, ''))
        for p in output_paths:
            if p.endswith(('ranking_scores.csv', 'output-manifest.json')):
                add_file(p, 'report', expected=hashes.get(p, ''))
    need(evidence == requested_engine, 'engine_mismatch')
    need(expected is None or type(expected) is int and 0 < expected <= 1000000,
         'invalid_expected_models')
    if status == 'completed' and candidate_inventory is None and (
            not models or expected is not None and len(models) != expected):
        status = 'incomplete'
    if expected is not None and len(models) > expected:
        raise ValueError('unexpected_model_count')
    if verify_native:
        need(native_input_files() == native_files, 'native_input_changed')
        for path, digest in native_checked_files.items():
            need(file_sha(path, 256 * 1024**2) == digest, 'file_changed')
    for path, digest in native_controls.items():
        need(read(path)[1] == digest, 'native_input_changed')
    for path, digest in sampling_controls.items():
        need(file_sha(path, MAX_CONTRACT) == digest, 'phase_binding_changed')
    final_meta, final_sha = read(identity_path, MAX_CONTRACT if campaign or
                                 identity_path == 'private_input/spec.json' else MAX_JSON)
    need(final_sha == identity_sha, 'task_identity_changed')
    need(archive_location(root, location['archive_sha256']) == location,
         'archive_location_changed')
    result = dict(engine=evidence, task_id=task_id, identity_path=identity_path,
                  identity_sha256=identity_sha, status=status, model_count=len(models),
                  expected_models=expected, files=list(files.values()), rows=rows,
                  statistics=(list(aggregate_seed_statistics(full_rows))
                              if MODE == 'snapshot' and not IN_PROCESS else []))
    if location['archive_sha256']:
        result['archive_sha256'] = location['archive_sha256']
    if MODE != 'page':
        if native_files:
            result['native_input_evidence'] = dict(
                schema_version=1, identity_sha256=identity_sha,
                files=native_files, run_parameters=native_params)
        if task_inputs is not None:
            task_inputs['bindings'].update(input_binding)
        result['task_inputs'] = task_inputs
    if MODE != 'snapshot':
        need(MODE != 'page' or set(SELECTED) <= set(seal_hashes), 'sealed_group_changed')
        result['groups'] = groups
        result['input_binding'] = input_binding
        if candidate_inventory is not None:
            result['inventory'] = candidate_inventory
    else:
        missing = sum(g['model_count'] for g in groups if g.get('terminal_receipt_missing'))
        if missing:
            result['terminal_missing_models'] = missing
    if IN_PROCESS:
        return result
    session_compact_result(result)
    encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    raw = encoded.encode('utf-8')
    need(len(raw) <= 32 * 1024 * 1024, 'response_size_limit')
    if COMPRESS:
        import base64, gzip
        envelope = dict(schema=1, encoding='gzip+base64', uncompressed_bytes=len(raw),
                        sha256=hashlib.sha256(raw).hexdigest(),
                        data=base64.b64encode(gzip.compress(raw, mtime=0)).decode('ascii'))
        wire = json.dumps(envelope, separators=(',', ':'), allow_nan=False)
        if len(wire.encode('utf-8')) < len(raw):
            encoded = wire
    if PERSISTENT:
        session_verify_sources()
        need(archive_location(root, location['archive_sha256']) == location,
             'archive_location_changed')
    print(encoded, flush=True)
    session_result_sent(result)

try:
    if not IN_PROCESS:
        run_read_session() if PERSISTENT else main()
except Exception as exc:
    code = str(exc)
    if not isinstance(exc, ValueError) or re.fullmatch('[a-z_]{1,80}', code) is None:
        code = 'task_inspection_rejected'
    print(json.dumps({'error':code}))
    sys.exit(2)

def verify_inventory_summaries(page, stamps, checkpoint):
    structures = [f['relative_path'] for f in page['files'] if f['kind'] == 'structure']
    get_proofs = globals().get('INVENTORY_SCORE_PROOFS')
    proofs = get_proofs(structures) if get_proofs else {}
    for item in page['files']:
        if item['kind'] != 'score':
            continue
        checkpoint()
        path, expected = item['relative_path'], item['expected_sha256']
        if proofs.get(path) == (expected, stamps[path]):
            continue
        payload, actual = read(path, MAX_SCORE)
        need(actual == expected, 'sealed_score_changed')
        need(isinstance(payload, dict), 'invalid_scores')

def inventory_pages(source, checkpoint):
    global PERSISTENT, MODE, PROGRESS_CURSOR, SELECTED_REVISION, EXPECTED_ARCHIVE_SHA
    EXPECTED_ARCHIVE_SHA = source['archive_sha256']
    SELECTED_REVISION = source['revision']
    PERSISTENT = True
    groups = {}
    cursor = 0
    binding = None
    while True:
        checkpoint()
        session_reset_page(dict(mode='progress', progress_cursor=cursor))
        try:
            result = main()
        except ValueError as exc:
            if str(exc) == 'read_session_unsupported' and PERSISTENT:
                PERSISTENT = False
                continue
            if str(exc) == 'not_incremental_campaign' and not groups:
                PERSISTENT = False
                session_reset_page(dict(mode='progress'))
                MODE = 'snapshot'
                result = main()
                verify_reference(result, source)
                yield result
                return
            raise
        verify_reference(result, source)
        if binding is not None and result['input_binding'] != binding:
            raise ValueError('task_source_changed')
        binding = result['input_binding']
        candidates = result.get('task_inputs')
        for group in result['groups']:
            path = group['path']
            if path in groups:
                raise ValueError('duplicate_model_identity')
            groups[path] = group['sha256']
        inventory = result.get('inventory') or {}
        if 'score_stamps' in inventory:
            verify_inventory_summaries(result, inventory['score_stamps'], checkpoint)
            yield result
        following = inventory.get('next_cursor')
        if following is None:
            break
        if following <= cursor:
            raise ValueError('invalid_inventory_cursor')
        cursor = following

    if 'score_stamps' in inventory:
        session_verify_sources(final=True)
        return

    def read_page(items):
        checkpoint()
        session_reset_page(dict(mode='page', groups=dict(items)))
        try:
            page = main()
        except ValueError as exc:
            if str(exc) != 'candidate_read_budget' or len(items) == 1:
                raise
            middle = len(items) // 2
            yield from read_page(items[:middle])
            yield from read_page(items[middle:])
            return
        verify_reference(page, source)
        if any(page['input_binding'].get(k) != v for k, v in binding.items()):
            raise ValueError('task_source_changed')
        page['task_inputs'] = candidates
        yield page

    descriptors = list(groups.items())
    for offset in range(0, len(descriptors), 32):
        yield from read_page(descriptors[offset:offset+32])
    session_verify_sources(final=True)


import hashlib, json
ANTIBODY = {"antibody_heavy", "antibody_light", "heavy", "light", "vhh", "heavy_chain", "light_chain"}
CANDIDATE_ROLES = ANTIBODY | {"candidate"}
TARGET = {"antigen", "receptor", "target"}


def scoring_role(role):
    if not role:
        return role
    role = role.strip().casefold()
    return {"antibody_heavy_variable": "heavy", "antibody_light_variable": "light"}.get(role, role)


def _chain_roles(chains):
    return {c["chain_id"]: scoring_role(c.get("role")) for c in chains}


def role_profiles(candidates):
    profiles = {}
    for entry in candidates:
        chains = entry.get("chains") or []
        hashes = {c["chain_id"]: c["sequence_sha256"] for c in chains}
        if len(hashes) != len(chains) or not hashes or None in hashes or None in hashes.values():
            continue
        roles = _chain_roles(chains)
        antibodies = [chain for chain, role in roles.items() if role in ANTIBODY]
        targets = {chain for chain, role in roles.items() if role in TARGET}
        side = antibodies[0] if targets and len(antibodies) == 1 and set(hashes) - targets == set(antibodies) else None
        data = json.dumps(hashes, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
        key = hashlib.sha256(data.encode()).hexdigest()
        if key in profiles and profiles[key] != side:
            profiles[key] = None
        else:
            profiles[key] = side
    return {key: value for key, value in profiles.items() if value}

def model_sources(rows, files, candidates, optional=True):
    by_id = {r['model_id']: r for r in rows}
    needed = {r['candidate_id'] for r in by_id.values()}
    bindings = {}
    for c in candidates:
        if c['candidate_id'] not in needed:
            continue
        chains = c.get('chains') or ()
        mapped = {v['chain_id']: {'sha': v['sequence_sha256'], 'role': scoring_role(v.get('role'))}
                  for v in chains if v.get('chain_id') and v.get('sequence_sha256')}
        bindings[c['candidate_id']] = (role_profiles([c]), mapped if len(mapped) == len(chains) else {})
    scores, structures = {}, []
    for path, kind, model_id, sha in files:
        if kind == 'structure' and model_id in by_id:
            structures.append((path, model_id, sha))
        elif kind == 'score' and sha:
            scores.setdefault(model_id, {})[path] = sha
    models = {}
    for path, model_id, sha in structures:
        row = by_id[model_id]
        candidate = row['candidate_id']
        roles, assignment = bindings.get(candidate, ({}, {}))
        model = dict(path=path, sha=sha, scores=scores.get(model_id, {}), roles=roles)
        if optional:
            model.update(candidate=candidate, assignment=assignment, configuration=[row.get('config_id'),
                row.get('scientific_parameters_sha256'), row.get('revision_id')])
        if models.setdefault(path, model) != model:
            raise ValueError('ambiguous_structure')
    return list(models.values())


def verify_reference(observed, source):
    if any(observed.get(k) != source[k] for k in ('identity_path', 'identity_sha256', 'engine', 'task_id')):
        raise ValueError('task_source_changed')

def discover(source, checkpoint, progress=None):
    entries = {}
    for page in inventory_pages(source, checkpoint):
        files = ((f['relative_path'], f['kind'], f['model_id'], f.get('expected_sha256', ''))
                 for f in page['files'])
        for model in model_sources(page['rows'], files, (page.get('task_inputs') or {}).get('candidates', [])):
            if model['path'] in entries:
                raise ValueError('duplicate_model_identity')
            entries[model['path']] = model
        if progress is not None:
            progress(len(entries))
    return list(entries.values())

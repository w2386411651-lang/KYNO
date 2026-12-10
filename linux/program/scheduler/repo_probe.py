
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

import base64, datetime, gzip, hashlib, json, math, os, pathlib, sqlite3
import re, stat, subprocess, sys, time

request = globals().get("REPOSITORY_REQUEST") or json.loads(sys.argv[1])
deadline = time.monotonic() + min(59, max(0.5, float(request['timeout'])))
LIMIT_BYTES = 2 * 1024 * 1024
LIMIT_FILE = 64 * 1024
LIMIT_COMPLETION_FILE = 32 * 1024 * 1024
LIMIT_COMPLETION_BYTES = 64 * 1024 * 1024
LIMIT_CONTRACT_FILE = 32 * 1024 * 1024
LIMIT_CONTRACT_BYTES = 64 * 1024 * 1024
LIMIT_FILES = 1000
LIMIT_ENTRIES = 5000
LIMIT_DIRS = 512
LIMIT_COLLECTIONS = 1000
used_bytes = used_files = entries = directories = 0
used_completion_bytes = 0
used_contract_bytes = 0
complete = True
warnings = []
rows = {}
revision_roots = set()
visited = set()
blocked = set()
archive_read_only = False
SKIP = {'input', 'private_input', 'output', 'results', 'logs', 'cache', 'tmp', 'native',
        'audit', '.git', 'msa', 'msas', 'models', 'predictions', 'checkpoints', 'staging'}
ALIASES = {'af3':'af3', 'alphafold3':'af3', 'boltz2':'boltz2', 'boltz-2':'boltz2',
           'esmfold2':'esmfold2', 'openfold3':'openfold3'}
STATES = {'queued','running','paused','held','completed','partial','failed','cancelled','unknown'}

class Budget(Exception):
    pass

def warn(message, incomplete=True):
    global complete
    if incomplete:
        complete = False
    if message not in warnings and len(warnings) < 50:
        warnings.append(message)

def check():
    if time.monotonic() >= deadline:
        raise Budget()

# The shared adapter checks this during bounded manifest/identity reads.
_AL_CHECK_HOOK = check

def safe(path, directory=False):
    check()
    if (not path.is_absolute() or '..' in path.parts or len(str(path)) > 4096
            or any(ord(character) < 32 for character in str(path))):
        raise ValueError('path')
    for part in (path, *path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('link')
    info = path.stat()
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError('file_type')
    return info

def pairs(values):
    output = {}
    for key, value in values:
        if key in output:
            raise ValueError('duplicate')
        output[key] = value
    return output

def file_content(path, limit=LIMIT_FILE, *, completion=False, contract=False):
    global used_bytes, used_files, used_completion_bytes, used_contract_bytes
    try:
        before = safe(path)
    except FileNotFoundError:
        return None
    large_completion = completion and before.st_size > LIMIT_BYTES
    contract_budget = contract
    if large_completion:
        limit = LIMIT_COMPLETION_FILE
    elif contract_budget:
        limit = LIMIT_CONTRACT_FILE
    if before.st_size > limit:
        warn('有大型元数据未读取，部分数量或状态未知')
        return None
    remaining = (LIMIT_COMPLETION_BYTES - used_completion_bytes if large_completion else
                 LIMIT_CONTRACT_BYTES - used_contract_bytes if contract_budget else
                 LIMIT_BYTES - used_bytes)
    if used_files >= LIMIT_FILES or before.st_size > remaining:
        raise Budget()
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, flags), 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            raise ValueError('changed')
        if large_completion or contract_budget:
            chunks = []
            remaining = before.st_size + 1
            while remaining:
                check()
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                digest.update(chunk)
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b''.join(chunks)
        else:
            raw = handle.read(limit + 1)
            digest.update(raw)
    used_files += 1
    if large_completion:
        used_completion_bytes += len(raw)
    elif contract_budget:
        used_contract_bytes += len(raw)
    else:
        used_bytes += len(raw)
    after = path.stat()
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
        raise ValueError('changed')
    if len(raw) > limit:
        raise Budget()
    return raw, digest.hexdigest()

def document(path, limit=LIMIT_FILE, *, completion=False, contract=False):
    read = file_content(path, limit, completion=completion, contract=contract)
    if read is None:
        return None
    raw, digest = read
    value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=pairs,
                       parse_constant=lambda _v: (_ for _ in ()).throw(ValueError('number')))
    if not isinstance(value, dict):
        raise ValueError('metadata')
    return value, digest

def label(value, default=''):
    if isinstance(value, str) and 0 < len(value) <= 256 and all(ord(x) >= 32 for x in value):
        return value
    return default

def engine(value):
    return ALIASES.get(value.casefold()) if isinstance(value, str) else None

def count(value):
    return value if type(value) is int and 0 <= value <= 100000000 else None

def date(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is not None:
            return parsed.astimezone(datetime.timezone.utc).isoformat(timespec='seconds')
    except ValueError:
        pass
    return None

def status(value):
    value = {'pending':'queued','submitted':'queued','completed_with_errors':'partial',
             'incomplete':'unknown','exporting':'running','dispatching':'queued',
             'cancelling':'running'}.get(value, value) if isinstance(value, str) else 'unknown'
    return value if value in STATES else 'unknown'

def state_document(root):
    for name in ('state.json', 'status.json', 'queue_status.json'):
        read = document(root / name)
        if read:
            return read[0]
    return {}

def nonnegative_first(payload, keys):
    for key in keys:
        if key in payload:
            return count(payload[key])
    return None

def alive(payload):
    global used_bytes, used_files
    # Frozen launch receipts describe historical PIDs, never current processes.
    if archive_read_only:
        return False
    pid = payload.get('pid', payload.get('worker_pid'))
    ticks = payload.get('start_ticks', payload.get('worker_start_ticks'))
    if (type(pid) is not int or not 0 < pid <= 2147483647 or type(ticks) not in (int, str)
            or re.fullmatch(r'[0-9]{1,32}', str(ticks)) is None):
        return None
    if used_files >= LIMIT_FILES or used_bytes + 8192 > LIMIT_BYTES:
        raise Budget()
    check()
    try:
        path = pathlib.Path('/proc') / str(pid) / 'stat'
        with path.open('rb') as handle:
            raw = handle.read(8192)
        used_bytes += len(raw)
        used_files += 1
        value = raw.decode('ascii').rsplit(')', 1)[1].split()
        return value[0] not in ('Z', 'X') and value[19] == str(ticks)
    except (OSError, IndexError, UnicodeError):
        return False

def marker(root, name):
    try:
        safe(root / name)
        return True
    except FileNotFoundError:
        return False

def current_marker(root, name, identity):
    identity_time = safe(root / identity).st_mtime_ns
    try:
        info = safe(root / name)
        return info if info.st_mtime_ns >= identity_time else None
    except FileNotFoundError:
        return None

def terminal_marker(root, identity):
    found = []
    for name, current in (('FAILED', 'failed'), ('CANCELLED', 'cancelled')):
        info = current_marker(root, name, identity)
        if info is not None:
            found.append((info.st_mtime_ns, current))
    if not found:
        return None
    newest = max(timestamp for timestamp, current in found)
    states = {current for timestamp, current in found if timestamp == newest}
    return states.pop() if len(states) == 1 else 'unknown'

def active_status(current, state, payload):
    if current not in ('running', 'queued'):
        return current
    if payload.get('scheduler') == 'slurm':
        # A saved Slurm job number is not evidence that it remains in the live queue.
        return 'unknown'
    if alive(state) is True:
        return current
    pid = payload.get('scheduler_id')
    if payload.get('scheduler') == 'direct' and isinstance(pid, str) and re.fullmatch(
            r'[1-9][0-9]{0,9}', pid):
        if alive(dict(pid=int(pid), start_ticks=payload.get('scheduler_start_ticks'))) is True:
            return current
    return 'unknown'

def sha256(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]{64}', value) is not None

def campaign_plan_total(phase, original, runtime):
    original_total = nonnegative_first(original, ('expected_models','planned_models','model_count'))
    if phase.get('schema') != 'kyno.st2.reduce_seed9.phase.v1':
        phase_need(not any(key in phase for key in (
            'future_seeds', 'skipped_group_keys', 'retained_seed9_models')) and
            (phase.get('expected_models') is None or
             type(phase.get('expected_models')) is int and
             phase.get('expected_models') == original_total), 'unsupported_phase_plan')
        return None
    candidates = original.get('candidate_count')
    seeds = original.get('seeds')
    future = phase.get('future_seeds')
    phase_need(type(candidates) is int and 0 < candidates <= 100000 and
        isinstance(seeds, list) and 0 < len(seeds) <= 10000 and
        all(type(seed) is int and 0 <= seed <= 10**12 for seed in seeds) and
        len(set(seeds)) == len(seeds) and original.get('samples_per_seed') == 1 and
        type(original.get('samples_per_seed')) is int and
        isinstance(future, list) and future and
        all(type(seed) is int and 0 <= seed <= 10**12 for seed in future) and
        len(set(future)) == len(future) and set(future) < set(seeds) and
        type(phase.get('sample')) is int and phase.get('sample') == 0 and
        phase.get('preserve_existing_models') is True and
        type(phase.get('candidate_count')) is int and
        phase.get('candidate_count') == candidates and
        original_total == candidates * len(seeds), 'phase_plan_changed')
    if isinstance(runtime, dict):
        runtime_seeds = runtime.get('seeds', seeds)
        phase_need(isinstance(runtime_seeds, list) and
            all(type(seed) is int for seed in runtime_seeds) and runtime_seeds == seeds and
            runtime.get('samples_per_seed', 1) == 1 and
            type(runtime.get('samples_per_seed', 1)) is int,
            'phase_plan_changed')
    names = ('expected_models', 'uniform_9_seed_models', 'retained_seed9_models',
             'skipped_models', 'adopted_models', 'new_models')
    phase_need(all(type(phase.get(key)) is int and 0 <= phase[key] <= original_total
                   for key in names), 'phase_plan_changed')
    total = phase['expected_models']
    uniform = candidates * len(future)
    phase_need(total > 0 and phase['uniform_9_seed_models'] == uniform and
        total == uniform + phase['retained_seed9_models'] and
        total + phase['skipped_models'] == original_total and
        phase['adopted_models'] + phase['new_models'] == total and
        phase['retained_seed9_models'] <= min(phase['adopted_models'], original_total - uniform),
        'phase_plan_changed')
    return total

def campaign_latest(root, identity_sha, hint, original, provenance_root):
    cache = {}
    def phase_read(path):
        if path not in cache:
            is_completion = path.endswith('/completed.public.json')
            limit = LIMIT_BYTES if is_completion else LIMIT_FILE
            result = document(root / path, limit, completion=is_completion)
            if result is not None and is_completion:
                payload, digest = result
                fields = ('contract_sha256', 'campaign_contract_sha256', 'phase_contract_sha256',
                          'worker_sha256', 'passed', 'formal_models', 'model_count',
                          'completed_models', 'verified_models')
                result = ({key: payload[key] for key in fields if key in payload}, digest)
            cache[path] = result
            if cache[path] is None:
                try:
                    safe(root / path)
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError('phase_metadata_unreadable')
        return cache[path]
    def phase_file_sha(path):
        result = file_content(root / path)
        phase_need(result is not None, 'phase_binding_changed')
        return result[1]
    def phase_resume_roots():
        global entries, directories
        resume = root / 'resume'
        try:
            safe(resume, directory=True)
        except FileNotFoundError:
            return []
        children = []
        with os.scandir(resume) as listing:
            for number, entry in enumerate(listing):
                check()
                entries += 1
                if entries > LIMIT_ENTRIES:
                    raise Budget()
                phase_need(number < 128 and len(children) < 64, 'phase_scan_limit')
                is_directory = entry.is_dir(follow_symlinks=False)
                safe(resume / entry.name, directory=is_directory)
                if is_directory:
                    directories += 1
                    if directories > LIMIT_DIRS:
                        raise Budget()
                    children.append('resume/' + entry.name + '/audit')
        return sorted(children)
    resume_roots = phase_resume_roots()
    runtime_sha = identity_sha
    runtime = None
    if resume_roots:
        runtime_read = document(root / 'input/boltz/contract.json', LIMIT_BYTES, contract=True)
        if runtime_read is not None:
            runtime, runtime_sha = runtime_read
            phase_need(engine(runtime.get('engine')) == hint and
                runtime.get('held_submission_contract_sha256', identity_sha) == identity_sha,
                'phase_binding_changed')
    phases = campaign_phases(identity_sha, runtime_sha, provenance_root, phase_read,
        lambda: resume_roots, phase_file_sha)
    if not phases:
        return None
    _, _, phase_root, claim, contract_sha, phase_sha = phases[-1]
    plan_total = None
    if phase_sha is not None:
        phase = phase_read(phase_root.rsplit('/', 1)[0] + '/contract.public.json')[0]
        plan_total = campaign_plan_total(phase, original, runtime)
    if phase_root == 'audit/campaign_continuation_v1':
        repair_read = phase_read('audit/repair_v1/manifest.public.json')
        phase_need(repair_read is not None, 'phase_binding_changed')
        repair, repair_sha = repair_read
        phase_need(repair_sha == claim.get('repair_manifest_sha256') and
            repair.get('main_contract_sha256') == identity_sha and
            repair.get('server_root') == provenance_root, 'phase_binding_changed')
        bound_files = repair.get('files')
        phase_need(isinstance(bound_files, dict), 'phase_binding_changed')
        for path, fact in bound_files.items():
            relative = pathlib.PurePosixPath(path)
            phase_need(not relative.is_absolute() and '..' not in relative.parts and
                '\\' not in path and isinstance(fact, dict) and
                phase_file_sha(path) == fact.get('sha256'), 'phase_binding_changed')
        coordinator = 'audit/repair_v1/coordinator.py'
        phase_need(coordinator in bound_files and claim.get('coordinator_sha256') ==
            bound_files[coordinator].get('sha256'), 'phase_binding_changed')
    finished = phase_read(phase_root + '/finished.public.json')
    failed = phase_read(phase_root + '/failed.public.json')
    current = campaign_terminal(claim, contract_sha, phase_sha, None, finished, failed)
    completed = None
    if current != 'failed':
        completed = phase_read(phase_root + '/completed.public.json')
        current = campaign_terminal(claim, contract_sha, phase_sha, completed, finished, failed)
    state = finished[0] if finished else failed[0] if failed else claim or {}
    done = nonnegative_first(completed[0], ('formal_models','model_count','completed_models',
        'verified_models')) if current == 'completed' else None
    if current == 'unknown':
        for name in ('worker_started.public.json', 'started.public.json',
                     'execution_once.public.json'):
            started = phase_read(phase_root + '/' + name)
            if started and campaign_started_bound(started[0], claim, contract_sha, phase_sha):
                state = started[0]
                if alive(state) is True:
                    current = 'running'
                    break
    state = dict(state)
    state['_kyno_timing_key'] = hashlib.sha256(json.dumps(
        [identity_sha, runtime_sha, phase_root, contract_sha, phase_sha,
         state.get('pid'), state.get('start_ticks'), state.get('worker_pid'),
         state.get('worker_start_ticks')], sort_keys=True).encode()).hexdigest()
    return current, done, state, plan_total

def boltz_native(root, job, state, total, provenance_root):
    done = nonnegative_first(state, ('completed_models','sealed_models'))
    terminal = terminal_marker(root, 'job.json')
    if terminal is not None:
        return terminal, done, state
    identity_valid = (label(job.get('job_id')) and job.get('remote_job_dir') == provenance_root
                      and label(job.get('submission_token')) and sha256(job.get('script_sha256'))
                      and job.get('scheduler') in ('direct', 'slurm'))
    if not identity_valid:
        return 'unknown', done, state
    if marker(root, 'COMPLETED'):
        read = document(root / 'boltz_completion.json')
        exit_read = file_content(root / 'exit_code')
        if read is None or exit_read is None or exit_read[0].strip() != b'0':
            return 'unknown', None, state
        receipt = read[0]
        seed, samples = job.get('seed'), count(job.get('diffusion_samples'))
        bindings = ('job_id','remote_job_dir','submission_token','script_sha256',
                    'seed','diffusion_samples')
        verified = count(receipt.get('verified_model_count'))
        candidates = count(receipt.get('candidate_count'))
        per_candidate = count(receipt.get('sample_count_per_candidate'))
        valid = (receipt.get('schema') == 'kyno.boltz.seed_completion.v1'
                 and receipt.get('passed') is True and receipt.get('job_bound') is True
                 and all(key in job and key in receipt and receipt[key] == job[key]
                         and type(receipt[key]) is type(job[key]) for key in bindings)
                 and (seed is None or type(seed) is int)
                 and samples is not None and samples > 0
                 and total is not None and total > 0 and verified == total
                 and count(job.get('expected_models')) == total
                 and candidates is not None and candidates > 0 and per_candidate == samples
                 and candidates * samples == verified
                 and date(receipt.get('verified_at')) is not None
                 and sha256(receipt.get('input_manifest_sha256'))
                 and sha256(receipt.get('model_manifest_sha256')))
        if not valid:
            return 'unknown', None, state
        return 'completed', verified, dict(updated_at=receipt['verified_at'])
    if job.get('scheduler') == 'direct' and job.get('status') == 'submitted':
        pid = job.get('scheduler_id')
        if isinstance(pid, str) and re.fullmatch(r'[1-9][0-9]{0,9}', pid):
            if alive(dict(pid=int(pid), start_ticks=job.get('scheduler_start_ticks'))) is True:
                pending = current_marker(root, 'PENDING', 'job.json') is not None
                return ('queued' if pending else 'running'), done, state
    # Submitted is a historical launch claim, not proof of a live process or queue entry.
    return 'unknown', done, state

def revision_summary(root, hint, identity_sha, name):
    index_path = root / 'task-plan/index.public.json'
    index_read = document(index_path, contract=True)
    if index_read is None:
        return None
    revision_roots.add((hint, str(root)))
    bindings = {index_path: index_read[1]}
    def read_fact(fact):
        fact = plan_fact(fact)
        path = root / fact['path']
        content = document(path, contract=True)
        if content is None or content[1] != fact['sha256'] or safe(path).st_size != fact['bytes']:
            raise ValueError('plan_changed')
        bindings[path] = content[1]
        return content[0]
    resolved = load_plan_revisions(index_read[0], read_fact, identity_sha, hint, None)
    plan = resolved['plan']
    progress_path = root / ('task-plan/revisions/' + plan['revision_id'] + '/progress.public.json')
    progress_read = document(progress_path, contract=True)
    current, done, updated = 'queued', None, None
    if progress_read is not None:
        state = progress_read[0]
        if (set(state) != {'schema','revision_id','plan_sha256','status','groups','actual_models',
                          'expected_models','passed'} or state['schema'] != PLAN_PROGRESS_SCHEMA
                or state['revision_id'] != plan['revision_id']
                or state['plan_sha256'] != resolved['plan_sha256']
                or state['expected_models'] != plan['expected_models']
                or type(state['actual_models']) is not int
                or not 0 <= state['actual_models'] <= plan['expected_models']
                or state['status'] not in {'pending','running','paused','failed','completed'}
                or type(state['passed']) is not bool or not isinstance(state['groups'], list)
                or state['passed'] != (state['status'] == 'completed')
                or (state['status'] == 'completed'
                    and state['actual_models'] != plan['expected_models'])):
            raise ValueError('plan_progress')
        for fact in state['groups']:
            plan_fact(fact)
        if len({fact['path'] for fact in state['groups']}) != len(state['groups']):
            raise ValueError('plan_progress')
        current = 'queued' if state['status'] == 'pending' else state['status']
        done = state['actual_models']
        updated = datetime.datetime.fromtimestamp(
            safe(progress_path).st_mtime, datetime.timezone.utc).isoformat()
        bindings[progress_path] = progress_read[1]
    for path, digest in bindings.items():
        content = file_content(path, contract=True)
        if content is None or content[1] != digest:
            raise ValueError('plan_changed')
    return dict(engine=hint, name=name, remote_root=str(root), child_job_ids=[],
                status=current, total_models=plan['expected_models'], completed_models=done,
                created_at=None, updated_at=updated, source='campaign',
                timing_key=resolved['plan_sha256'])

def inspect(root, hint):
    # Physical location is used for every read; the original root is identity only.
    # First explicit discovery may establish a pin. Later polls supply that pin.
    global archive_read_only
    location = archive_location(root, request.get('archive_pins', {}).get(str(root), ''))
    prior_read_only = archive_read_only
    archive_read_only = location['read_only']
    try:
        item = inspect_task(pathlib.Path(location['physical_root']), hint,
                            location['provenance_root'])
    finally:
        archive_read_only = prior_read_only
    if item is not None and location['read_only']:
        item['archive_sha256'] = location['archive_sha256']
        if item['status'] in ('running', 'queued', 'held'):
            item['status'] = 'unknown'
    return item

def inspect_task(root, hint, provenance_root):
    safe(root, directory=True)
    original_name = pathlib.Path(provenance_root).name
    identity = None
    kind = 'native'
    payload = {}
    for name in ('contract.public.json', 'contract.json', '.kyno-submission.json',
                 'binding.json', 'manifest.json', 'job.json', 'input_receipt.json'):
        path = root / name
        try:
            safe(path)
        except FileNotFoundError:
            continue
        is_contract = name in ('contract.public.json', 'contract.json')
        contract_limit = LIMIT_BYTES if is_contract else LIMIT_FILE
        read = document(path, contract_limit, contract=is_contract)
        if read is None:
            if hint == 'auto':
                warn('部分任务摘要过大，引擎尚未确定；可通过具体任务路径查看')
                return None
            return dict(engine=hint, name=original_name, remote_root=str(root), child_job_ids=[],
                        status='unknown', total_models=None, completed_models=None,
                        created_at=None, updated_at=None, source='native')
        payload, digest = read
        def source_document(relative_path):
            # The shared schema adapter requests one fixed, root-pinned runtime.
            if relative_path != 'runtime/b2/contract.json':
                raise ValueError('source_identity_binding')
            result = document(root / relative_path, contract=True)
            if result is None:
                return None
            return result[0], result[1], safe(root / relative_path).st_size
        found = source_identity_engine(payload, provenance_root, source_document)
        if is_contract and found is None and not source_sealed_batch(payload):
            continue
        if (payload.get('implementation') ==
                'official_native_Boltz_CLI_with_native_score_CUDA_Graph'):
            found = 'boltz2'
        if payload.get('score_definition') == 'openfold3_native_f16647af_protein_v1':
            found = 'openfold3'
        if hint == 'auto':
            if not found:
                found = engine(payload.get('engine'))
            if not found:
                continue
            hint = found
        if found and found != hint:
            warn('部分目录的引擎与配置不符，已跳过')
            return None
        identity = name
        if name.startswith('contract'):
            if found is None:
                warn('部分合同缺少引擎证据，未猜测任务类型')
                return None
            kind = 'campaign'
        elif name == 'input_receipt.json' and found == 'openfold3':
            kind = 'openfold3'
        break
    if identity is None:
        return None
    if hint == 'boltz2' and kind == 'native' and identity != 'job.json':
        read = document(root / 'job.json')
        if read:
            payload, digest = read
            found = engine(payload.get('engine'))
            if found is not None and found != hint:
                raise ValueError('engine_binding')
    for key in ('server_root','canonical_server_root','remote_job_dir','job_dir'):
        if key in payload and payload[key] != provenance_root:
            raise ValueError('root_binding')
    task_name = label(payload.get('task_name'), label(payload.get('task_id'),
                     label(payload.get('job_name'), label(payload.get('job_id'), original_name))))
    if source_model_folders(payload):
        total = count(payload.get('models'))
        done, current = None, 'unknown'
        progress = document(root / 'audit/progress.json')
        if progress and total and progress[0].get('total') == total:
            reported = count(progress[0].get('verified'))
            if reported is not None and reported <= total:
                done = reported
        finished = document(root / 'audit/finished.json')
        if finished:
            final = finished[0]
            if (not total or final.get('passed') is not True or final.get('contract_sha256') != digest
                    or type(final.get('native_exit')) is not int or final['native_exit'] != 0
                    or count(final.get('verified')) != total
                    or count(final.get('candidates')) != payload.get('candidates')):
                raise ValueError('terminal_binding_changed')
            index = file_content(root / 'audit/source_index.json', contract=True)
            if index is None or index[1] != final.get('index_sha256'):
                raise ValueError('terminal_binding_changed')
            current, done = 'completed', total
        return dict(engine=found, name=task_name, remote_root=str(root), child_job_ids=[],
                    status=current, total_models=total, completed_models=done,
                    created_at=None, updated_at=None, source='campaign')
    if payload.get('schema') in SOURCE_BOLTZ_CAMPAIGNS:
        # Metadata-only: do not enumerate models or read private candidate inputs
        # merely to update the task list. Completed counts come from the score sync.
        runtime, runtime_sha, _ = source_document('runtime/b2/contract.json')
        def dog_read(path):
            relative = pathlib.PurePosixPath(path)
            if relative.is_absolute() or '..' in relative.parts or '\\' in path:
                raise ValueError('phase_path')
            value = document(root / path, contract=True)
            if value is None:
                try:
                    safe(root / path)
                except FileNotFoundError:
                    return None
                raise ValueError('phase_metadata_unreadable')
            return value
        def dog_sha(path):
            relative = pathlib.PurePosixPath(path)
            if relative.is_absolute() or '..' in relative.parts or '\\' in path:
                raise ValueError('phase_path')
            value = file_content(root / path, contract=True)
            if value is None:
                raise ValueError('phase_binding_changed')
            return value[1]
        latest = dog_phase_state(payload, digest, runtime, runtime_sha, provenance_root,
                                 dog_read, dog_sha, alive)
        terminal = latest['completed'] or {}
        return dict(engine=found, name=task_name, remote_root=str(root), child_job_ids=[],
                    status=latest['status'], total_models=payload['expected_models'],
                    completed_models=(terminal.get('formal_models')
                                      if latest['status'] == 'completed' else None),
                    created_at=None, updated_at=date(terminal.get('utc')), source='campaign',
                    timing_key=hashlib.sha256(json.dumps(
                        [digest, latest['phase'], latest['worker_sha256']],
                        sort_keys=True).encode()).hexdigest())
    if source_sealed_batch(payload):
        directory = root / 'audit'
        try:
            safe(directory, directory=True)
        except FileNotFoundError:
            directory = None
        unused_output, audit_root, resume = batch_layout(
            payload, digest, lambda p: document(root / p, contract=True), batch_phase_names(directory))
        total = count(payload['identity'].get('expected_models'))
        if not total:
            raise ValueError('invalid_expected_models')
        complete = document(root / audit_root / 'completed.public.json', contract=True)
        finish = document(root / audit_root / 'finished.public.json')
        current, done, updated = 'unknown', None, None
        if complete:
            terminal, terminal_sha = complete
            if (terminal.get('passed') is not True or terminal.get('contract_sha256') != digest
                    or terminal.get('formal_models') != total
                    or (resume is None and terminal.get('expected_models') != total)
                    or (resume is not None and (terminal.get('plan_sha256') != resume[2]
                        or resume[1].get('expected_models') != total))):
                raise ValueError('terminal_binding_changed')
            done, updated = total, date(terminal.get('utc'))
            if finish:
                end = finish[0]
                if (end.get('passed') is not True or type(end.get('exit_code')) is not int
                        or end['exit_code'] != 0 or end.get('completed_sha256') != terminal_sha):
                    raise ValueError('terminal_binding_changed')
                current = 'completed'
        else:
            def read_state(path):
                return document(root / path)
            started = batch_run_owner(audit_root, digest, resume, read_state)
            if started and alive(started) is True:
                current = 'running'
            progress = document(root / audit_root / 'progress.public.json')
            if progress:
                value = progress[0]
                n = count(value.get('formal_models'))
                if ((started or value.get('contract_sha256') == digest)
                        and batch_record_matches(value, digest, resume)
                        and count(value.get('expected_models')) == total and n is not None and n <= total):
                    done, updated = n, date(value.get('utc'))
            if finish:
                end = finish[0]
                if (end.get('passed') is False and type(end.get('exit_code')) is int
                        and end['exit_code'] != 0):
                    current, updated = 'failed', date(end.get('utc')) or updated
                else:
                    current = 'unknown'
            else:
                failure = batch_failure(audit_root, digest, resume, read_state)
                if failure:
                    current, updated = 'failed', date(failure.get('utc')) or updated
        return dict(engine=found, name=task_name, remote_root=str(root), child_job_ids=[],
                    status=current, total_models=total, completed_models=done,
                    created_at=None, updated_at=updated, source='campaign',
                    timing_key=hashlib.sha256((digest + '/' + audit_root).encode()).hexdigest())
    try:
        summary = revision_summary(root, hint, digest, task_name)
        if summary is not None:
            return summary
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        revision_roots.add((hint, str(root)))
        warn('部分参数版本尚未核验，任务状态待确认')
        return dict(engine=hint, name=task_name, remote_root=str(root), child_job_ids=[],
                    status='unknown', total_models=None, completed_models=None,
                    created_at=None, updated_at=None, source='campaign')
    state = state_document(root)
    total = nonnegative_first(payload, ('expected_models','planned_models','model_count'))
    done = None
    current = 'unknown'
    phase_authoritative = False
    if kind == 'campaign':
        receipt = payload.get('status_receipt')
        if isinstance(receipt, str) and receipt and '\\' not in receipt:
            relative = pathlib.PurePosixPath(receipt)
            if relative.is_absolute() or '..' in relative.parts:
                raise ValueError('receipt_path')
            read = document(root / receipt)
            state = read[0] if read else {}
        if state.get('contract_sha256', state.get('campaign_contract_sha256')) == digest:
            current = status(state.get('status'))
            done = nonnegative_first(state, ('sealed_models','completed_models','verified_models'))
            if current == 'completed' and not (state.get('passed') is True and
                    state.get('exit_code', state.get('worker_exit_code')) == 0):
                current = 'unknown'
        else:
            state = {}
        try:
            latest = campaign_latest(root, digest, hint, payload, provenance_root)
        except (OSError, ValueError, TypeError, KeyError, UnicodeError):
            warn('部分续算回执不可核验，任务状态未知')
            latest = ('unknown', None, {}, None)
        if latest is not None:
            phase_authoritative = True
            current, latest_done, state, latest_total = latest
            if latest_total is not None:
                total = latest_total
            if current == 'completed' or latest_done is not None:
                done = latest_done
    elif hint == 'openfold3' and kind == 'openfold3':
        if (isinstance(payload.get('spec_sha256'), str) and
                len(payload['spec_sha256']) == 64 and
                all(value in '0123456789abcdef' for value in payload['spec_sha256']) and
                state.get('spec_sha256') == payload['spec_sha256']):
            current = status(state.get('status'))
            done = count(state.get('completed_models'))
            if total != count(state.get('planned_models')):
                total, done, current = None, None, 'unknown'
            if current == 'completed' and state.get('exit_code') != 0:
                current = 'unknown'
        else:
            state = {}
    elif hint == 'boltz2' and kind == 'native':
        declared_id = payload.get('job_id', payload.get('task_id'))
        if declared_id is not None and state.get('job_id', declared_id) != declared_id:
            raise ValueError('state_binding')
        current, done, state = boltz_native(root, payload, state, total, provenance_root)
    else:
        declared_id = payload.get('job_id', payload.get('task_id'))
        if declared_id is not None and state.get('job_id', declared_id) != declared_id:
            raise ValueError('state_binding')
        current = status(state.get('status'))
        done = nonnegative_first(state, ('completed_models','sealed_models'))
        if total is None:
            total = nonnegative_first(state, ('planned_models','expected_models','total_models'))
        if hint == 'esmfold2':
            manifest = document(root / 'manifest.json')
            binding = document(root / 'binding.json')
            if (manifest and binding and binding[0].get('engine') == 'esmfold2' and
                    binding[0].get('job_manifest_file_sha256') == manifest[1] and
                    binding[0].get('job_id') == manifest[0].get('job_id')):
                record_count = count(manifest[0].get('record_count'))
                params = manifest[0].get('parameters', {})
                samples = (count(params.get('num_diffusion_samples'))
                           if isinstance(params,dict) else None)
                if record_count is not None and samples is not None:
                    total = count(record_count * samples)
                payload = manifest[0]
            else:
                total, done, current = None, None, 'unknown'
    if not phase_authoritative and not (hint == 'boltz2' and kind == 'native'):
        if current in ('running', 'queued', 'unknown'):
            terminal = terminal_marker(root, identity)
            if terminal is not None:
                current = terminal
        current = active_status(current, state, payload)
    if total is not None and done is not None and done > total:
        done, current = None, 'unknown'
        warn('部分数量与计划不一致，未显示为完成', False)
    if current == 'completed' and (total is None or done != total):
        current = 'unknown'
    return dict(engine=hint, name=task_name, remote_root=str(root),
                child_job_ids=([label(payload.get('job_id'), original_name)]
                               if kind == 'native' else []),
                status=current, total_models=total, completed_models=done,
                created_at=date(payload.get('submitted_at', payload.get('created_at'))),
                updated_at=date(state.get('updated_at', state.get('utc'))), source=kind,
                timing_key=hashlib.sha256(json.dumps(
                    [digest, state.get('_kyno_timing_key'), state.get('pid'),
                     state.get('start_ticks'), state.get('worker_pid'),
                     state.get('worker_start_ticks')], sort_keys=True).encode()).hexdigest())

def gateway(root, hint, allowed):
    global used_bytes, used_files
    for relative in ('job-api.sqlite3', 'state/job-api.sqlite3'):
        path = root / relative
        try:
            before = safe(path)
        except FileNotFoundError:
            continue
        # Avoid shared-memory bookkeeping and incomplete snapshots of active WAL databases.
        if any(pathlib.Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal')):
            warn('正在更新的任务索引暂未读取')
            continue
        if before.st_size > LIMIT_BYTES:
            warn('大型任务索引未读取，请使用具体任务根')
            continue
        if used_files >= LIMIT_FILES or used_bytes + before.st_size > LIMIT_BYTES:
            raise Budget()
        used_files += 1
        used_bytes += before.st_size
        connection = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=1)
        pending_rows, pending_blocked = {}, set()
        try:
            connection.execute('PRAGMA query_only=ON')
            connection.set_progress_handler(lambda: 1 if time.monotonic() >= deadline else 0, 500)
            columns = {row[1] for row in connection.execute('PRAGMA table_info(jobs)')}
            names = ['engine','job_name','canonical_job','native_bindings','planned_model_count',
                     'status','submitted_at','updated_at']
            if not set(names) <= columns:
                continue
            selected = ["CASE WHEN length(native_bindings)<=65536 "
                        "THEN native_bindings ELSE NULL END"
                        if name == 'native_bindings' else name for name in names]
            query = 'SELECT ' + ','.join(selected) + ' FROM jobs LIMIT 1001'
            for index, row in enumerate(connection.execute(query)):
                check()
                if index == 1000:
                    warn('任务索引超过读取上限，请缩小目录范围')
                    break
                eng, name, root_path, raw, planned, current, created, updated = row
                if engine(eng) != hint or not isinstance(root_path, str):
                    continue
                task_root = pathlib.Path(root_path)
                if not any(task_root == base or base in task_root.parents for base in allowed):
                    continue
                safe(task_root, directory=True)
                if not isinstance(raw, str) or len(raw) > LIMIT_FILE:
                    bindings = []
                else:
                    bindings = json.loads(raw, object_pairs_hook=pairs)
                if not isinstance(bindings, list) or len(bindings) > 10000:
                    raise ValueError('bindings')
                children = []
                child_roots = []
                for binding in bindings:
                    if not isinstance(binding, dict):
                        raise ValueError('binding')
                    child_id = label(binding.get('job_id'))
                    if child_id and child_id not in children:
                        children.append(child_id)
                    output = binding.get('output_root')
                    if isinstance(output, str) and pathlib.PurePosixPath(output).name == 'output':
                        candidate = pathlib.Path(output).parent
                        if any(candidate == base or base in candidate.parents for base in allowed):
                            pending_blocked.add((hint, str(candidate)))
                            if child_id:
                                child_roots.append((child_id, candidate))
                total = count(planned)
                state = status(current)
                if state in ('running', 'queued'):
                    live = []
                    for child_id, child_root in child_roots:
                        child = inspect(child_root, hint)
                        if child is not None and child_id in child['child_job_ids']:
                            live.append(child['status'])
                    state = ('running' if 'running' in live else
                             'queued' if 'queued' in live else 'unknown')
                # This is a parent queue claim, not an independent recount of all result files.
                done = total if state == 'completed' and bindings and total else None
                if state == 'completed' and done is None:
                    state = 'unknown'
                pending_rows[(hint,str(task_root))] = dict(
                    engine=hint,name=label(name,task_root.name),
                    remote_root=str(task_root),child_job_ids=children,status=state,
                    total_models=total,completed_models=done,created_at=date(created),
                    updated_at=date(updated),source='gateway')
                if len(set(rows) | set(pending_rows)) >= LIMIT_COLLECTIONS:
                    warn('已达到任务集合读取上限，请缩小目录范围')
                    break
        finally:
            connection.close()
        after = safe(path)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            raise ValueError('changed_index')
        rows.update(pending_rows)
        blocked.update(pending_blocked)

def scan(start, hint, exact=False):
    global entries, directories
    pending = [(start, 0)]
    while pending:
        check()
        path, depth = pending.pop()
        key = (hint, str(path))
        if key in visited:
            continue
        if key in blocked and key not in rows:
            continue
        visited.add(key)
        directories += 1
        if directories > LIMIT_DIRS:
            raise Budget()
        try:
            item = inspect(path, hint)
            if item is not None:
                key = (item['engine'], str(path))
                if key not in rows or key in revision_roots:
                    rows[key] = item
                if len(rows) >= LIMIT_COLLECTIONS:
                    raise Budget()
                continue
            if exact:
                warn('部分已关联地址缺少可读取的任务摘要')
                continue
            if depth >= 3:
                warn('部分子目录超过发现深度，请添加更具体的任务根')
                continue
            with os.scandir(path) as children:
                for child in children:
                    entries += 1
                    if entries > LIMIT_ENTRIES:
                        raise Budget()
                    if child.name.startswith('.') or child.name.casefold() in SKIP:
                        continue
                    if not child.is_symlink() and child.is_dir(follow_symlinks=False):
                        pending.append((pathlib.Path(child.path), depth + 1))
        except (OSError, ValueError, TypeError, KeyError, UnicodeError):
            warn('部分目录或元数据不可读取，已保留其余任务')


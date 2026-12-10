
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

import hashlib, json, os, re, stat, sys, time
from pathlib import Path

class Fault(Exception):
    pass

def need(ok, message):
    if not ok:
        raise Fault(message)

def relative(value, empty=False):
    need(isinstance(value, str) and len(value) <= 4096 and
         (value or empty) and not value.startswith('/') and
         '\\' not in value and ':' not in value and
         all(ord(c) >= 32 for c in value) and
         (not value or all(x not in ('', '.', '..') for x in value.split('/'))), 'unsafe_path')
    return value

def absolute(value):
    need(isinstance(value, str) and value.startswith('/') and value != '/' and
         len(value) <= 4096, 'unsafe_path')
    relative(value[1:])
    return value

def safe_stat(info):
    need(not stat.S_ISLNK(info.st_mode) and
         not getattr(info, 'st_file_attributes', 0) & 0x400, 'unsafe_path')

class Directory:
    def __init__(self, path, fd=None, budget=None, provenance_root=None):
        self.path = Path(path)
        self.fd = fd
        self.budget = budget
        self.provenance_root = str(path) if provenance_root is None else provenance_root
        if os.name == 'posix' and fd is None:
            current = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
            try:
                for part in self.path.parts[1:]:
                    following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                        dir_fd=current)
                    os.close(current)
                    current = following
                self.fd = current
            except BaseException:
                os.close(current)
                raise
        elif os.name != 'posix':
            for part in (self.path, *self.path.parents):
                safe_stat(part.lstat())
            need(self.path.is_dir(), 'missing_path')

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        self.close()

    def info(self, name):
        relative(name)
        need('/' not in name, 'unsafe_path')
        if self.fd is not None:
            return os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        return (self.path / name).lstat()

    def child(self, name):
        safe_stat(self.info(name))
        if self.fd is not None:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
            return Directory(self.path / name, fd, self.budget,
                             self.provenance_root + '/' + name)
        return Directory(self.path / name, budget=self.budget,
                         provenance_root=self.provenance_root + '/' + name)

    def names(self):
        return os.scandir(self.fd if self.fd is not None else self.path)

    def read(self, name, maximum=2*1024*1024):
        before = self.info(name)
        safe_stat(before)
        need(stat.S_ISREG(before.st_mode), 'unsafe_path')
        need(before.st_size <= maximum, 'metadata_limit')
        if self.budget is not None:
            need(before.st_size <= self.budget['remaining'], 'metadata_budget')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        fd = (os.open(name, flags, dir_fd=self.fd) if self.fd is not None else
              os.open(self.path / name, flags))
        with os.fdopen(fd, 'rb') as handle:
            opened = os.fstat(handle.fileno())
            need((opened.st_dev, opened.st_ino) == (before.st_dev, before.st_ino), 'file_changed')
            content = handle.read(maximum + 1)
            after = os.fstat(handle.fileno())
        need(len(content) <= maximum, 'metadata_limit')
        need((opened.st_size, opened.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
             and len(content) == after.st_size, 'file_changed')
        current = self.info(name)
        safe_stat(current)
        need((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) ==
             (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns), 'file_changed')
        if self.budget is not None:
            self.budget['remaining'] -= len(content)
        return content

    def subdir(self, path):
        relative(path, empty=True)
        if not path:
            if self.fd is not None:
                return Directory(self.path, os.dup(self.fd), self.budget, self.provenance_root)
            return Directory(self.path, budget=self.budget, provenance_root=self.provenance_root)
        current = self.subdir('')
        try:
            for part in path.split('/'):
                following = current.child(part)
                current.close()
                current = following
            return current
        except BaseException:
            current.close()
            raise

    def read_path(self, path, maximum=2*1024*1024):
        parts = relative(path).split('/')
        with self.subdir('/'.join(parts[:-1])) as parent:
            return parent.read(parts[-1], maximum)

    def identity_document(self, path):
        parts = relative(path).split('/')
        with self.subdir('/'.join(parts[:-1])) as parent:
            name = parts[-1]
            before = parent.info(name)
            safe_stat(before)
            need(stat.S_ISREG(before.st_mode), 'unsafe_path')
            need(before.st_size <= SOURCE_IDENTITY_FILE_LIMIT, 'metadata_limit')
            if self.budget is not None:
                need(before.st_size <= self.budget['remaining'], 'metadata_budget')
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
            fd = (os.open(name, flags, dir_fd=parent.fd) if parent.fd is not None else
                  os.open(parent.path / name, flags))
            def signature(info):
                return (info.st_dev, info.st_ino, info.st_size,
                        info.st_mtime_ns, info.st_ctime_ns)
            with os.fdopen(fd, 'rb') as handle:
                opened = os.fstat(handle.fileno())
                need(signature(opened) == signature(before), 'file_changed')
                total = 0
                def chunks():
                    nonlocal total
                    while True:
                        if self.budget is not None:
                            need(time.monotonic() <= self.budget.get('deadline', float('inf')),
                                 'metadata_budget')
                        chunk = handle.read(min(65536, SOURCE_IDENTITY_FILE_LIMIT + 1 - total))
                        if not chunk:
                            break
                        total += len(chunk)
                        need(total <= SOURCE_IDENTITY_FILE_LIMIT, 'metadata_limit')
                        if self.budget is not None:
                            self.budget['remaining'] -= len(chunk)
                            need(self.budget['remaining'] >= 0, 'metadata_budget')
                        yield chunk
                try:
                    payload, digest = source_identity_project(chunks())
                except (ValueError, UnicodeError, RecursionError):
                    raise Fault('metadata_invalid') from None
                after = os.fstat(handle.fileno())
                need(signature(opened) == signature(after) and total == after.st_size,
                     'file_changed')
            current = parent.info(name)
            safe_stat(current)
            need(signature(after) == signature(current), 'file_changed')
            return payload, digest, total

def document(directory, path):
    payload, digest, _ = directory.identity_document(path)
    return payload, digest

def engine_name(value):
    return result_engine(value)

def evidence(directory):
    choices = []
    candidates = ('contract.public.json', 'contract.json', 'binding.json',
                  'private_input/spec.json', '.kyno-submission.json', 'manifest.json',
                  'job.json', 'input/request.json', 'request.json')
    for name in candidates:
        try:
            payload, digest = document(directory, name)
        except FileNotFoundError:
            continue
        try:
            engine = source_identity_engine(payload, directory.provenance_root,
                                            directory.identity_document)
        except (ValueError, TypeError, KeyError):
            raise Fault('metadata_invalid') from None
        if engine is None and name == 'private_input/spec.json':
            params = payload.get('parameters')
            inputs = payload.get('input')
            if (isinstance(params, dict) and 'recycling_steps' in params and
                type(params.get('seed_count')) is int and isinstance(inputs, dict) and
                isinstance(inputs.get('records'), list)):
                engine = 'openfold3'
        if engine:
            choices.append(dict(engine=engine, identity_path=name, identity_sha256=digest))
    need(len({x['engine'] for x in choices}) <= 1, 'engine_conflict')
    need(choices, 'engine_unknown')
    return choices[0]

def emit(value):
    text = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
    need(len(text.encode()) <= globals().get('RESPONSE_LIMIT', 4*1024*1024), 'response_limit')
    print(text)

def dispatch(handler):
    try:
        emit(handler(json.loads(sys.argv[1])))
    except Fault as exc:
        print(json.dumps({'error': str(exc)}))
        raise SystemExit(1)
    except FileNotFoundError:
        print('{"error":"missing_path"}')
        raise SystemExit(1)
    except PermissionError:
        print('{"error":"permission_denied"}')
        raise SystemExit(1)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print('{"error":"unsafe_path"}')
        raise SystemExit(1)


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


import math as _interface_math
import re as _interface_re


def _interface_sha(value):
    return isinstance(value, str) and _interface_re.fullmatch("[0-9a-f]{64}", value) is not None


def _interface_chain(value):
    return (isinstance(value, str) and 0 < len(value) <= 256
            and all(ord(char) >= 32 for char in value))


def _interface_number(value):
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if _interface_math.isfinite(number) and 0 <= number <= 1 else None


def valid_interface_evidence(evidence):
    if not isinstance(evidence, dict) or set(evidence) != {
        "mapping_status", "source_sha256", "chain_sequence_sha256", "pair_iptm"
    }:
        return False
    if evidence["mapping_status"] != "verified" or not _interface_sha(evidence["source_sha256"]):
        return False
    chains = evidence["chain_sequence_sha256"]
    pairs = evidence["pair_iptm"]
    if (not isinstance(chains, dict) or not 2 <= len(chains) <= 128
            or not all(_interface_chain(k) and _interface_sha(v) for k, v in chains.items())
            or not isinstance(pairs, dict) or not pairs or set(pairs) - set(chains)):
        return False
    for values in pairs.values():
        if not isinstance(values, dict) or set(values) - set(chains):
            return False
        if any(v is not None and _interface_number(v) is None for v in values.values()):
            return False
    return True


def collection_interface_evidence(engine, scores, score_sha256, candidate, item):
    """Return native directed ipTM only when the explicit chain proof closes.

    ``candidate`` is already bound to the formal input by the collection reader;
    ``item`` is from its verified model receipt. Missing native pair metrics (in
    particular current OpenFold3 scalar-only scores) remain unsupported.
    """
    if (not isinstance(scores, dict) or not isinstance(candidate, dict)
            or not isinstance(item, dict) or not _interface_sha(score_sha256)):
        return None
    chains = candidate.get("chains")
    if not isinstance(chains, list) or not 2 <= len(chains) <= 128:
        return None
    expected = {}
    for chain in chains:
        if not isinstance(chain, dict):
            return None
        name, sha = chain.get("chain_id"), chain.get("sequence_sha256")
        if not _interface_chain(name) or not _interface_sha(sha) or name in expected:
            return None
        expected[name] = sha

    if engine == "boltz2":
        proof = item.get("actual_chain_verification")
        processed = item.get("processed_input_verification")
        if not isinstance(processed, dict):
            return None
        index_to_chain = processed.get("chain_index_to_name")
        matrix = scores.get("pair_chains_iptm")
        if (not isinstance(index_to_chain, dict) or not isinstance(matrix, dict)
                or len(index_to_chain) != len(expected)
                or any(not isinstance(k, str) or not k.isascii() or not k.isdigit()
                       for k in index_to_chain)
                or any(not isinstance(v, str) for v in index_to_chain.values())
                or set(index_to_chain.values()) != set(expected)
                or set(matrix) != set(index_to_chain)
                or any(not isinstance(row, dict) or set(row) != set(index_to_chain)
                       for row in matrix.values())):
            return None
        pairs = {
            name: {other: _interface_number(matrix[index][second])
                   for second, other in index_to_chain.items() if name != other}
            for index, name in index_to_chain.items()
        }
    elif engine in ("af3", "esmfold2"):
        if engine == "af3":
            if item.get("native_token_order_verified") is not True:
                return None
            proof = item.get("actual_chain_proof")
            order = item.get("chain_order")
            matrix = scores.get("chain_pair_iptm")
        else:
            if scores.get("raw_tensor_roundtrip_equal") is not True:
                return None
            proof = scores.get("actual_cif_chain_sequences")
            order = scores.get("pair_matrix_chain_order")
            matrix = scores.get("pair_chain_iptm")
        if (not isinstance(order, list) or len(order) != len(expected)
                or any(not isinstance(name, str) for name in order)
                or set(order) != set(expected)
                or not isinstance(matrix, list) or len(matrix) != len(order)
                or any(not isinstance(row, list) or len(row) != len(order) for row in matrix)):
            return None
        pairs = {
            name: {other: _interface_number(matrix[first][second])
                   for second, other in enumerate(order) if name != other}
            for first, name in enumerate(order)
        }
    else:
        return None
    if (not isinstance(proof, dict) or set(proof) != set(expected)
            or any(not isinstance(proof[name], dict)
                   or proof[name].get("sequence_sha256") != sha for name, sha in expected.items())):
        return None
    return dict(mapping_status="verified", source_sha256=score_sha256,
                chain_sequence_sha256=expected, pair_iptm=pairs)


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


COMPLETION_DOCUMENT_LIMIT = 256 * 1024 * 1024
COMPLETION_REQUEST_LIMIT = 512 * 1024 * 1024


def completion_fields(path):
    times = {'utc', 'updated_utc', 'finished_utc', 'started_utc'}
    if path.endswith('/completed.public.json'):
        return times | {'passed', 'formal_models', 'model_count', 'models',
                        'finished_sha256', 'actual_verification_sha256',
                        'contract_sha256', 'mode', 'native_models', 'parameters',
                        'model_manifest_sha256'}
    if path.endswith('/finished.public.json'):
        return times | {'passed', 'worker_exit_code', 'exit_code', 'completed_sha256'}
    if path.endswith('/audit/saved_artifacts_verified.public.json'):
        return {'passed', 'contract_sha256', 'seals'}
    if path.endswith('/results/models.json'):
        return {'models'}
    if path.endswith('/whole_chunk_seed_verified.json'):
        return {'contract_sha256', 'mode', 'native_models'}
    if '/seeds/' in path and path.endswith('.verified.public.json'):
        return {'passed', 'models'}
    return None


def completion_stamp(info):
    safe_stat(info)
    need(stat.S_ISREG(info.st_mode), 'unsafe_path')
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def collection_completion(directory, path, selected):
    """Read all original bytes, retaining only fields used by the adapter.

    A separate byte budget bounds audit IO without consuming the small score
    page budget. Cache only within this request, after checking the exact file
    identity again; nothing is written to the server or reused across requests.
    """
    parts = relative(path).split('/')
    budget = directory.budget if directory.budget is not None else {}
    cache = budget.setdefault('completion_cache', {})
    key = (str(directory.path), path, tuple(sorted(selected)))
    with directory.subdir('/'.join(parts[:-1])) as parent:
        name = parts[-1]
        before = completion_stamp(parent.info(name))
        # POSIX ctime detects a same-size rewrite even when mtime is restored.
        # Windows ctime is creation time, so always reread there.
        cached = cache.get(key) if os.name == 'posix' else None
        if cached is not None:
            need(cached[0] == before, 'file_changed')
            return cached[1]
        need(before[2] <= COMPLETION_DOCUMENT_LIMIT, 'metadata_limit')
        remaining = budget.setdefault('completion_remaining', COMPLETION_REQUEST_LIMIT)
        need(before[2] <= remaining, 'metadata_budget')
        budget['completion_remaining'] -= before[2]
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        fd = (os.open(name, flags, dir_fd=parent.fd) if parent.fd is not None
              else os.open(parent.path / name, flags))
        with os.fdopen(fd, 'rb') as stream:
            opened = completion_stamp(os.fstat(stream.fileno()))
            need(opened == before, 'file_changed')
            total = [0]

            def chunks():
                while True:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        break
                    total[0] += len(chunk)
                    need(total[0] <= before[2], 'file_changed')
                    yield chunk

            try:
                result = completion_json_project(chunks(), selected)
            except (ValueError, UnicodeError, RecursionError):
                raise Fault('metadata_invalid') from None
            need(total[0] == before[2]
                 and completion_stamp(os.fstat(stream.fileno())) == before,
                 'file_changed')
        need(completion_stamp(parent.info(name)) == before, 'file_changed')
        if os.name == 'posix':
            cache[key] = (before, result)
        return result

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

import math

ALIASES = RESULT_ENGINE_ALIASES
PAGE = 32
ESM_PAGE = 128
RESPONSE_LIMIT = 8 * 1024 * 1024
METRICS = (
    "iptm",
    "ptm",
    "ranking_score",
    "confidence_score",
    "complex_plddt",
    "complex_iplddt",
    "complex_pde",
    "complex_ipde",
    "protein_iptm",
    "ligand_iptm",
    "mean_plddt",
    "mean_plddt_atom",
    "plddt_mean",
    "plddt_mean_percent",
)


def collection_archive_location(root, pin=''):
    try:
        return archive_location(root, pin)
    except ValueError as exc:
        if str(exc).startswith('archive_'):
            raise Fault('archive_invalid') from None
        raise


def text(value, maximum=256):
    need(
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and all(ord(c) >= 32 for c in value),
        "collection_invalid",
    )
    return value


def digest(value):
    need(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "collection_binding")
    return value


def numbers(value):
    need(
        isinstance(value, list)
        and 0 < len(value) <= 10000
        and all(type(x) is int and 0 <= x <= 10**12 for x in value)
        and len(set(value)) == len(value),
        "collection_invalid",
    )
    return value


def maybe(d, path, maximum=16 * 1024 * 1024):
    try:
        selected = completion_fields(path)
        if selected is not None:
            return collection_completion(d, path, selected)
        raw = d.read_path(path, maximum)
    except FileNotFoundError:
        return None, None
    try:
        p = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise Fault("metadata_invalid") from None
    return p, hashlib.sha256(raw).hexdigest()


def mapping(d, path):
    p, sha = maybe(d, path)
    need(isinstance(p, dict), "collection_binding")
    return p, sha


def contract(d, path, expected_archive_sha=''):
    c, sha = maybe(d, "contract.public.json")
    identity_path = 'contract.public.json'
    if c is None:
        task, tasksha = maybe(d, 'input/task.public.json')
        if isinstance(task, dict) and task.get('engine') in ('esmfold2_full', 'esmfold2'):
            native, mode = task['engine'], task.get('mode')
            relative(mode)
            need('/' not in mode and task.get('server_root') == path, 'collection_binding')
            c = dict(task, engines=[native], modes=[mode],
                     parameters={native: task.get('parameters', {})},
                     files={'input/records.private.json': {'sha256': digest(task.get('records_sha256'))}},
                     _standalone_esm=True)
            sha, identity_path = tasksha, 'input/task.public.json'
    if not isinstance(c, dict) or "engines" not in c or "modes" not in c:
        return None, None
    c['_identity_path'] = identity_path
    c['_identity_sha'] = sha
    engines, modes = c["engines"], c["modes"]
    need(
        isinstance(engines, list)
        and 0 < len(engines) <= 4
        and all(x in ALIASES for x in engines),
        "collection_invalid",
    )
    need(len(set(ALIASES[x] for x in engines)) == len(engines), "collection_invalid")
    need(
        isinstance(modes, list) and 0 < len(modes) <= 16 and len(set(modes)) == len(modes),
        "collection_invalid",
    )
    for mode in modes:
        relative(mode)
        need("/" not in mode, "collection_invalid")
    arms = c.get("arms")
    if arms is None:
        arms = [dict(engine=e, mode=m, seeds=numbers(c.get("seeds")),
                     samples=numbers(c.get("samples"))) for e in engines for m in modes]
    need(isinstance(arms, list) and 0 < len(arms) <= 64, "collection_invalid")
    plans = {}
    for arm in arms:
        need(isinstance(arm, dict) and arm.get("engine") in engines
             and arm.get("mode") in modes, "collection_invalid")
        key = "output/" + arm["engine"] + "/" + arm["mode"]
        need(key not in plans, "collection_invalid")
        seeds, samples = numbers(arm.get("seeds")), numbers(arm.get("samples"))
        # Native workers allocate sample indices starting at zero.
        need(samples == list(range(len(samples))), "collection_invalid")
        plans[key] = dict(seeds=seeds, samples=samples)
    need(sum(len(x["seeds"]) * len(x["samples"]) for x in plans.values()) <= 1000000,
         "collection_limit")
    c["_plans"] = plans
    location = collection_archive_location(getattr(d, 'path', path), expected_archive_sha)
    provenance = location['provenance_root'] if location['read_only'] else path
    need(c.get("server_root") == provenance, "collection_binding")
    c['_archive_location'] = location
    text(c.get("task_id"))
    need(isinstance(c.get("files"), dict), "collection_binding")
    need(isinstance(c.get("parameters", {}), dict), "collection_invalid")
    return c, sha


def group(c, g):
    relative(g)
    parts = g.split("/")
    need(
        len(parts) == 3
        and parts[0] == "output"
        and g in c["_plans"],
        "collection_binding",
    )
    return parts[1], parts[2]


def identity_source(d, c):
    if c.get('_standalone_esm'):
        path = 'input/records.private.json'
        entries, sha = bound(d, c, path)
        need(isinstance(entries, list) and len(entries) == c.get('candidate_count'),
             'collection_binding')
        for entry in entries:
            need(isinstance(entry, dict) and isinstance(entry.get('entities'), list), 'collection_binding')
            for entity in entry['entities']:
                seq = entity.get('sequence')
                need(isinstance(seq, str) and hashlib.sha256(seq.encode()).hexdigest() ==
                     entity.get('sequence_sha256'), 'collection_binding')
        return {}, entries, path, sha
    paths = [p for p in ("input/identity.public.json", "input/source_identity.public.json")
             if isinstance(c["files"].get(p), dict)]
    # An intake can retain the unmodified source identity alongside the final
    # submitted identity. The explicitly frozen submitted manifest takes priority.
    need(bool(paths), "collection_binding")
    identity, sha = bound(d, c, paths[0])
    need(isinstance(identity, dict), "collection_binding")
    entries = identity.get("candidates", identity.get("records"))
    if entries is None:
        entries = [identity]
    need(isinstance(entries, list) and 0 < len(entries) <= 100000, "collection_binding")
    return identity, entries, paths[0], sha


def timestamp(p):
    if not isinstance(p, dict):
        return ""
    return next(
        (
            p[k]
            for k in ("utc", "updated_utc", "finished_utc", "started_utc")
            if isinstance(p.get(k), str)
        ),
        "",
    )


def terminals(d, g, expected):
    completed, complete_sha = maybe(d, g + "/completed.public.json")
    finished, finished_sha = maybe(d, g + "/finished.public.json")
    state, _ = maybe(d, g + "/status.json", 2 * 1024 * 1024)
    if state is None:
        state, _ = maybe(d, g + "/esm_status.json", 2 * 1024 * 1024)
    paused = False
    for name in ("pause_requested", "stop_requested"):
        try:
            d.read_path("control/" + name, 4096)
            paused = True
        except FileNotFoundError:
            pass
    count = None
    status = "paused" if paused else "unknown"
    if isinstance(state, dict):
        for key in ("completed_models", "sealed_models"):
            if type(state.get(key)) is int:
                count = max(count or 0, state[key])
        if not paused and state.get("status") in (
            "queued",
            "pending",
            "submitted",
            "running",
            "failed",
            "cancelled",
            "paused",
        ):
            status = state["status"]
    if isinstance(completed, dict) and completed.get("passed") is True:
        for key in ("formal_models", "model_count", "models"):
            if type(completed.get(key)) is int:
                count = max(count or 0, completed[key])
        code = (
            finished.get("worker_exit_code", finished.get("exit_code"))
            if isinstance(finished, dict)
            else None
        )
        native_ok = (
            isinstance(finished, dict)
            and finished.get("passed") is True
            and type(code) is int
            and code == 0
        )
        linked = native_ok and (
            finished.get("completed_sha256") == complete_sha
            or completed.get("finished_sha256") == finished_sha
        )
        if linked and count == expected:
            status = "completed"
        else:
            status = "incomplete"
    elif isinstance(finished, dict) and finished.get("passed") is False and not paused:
        status = "failed"
    need(count is None or 0 <= count <= expected, "collection_binding")
    return (
        status,
        count,
        completed,
        complete_sha,
        finished,
        timestamp(completed or finished or state),
    )


def describe(d, path, c, sha, g):
    native, mode = group(c, g)
    plan = c["_plans"][g]
    _, entries, _, _ = identity_source(d, c)
    expected = len(plan["seeds"]) * len(plan["samples"]) * len(entries)
    status, count, _, _, _, updated = terminals(d, g, expected)
    suffix = " · " + native + " · " + mode
    result = dict(
        engine=ALIASES[native],
        remote_root=path,
        group_id=g,
        task_id=c["task_id"][: 256 - len(suffix)] + suffix,
        identity_path=c.get('_identity_path', "contract.public.json"),
        identity_sha256=sha,
        status=status,
        model_count=count,
        expected_models=expected,
        created_at=timestamp(c),
        updated_at=updated,
    )
    if c.get('_archive_location', {}).get('archive_sha256'):
        result['archive_sha256'] = c['_archive_location']['archive_sha256']
    return result


def bound(d, c, path, expected=None):
    p, sha = maybe(d, path)
    need(p is not None, "collection_binding")
    frozen = c["files"].get(path)
    if isinstance(frozen, dict):
        need(sha == frozen.get("sha256"), "collection_binding")
    if expected is not None:
        need(sha == expected, "collection_binding")
    return p, sha


def source(d, c, g):
    native, mode = group(c, g)
    c = dict(c, **c["_plans"][g])
    engine = ALIASES[native]
    identity, identity_candidates, identity_path, identity_sha = identity_source(d, c)
    identities = {}
    for entry in identity_candidates:
        cid = text(entry.get("candidate_id", entry.get("id")))
        need(cid not in identities and isinstance(entry.get("entities"), list),
             "collection_binding")
        identities[cid] = entry
    if engine == "boltz2":
        cp = "runtime/" + native + "/" + mode + "/contract.json"
        child, childsha = bound(d, c, cp)
        need(
            child.get("engine") in ("boltz2", "boltz-2") and child.get("mode") == mode,
            "collection_binding",
        )
        need(
            child.get("seeds") == c["seeds"]
            and child.get("samples_per_seed") == len(c["samples"]),
            "collection_binding",
        )
        rp = "runtime/" + native + "/" + mode + "/records.private.json"
        records, recordsha = bound(d, c, rp, child.get("records_sha256"))
    elif engine == "esmfold2":
        cp = g + "/contract.json"
        child, childsha = bound(d, c, cp)
        binding = child.get("input_binding", {})
        if c.get('_standalone_esm'):
            need(binding.get('task_input_sha256') == c['_identity_sha'] and
                 binding.get('records_sha256') == c['files']['input/records.private.json']['sha256'],
                 'collection_binding')
        need(
            binding.get("engine") == native and binding.get("mode") == mode,
            "collection_binding",
        )
        need(
            child.get("seeds") == c["seeds"]
            and child.get("samples_per_seed") == len(c["samples"]),
            "collection_binding",
        )
        rp = g + "/" + relative(child.get("records_path", "input/records.private.json"))
        records, recordsha = bound(d, c, rp, child.get("records_sha256"))
        frozen_records = c["files"].get(child.get("records_path"))
        if isinstance(frozen_records, dict) and not (
            isinstance(binding.get("record_id"), str)
            and isinstance(binding.get("candidate_id"), str)
        ):
            # Both original files must independently match their own contracts.
            # Native JSON writers can escape Unicode or change whitespace without
            # changing the submitted records; compare values only after both SHA
            # checks. Canonical JSON preserves array order and bool/number types.
            submitted, submitted_sha = bound(d, c, child["records_path"])
            if recordsha != submitted_sha:
                try:
                    same = json.dumps(records, sort_keys=True, allow_nan=False) == json.dumps(
                        submitted, sort_keys=True, allow_nan=False)
                except (TypeError, ValueError, RecursionError):
                    raise Fault("collection_binding") from None
                need(same, "collection_binding")
    elif engine == "openfold3":
        cp = g + "/private_input/spec.json"
        child, childsha = bound(d, c, cp)
        claim, _ = mapping(d, g + "/audit/claim.public.json")
        need(claim.get("spec_sha256") == childsha, "collection_binding")
        binding = claim.get("binding", {})
        need(
            binding.get("engine") == native and binding.get("mode") == mode,
            "collection_binding",
        )
        rp = cp
        recordsha = childsha
        records = child.get("input", {}).get("records")
        parameters = child.get("parameters", {})
        if "seed_count" in parameters or "seed" in parameters:
            start, count = parameters.get("seed"), parameters.get("seed_count")
            need(type(start) is int and type(count) is int and 0 < count <= 10000,
                 "collection_binding")
            need(list(range(start, start + count)) == c["seeds"], "collection_binding")
        if "num_diffusion_samples" in parameters:
            need(parameters["num_diffusion_samples"] == len(c["samples"]),
                 "collection_binding")
    else:
        rp = "input/" + native + "/" + mode + ".json"
        child, childsha = bound(d, c, rp)
        cp = rp
        recordsha = childsha
        need(
            child.get("dialect") == "alphafold3" and child.get("modelSeeds") == c["seeds"],
            "collection_binding",
        )
        entities = []
        for item in child.get("sequences", []):
            protein = item.get("protein", {})
            ids = protein.get("id")
            ids = ids if isinstance(ids, list) else [ids]
            for cid in ids:
                entities.append(dict(id=cid, sequence=protein.get("sequence")))
        records = [dict(id=identity.get("candidate_id"), entities=entities)]
    need(isinstance(records, list) and 0 < len(records) <= 100000, "collection_binding")
    configured = c.get("parameters", {}).get(native)
    if configured is not None and engine != "af3":
        actual_parameters = child.get("parameters", {})
        if engine == "esmfold2":
            actual_parameters = actual_parameters.get(native, {})
        need(isinstance(configured, dict) and isinstance(actual_parameters, dict),
             "collection_binding")
        for key, value in configured.items():
            native_key = ({"diffusion_samples": "num_diffusion_samples",
                           "sampling_steps": "num_sampling_steps"}.get(key, key)
                          if engine == "openfold3" else key)
            if engine == "openfold3" and key == "model":
                # Preview2 is the declared deployment profile, not a spec parameter.
                # It remains bound in the root contract; do not invent a native field.
                need(value == "Preview2", "collection_binding")
            elif key == "acceleration" and engine == "openfold3":
                need(value == "native_CUDA_Graph"
                     and actual_parameters.get("use_cuda_graph") is True,
                     "collection_binding")
            elif key == "acceleration" and engine == "boltz2":
                # This descriptive implementation label is backed by the exact
                # frozen adapter module, rather than a Click model parameter.
                need(value == "native_score_CUDA_Graph", "collection_binding")
                path = "work/boltz/native_graph/score_graph.py"
                frozen = c["files"].get(path, {})
                need(isinstance(frozen, dict) and digest(frozen.get("sha256"))
                     == child.get("execution_source_sha256", {}).get(path),
                     "collection_binding")
                need(hashlib.sha256(d.read_path(path, 2 * 1024 * 1024)).hexdigest()
                     == frozen["sha256"], "collection_binding")
            else:
                need(actual_parameters.get(native_key) == value, "collection_binding")
    candidates = []
    seen = set()
    mapped_originals = set()
    for item in records:
        rid = text(item.get("id"))
        need(rid not in seen, "collection_binding")
        seen.add(rid)
        entities = item.get("entities")
        need(isinstance(entities, list) and 0 < len(entities) <= 1000, "collection_binding")
        chains = []
        for entity in entities:
            seq = entity.get("sequence")
            need(isinstance(seq, str) and 0 < len(seq) <= 100000, "collection_binding")
            seqsha = hashlib.sha256(seq.encode()).hexdigest()
            if entity.get("sequence_sha256") is not None:
                need(seqsha == entity["sequence_sha256"], "collection_binding")
            chains.append(
                dict(
                    chain_id=text(entity.get("id")),
                    role=entity.get("role"),
                    sequence_sha256=seqsha,
                )
            )
        original_id = item.get("base_control_id", item.get("original_id", rid))
        original = identities.get(original_id)
        if original is None and len(identities) == 1:
            binding = child.get("input_binding", {}) if engine == "esmfold2" else (
                claim.get("binding", {}) if engine == "openfold3" else {})
            need(binding.get("record_id") == rid and binding.get("candidate_id") in identities,
                 "collection_binding")
            original_id = binding["candidate_id"]
            original = identities[original_id]
        need(isinstance(original, dict), "collection_binding")
        need(original_id not in mapped_originals, "collection_binding")
        mapped_originals.add(original_id)
        expected = {(x["id"], x["sequence_sha256"]) for x in original["entities"]}
        need(len(expected) == len(original["entities"]) == len(chains), "collection_binding")
        need({(x["chain_id"], x["sequence_sha256"]) for x in chains} == expected,
             "collection_binding")
        need(len({x["chain_id"] for x in chains}) == len(chains), "collection_binding")
        candidates.append(
            dict(
                candidate_id=rid,
                record_id=child.get("name") if engine == "af3" else rid,
                chains=chains,
            )
        )
    need(mapped_originals == set(identities), "collection_binding")
    return (
        dict(
            candidates=candidates,
            source_paths={"records_sha256": rp, "group_contract_sha256": cp,
                          "identity_manifest_sha256": identity_path},
            bindings={"records_sha256": recordsha, "group_contract_sha256": childsha,
                      "identity_manifest_sha256": identity_sha},
        ),
        child,
        childsha,
    )


def stat_path(d, path):
    parts = relative(path).split("/")
    with d.subdir("/".join(parts[:-1])) as parent:
        info = parent.info(parts[-1])
        safe_stat(info)
        need(stat.S_ISREG(info.st_mode), "unsafe_path")
        return info


def artifact(d, g, path, sha, kind, mid, group_relative=False):
    path = relative(path)
    if group_relative:
        path = g + "/" + path
    need(path.startswith(g + "/"), "collection_binding")
    digest(sha)
    info = stat_path(d, path)
    return dict(
        relative_path=path,
        size_bytes=info.st_size,
        kind=kind,
        model_id=mid,
        expected_sha256=sha,
    )


def add_model(
    d,
    c,
    g,
    engine,
    task,
    item,
    files,
    rows,
    rid,
    seed,
    sample,
    cif,
    cfsha,
    score,
    scsha,
    group_relative=False,
    candidate=None,
):
    need(
        type(seed) is int
        and seed in c["seeds"]
        and type(sample) is int
        and sample in c["samples"],
        "collection_binding",
    )
    mid = json.dumps([rid, seed, sample], ensure_ascii=False, separators=(",", ":"))
    structure = artifact(d, g, cif, cfsha, "structure", mid, group_relative)
    score_file = artifact(d, g, score, scsha, "score", mid, group_relative)
    scores, sha = mapping(d, score_file["relative_path"])
    need(sha == scsha, "collection_binding")
    scores = result_scores(engine, scores)
    if scores.get("record_id") is not None:
        need(scores["record_id"] == rid, "collection_binding")
    for field, value in [("seed", seed), ("sample", sample), ("sample_index", sample)]:
        if field in scores:
            need(scores[field] == value, "collection_binding")
    row = dict(
        candidate_id=rid, model_id=mid, engine=engine, task_id=task, seed=seed, sample=sample
    )
    for key in METRICS:
        value = scores.get(key)
        if value is None:
            continue
        if type(value) not in (int, float) or not math.isfinite(value):
            continue
        if (
            key in ("iptm", "ptm", "confidence_score", "protein_iptm", "ligand_iptm")
            and not 0 <= value <= 1
        ):
            continue
        row[key] = value
    if engine == "esmfold2" and "plddt_mean" in row:
        row["plddt_mean_percent"] = row["plddt_mean"] * 100
    evidence = collection_interface_evidence(engine, scores, scsha, candidate, item)
    if evidence is not None:
        row["interface_evidence"] = evidence
    files.extend((structure, score_file))
    rows.append(row)


def esm_seal(d, g, rid, seed, childsha, recordsha, cache):
    relative(rid)
    need("/" not in rid, "collection_binding")
    seal, sealsha = maybe(d, g + "/esm_models/" + rid + "/seed%02d.complete.json" % seed)
    if seal is None:
        return None, None
    need(isinstance(seal, dict) and seal.get("record_id") == rid
         and seal.get("seed") == seed, "collection_binding")
    binding = seal.get("binding")
    need(isinstance(binding, dict), "collection_binding")
    if binding.get("schema") == "kyno.binding.reference.v1":
        binding_path = relative(binding.get("path"))
        binding_sha = digest(binding.get("sha256"))
        key = (binding_path, binding_sha)
        if key not in cache:
            bound_input, actualsha = mapping(d, g + "/" + binding_path)
            need(actualsha == binding_sha and bound_input.get("contract_sha256") == childsha
                 and bound_input.get("records_sha256") == recordsha, "collection_binding")
            cache[key] = True
        need(binding.get("records_sha256") == recordsha, "collection_binding")
    else:
        need(binding.get("contract_sha256") == childsha, "collection_binding")
    need(isinstance(seal.get("models"), list), "collection_binding")
    return seal, sealsha


def esm_page(d, path, c, sha, request, description, inputs, childsha):
    """Freeze sealed receipts once; subsequent pages read only their own receipts.

    New seals are left for the next refresh. Previously frozen seals still have
    to match their exact bytes, so append-only production never restarts a read.
    No remote cache or other server-side write is required.
    """
    g = request["group_id"]
    candidates = {x["candidate_id"]: x for x in inputs["candidates"]}
    expected = len(candidates) * len(c["seeds"]) * len(c["samples"])
    status, count, complete, complete_sha, finished, _ = terminals(d, g, expected)
    cache, seal_values = {}, {}
    inventory = None
    start = request.get("offset", 0)
    need(type(start) is int and start >= 0, "collection_invalid")
    requested_seals = request.get("seal_page")
    if requested_seals is None:
        need(start == 0, "collection_invalid")
        seals_expected = None
        if complete is not None:
            actual, actualsha = mapping(d, g + "/audit/saved_artifacts_verified.public.json")
            need(complete.get("actual_verification_sha256") == actualsha
                 and actual.get("contract_sha256") == childsha, "collection_binding")
            seals_expected = {}
            for entry in actual.get("seals", []):
                rid = entry.get("record_id", entry.get("candidate_id"))
                if rid is None:
                    need(len(candidates) == 1, "collection_binding")
                    rid = next(iter(candidates))
                key = (rid, entry["seed"])
                need(key not in seals_expected, "collection_binding")
                seals_expected[key] = entry["sha256"]
        inventory = []
        for rid in candidates:
            for seed in c["seeds"]:
                seal, sealsha = esm_seal(d, g, rid, seed, childsha,
                                        inputs["bindings"]["records_sha256"], cache)
                if seal is None:
                    continue
                if seals_expected is not None:
                    need(seals_expected.get((rid, seed)) == sealsha, "collection_binding")
                samples = []
                for model in seal["models"]:
                    need(isinstance(model, dict) and model.get("record_id") == rid
                         and model.get("seed") == seed, "collection_binding")
                    sample = model.get("sample_index", model.get("sample"))
                    need(type(sample) is int and sample in c["samples"]
                         and sample not in samples, "collection_binding")
                    samples.append(sample)
                need(sorted(samples) == sorted(c["samples"]), "collection_binding")
                descriptor = [rid, seed, sealsha, len(samples)]
                inventory.append(descriptor)
                if len(inventory) <= ESM_PAGE:
                    seal_values[(rid, seed)] = seal
        if seals_expected is not None:
            need(set(seals_expected) == {(v[0], v[1]) for v in inventory},
                 "collection_binding")
        model_count = sum(x[3] for x in inventory)
        if status == "completed":
            need(model_count == expected, "collection_binding")
        inventory_sha = hashlib.sha256(json.dumps(
            [sha, g, childsha, complete_sha, inventory], separators=(",", ":")
        ).encode()).hexdigest()
        requested_seals = inventory[:ESM_PAGE]
        total_seals = len(inventory)
        if request.get("known_inventory_sha256") is not None:
            description.update(status=status, model_count=model_count, expected_models=expected)
            inputs.update(schema_version=1, identity_sha256=sha,
                          sampling_plan={"seeds": c["seeds"], "samples": c["samples"]})
            need(mapping(d, c.get('_identity_path', "contract.public.json"))[1] == sha, "collection_changed")
            return dict(location=description, rows=[], files=[], task_inputs=inputs,
                        inventory_sha256=inventory_sha, sealed_inventory=inventory,
                        unchanged=request["known_inventory_sha256"] == inventory_sha,
                        next_offset=None if request["known_inventory_sha256"] == inventory_sha
                        else 0)
    else:
        need(isinstance(requested_seals, list) and 0 < len(requested_seals) <= ESM_PAGE,
             "collection_invalid")
        inventory_sha = digest(request.get("inventory_sha256"))
        model_count = request.get("frozen_model_count")
        total_seals = request.get("frozen_seal_count")
        need(type(model_count) is int and 0 <= model_count <= expected
             and type(total_seals) is int and start + len(requested_seals) <= total_seals
             and total_seals <= expected, "collection_invalid")
        # A live run may complete while this frozen partial snapshot is read.
        # It must retain the status captured with its original inventory.
        status = request.get("frozen_status")
        need(status in ("unknown", "incomplete", "queued", "pending", "submitted",
                        "running", "completed", "failed", "cancelled", "paused"),
             "collection_invalid")
    files, rows, seen = [], [], set()
    for descriptor in requested_seals:
        need(isinstance(descriptor, list) and len(descriptor) == 4, "collection_invalid")
        rid, seed, sealsha, size = descriptor
        need(rid in candidates and type(seed) is int and seed in c["seeds"]
             and (rid, seed) not in seen, "collection_binding")
        seen.add((rid, seed))
        seal = seal_values.get((rid, seed))
        if seal is None:
            seal, observed = esm_seal(d, g, rid, seed, childsha,
                                     inputs["bindings"]["records_sha256"], cache)
            need(seal is not None and observed == sealsha, "collection_changed")
        need(len(seal["models"]) == size, "collection_binding")
        for item in seal["models"]:
            need(item.get("record_id") == rid and item.get("seed") == seed,
                 "collection_binding")
            f = item["files"]
            add_model(d, c, g, "esmfold2", description["task_id"], item, files, rows,
                      rid, seed, item.get("sample_index", item.get("sample")),
                      f["cif"]["path"], f["cif"]["sha256"], f["sidecar"]["path"],
                      f["sidecar"]["sha256"], True, candidates[rid])
    description.update(status=status, model_count=model_count, expected_models=expected)
    inputs.update(schema_version=1, identity_sha256=sha,
                  sampling_plan={"seeds": c["seeds"], "samples": c["samples"]})
    need(mapping(d, c.get('_identity_path', "contract.public.json"))[1] == sha, "collection_changed")
    following = start + len(requested_seals)
    return dict(location=description, rows=rows, files=files, task_inputs=inputs,
                inventory_sha256=inventory_sha, sealed_inventory=inventory,
                next_offset=following if following < total_seals else None)


def page(d, path, c, sha, request):
    g = request["group_id"]
    native, mode = group(c, g)
    c = dict(c, **c["_plans"][g])
    engine = ALIASES[native]
    need(request.get("identity_sha256") == sha, "collection_changed")
    description = describe(d, path, c, sha, g)
    task = description["task_id"]
    native_contract = (
        "runtime/" + native + "/" + mode + "/contract.json"
        if engine == "boltz2"
        else g + "/contract.json"
        if engine == "esmfold2"
        else g + "/private_input/spec.json"
        if engine == "openfold3"
        else "input/" + native + "/" + mode + ".json"
    )
    if maybe(d, native_contract)[0] is None:
        need(
            description["model_count"] in (None, 0) and description["status"] != "completed",
            "collection_binding",
        )
        description["model_count"] = 0
        return dict(
            location=description,
            rows=[],
            files=[],
            task_inputs=None,
            next_offset=None,
            inventory_sha256=sha,
        )
    inputs, child, childsha = source(d, c, g)
    if engine == "esmfold2":
        return esm_page(d, path, c, sha, request, description, inputs, childsha)
    candidates = {x["candidate_id"] for x in inputs["candidates"]}
    expected = len(candidates) * len(c["seeds"]) * len(c["samples"])
    description["expected_models"] = expected
    status, count, complete, complete_sha, finished, _ = terminals(d, g, expected)
    models = []
    receipts = []
    if engine == "boltz2":
        if complete is not None:
            need(
                complete.get("contract_sha256") == childsha and complete.get("mode") == mode,
                "collection_binding",
            )
            models = complete.get("native_models", [])
        else:
            for seed in c["seeds"]:
                seal, sealsha = maybe(
                    d, g + "/seeds/seed%02d/whole_chunk_seed_verified.json" % seed
                )
                if seal is not None:
                    receipts.append(sealsha)
                    need(
                        seal.get("contract_sha256") == childsha and seal.get("mode") == mode,
                        "collection_binding",
                    )
                    models.extend(seal.get("native_models", []))
    elif engine == "af3":
        if complete is not None:
            configured = c.get("parameters", {}).get(native)
            if configured is not None:
                actual_parameters = complete.get("parameters", {})
                need(isinstance(configured, dict) and isinstance(actual_parameters, dict),
                     "collection_binding")
                for key, value in configured.items():
                    native_key = "diffusion_steps" if key == "sampling_steps" else key
                    if native_key in actual_parameters:
                        need(actual_parameters[native_key] == value, "collection_binding")
                    elif key in ("flash_attention_implementation", "resolve_msa_overlaps",
                                 "run_data_pipeline"):
                        # Native AF3 completion records contain scientific model parameters;
                        # its attention implementation is bound separately by launch argv.
                        launch_path = "audit/" + native + "/" + mode + "/launch.public.json"
                        launch, launch_sha = mapping(d, launch_path)
                        command = launch.get("command")
                        need(isinstance(command, list) and all(isinstance(x, str)
                             for x in command), "collection_binding")
                        options = [x for x in command if x.startswith("--" + key + "=")]
                        flag_value = str(value).lower() if type(value) is bool else str(value)
                        need(options == ["--" + key + "=" + flag_value], "collection_binding")
                        inputs["source_paths"]["launch_sha256"] = launch_path
                        inputs["bindings"]["launch_sha256"] = launch_sha
                        if launch_sha not in receipts:
                            receipts.append(launch_sha)
                    else:
                        raise Fault("collection_binding")
            models = complete.get("models", [])
        else:
            for seed in c["seeds"]:
                seal, sealsha = maybe(
                    d,
                    "audit/"
                    + native
                    + "/"
                    + mode
                    + "/seeds/seed%02d.verified.public.json" % seed,
                )
                if seal is not None:
                    receipts.append(sealsha)
                    need(seal.get("passed") is True, "collection_binding")
                    models.extend(seal.get("models", []))
    elif engine == "openfold3":
        manifest, msha = maybe(d, g + "/results/models.json")
        if complete is not None:
            need(complete.get("model_manifest_sha256") == msha, "collection_binding")
        receipts.append(msha)
        models = manifest.get("models", []) if isinstance(manifest, dict) else []
    else:
        seals_expected = None
        if complete is not None:
            actual, actualsha = mapping(d, g + "/audit/saved_artifacts_verified.public.json")
            need(
                complete.get("actual_verification_sha256") == actualsha
                and actual.get("contract_sha256") == childsha,
                "collection_binding",
            )
            seals_expected = {}
            for entry in actual.get("seals", []):
                record_id = entry.get("record_id", entry.get("candidate_id"))
                if record_id is None:
                    need(len(candidates) == 1, "collection_binding")
                    record_id = next(iter(candidates))
                key = (record_id, entry["seed"])
                need(key not in seals_expected, "collection_binding")
                seals_expected[key] = entry["sha256"]
        for rid in sorted(candidates):
            relative(rid)
            need("/" not in rid, "collection_binding")
            for seed in c["seeds"]:
                seal, sealsha = maybe(
                    d, g + "/esm_models/" + rid + "/seed%02d.complete.json" % seed
                )
                if seal is None:
                    continue
                receipts.append(sealsha)
                if seals_expected is not None:
                    need(seals_expected.get((rid, seed)) == sealsha, "collection_binding")
                need(
                    seal.get("record_id") == rid
                    and seal.get("seed") == seed
                    and seal.get("binding", {}).get("contract_sha256") == childsha,
                    "collection_binding",
                )
                models.extend(seal.get("models", []))
    need(isinstance(models, list) and len(models) <= 100000, "collection_limit")
    identities = set()
    for item in models:
        need(isinstance(item, dict), "collection_binding")
        rid = item.get("candidate_id", item.get("record_id"))
        seed = item.get("seed")
        sample = item.get("sample", item.get("sample_index"))
        need(
            rid in candidates
            and type(seed) is int
            and seed in c["seeds"]
            and type(sample) is int
            and sample in c["samples"],
            "collection_binding",
        )
        ident = (rid, seed, sample)
        need(ident not in identities, "collection_binding")
        identities.add(ident)
    if status == "completed":
        need(len(models) == expected, "collection_binding")
    inventory_sha = hashlib.sha256(
        json.dumps(
            [sha, childsha, inputs["bindings"], complete_sha, receipts, models],
            sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    if request.get("inventory_sha256") is not None:
        need(request["inventory_sha256"] == inventory_sha, "collection_changed")
    description.update(status=status, model_count=len(models))
    inputs.update(
        schema_version=1,
        identity_sha256=sha,
        sampling_plan={"seeds": c["seeds"], "samples": c["samples"]},
    )
    if request.get("known_inventory_sha256") == inventory_sha:
        need(mapping(d, c.get('_identity_path', "contract.public.json"))[1] == sha, "collection_changed")
        return dict(location=description, rows=[], files=[], task_inputs=inputs,
                    inventory_sha256=inventory_sha, unchanged=True, next_offset=None)
    start = request.get("offset", 0)
    need(type(start) is int and 0 <= start <= len(models), "collection_invalid")
    files = []
    rows = []
    # OF3's native score envelope can include the full pair matrices. Keep
    # each request inside the same metadata budget without dropping scores.
    page_size = min(PAGE, 3) if engine == "openfold3" else PAGE
    for item in models[start : start + page_size]:
        rid = item.get("candidate_id", item.get("record_id"))
        seed = item["seed"]
        sample = item.get("sample", item.get("sample_index"))
        args = (d, c, g, engine, task, item, files, rows, rid, seed, sample)
        candidate = next(x for x in inputs["candidates"] if x["candidate_id"] == rid)
        if engine == "boltz2":
            add_model(
                *args,
                item["cif_path"],
                item["cif_sha256"],
                item["confidence_path"],
                item["confidence_sha256"],
                candidate=candidate,
            )
        elif engine == "af3":
            need(item.get("input_sha256") == childsha, "collection_binding")
            add_model(
                *args,
                item["cif"],
                item["cif_sha256"],
                item["summary_confidences"],
                item["summary_confidences_sha256"],
                candidate=candidate,
            )
        elif engine == "openfold3":
            add_model(
                *args,
                "results/" + item["structure_file"],
                item["structure_sha256"],
                "results/" + item["scores_file"],
                item["scores_sha256"],
                True,
                candidate=candidate,
            )
        else:
            f = item["files"]
            add_model(
                *args,
                f["cif"]["path"],
                f["cif"]["sha256"],
                f["sidecar"]["path"],
                f["sidecar"]["sha256"],
                True,
            )
    inputs.update(
        schema_version=1,
        identity_sha256=sha,
        sampling_plan={"seeds": c["seeds"], "samples": c["samples"]},
    )
    need(mapping(d, c.get('_identity_path', "contract.public.json"))[1] == sha, "collection_changed")
    return dict(
        location=description,
        rows=rows,
        files=files,
        task_inputs=inputs,
        inventory_sha256=inventory_sha,
        next_offset=start + page_size if start + page_size < len(models) else None,
    )


def main(request):
    requested = absolute(request["root"])
    budget = {"remaining": 64 * 1024 * 1024}
    paths = [requested]
    if request["action"] == "discover":
        parts = requested.split("/")
        # Only climb within an explicit output subtree, never search unrelated projects.
        positions = [i for i, part in enumerate(parts) if part == 'output' and i > 1]
        if positions:
            index = positions[-1]
            if len(parts) - index <= 12:
                paths.append('/'.join(parts[:index]))
    for path in paths:
        try:
            directory = Directory(path, budget=budget)
        except FileNotFoundError:
            if len(paths) > 1 and path == requested:
                continue
            raise
        with directory as d:
            c, sha = contract(d, path, request.get('archive_sha256', ''))
            if c is None:
                continue
            if request["action"] == "discover":
                groups = list(c["_plans"])
                if path != requested:
                    relative_requested = requested[len(path) + 1:]
                    groups = [g for g in groups if relative_requested == g or
                              relative_requested.startswith(g + '/') or
                              g.startswith(relative_requested + '/')]
                result = {"locations": [describe(d, path, c, sha, g) for g in groups]}
            else:
                result = page(d, path, c, sha, request)
            location = c['_archive_location']
            need(collection_archive_location(
                getattr(d, 'path', path), location['archive_sha256']) == location,
                 'archive_invalid')
            return result
    return {"locations": None}


if not globals().get('INVENTORY_LIBRARY'):
    dispatch(main)


def inventory_pages(source, checkpoint):
    offset = 0
    inventory = inventory_sha = count = status = None
    while True:
        checkpoint()
        request = dict(action='read', root=str(INVENTORY_ROOT), group_id=source['group_id'],
                       identity_sha256=source['identity_sha256'], archive_sha256=source['archive_sha256'],
                       offset=offset, inventory_sha256=inventory_sha)
        if inventory is not None:
            request.update(seal_page=inventory[offset:offset+128], frozen_model_count=count,
                           frozen_seal_count=len(inventory), frozen_status=status)
        result = main(request)
        location = result['location']
        verify_reference(location, source)
        if location['group_id'] != source['group_id']:
            raise ValueError('task_source_changed')
        if inventory_sha is None:
            inventory_sha = result['inventory_sha256']
            inventory = result.get('sealed_inventory')
            count, status = location['model_count'], location['status']
        elif inventory_sha != result['inventory_sha256'] or count != location['model_count']:
            raise ValueError('task_source_changed')
        yield result
        following = result['next_offset']
        if following is None:
            return
        if following <= offset:
            raise ValueError('invalid_inventory_cursor')
        offset = following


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

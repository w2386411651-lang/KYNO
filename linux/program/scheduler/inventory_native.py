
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


def main(request):
    root = absolute(request['root'])
    after = tuple(relative(request['after']).split('/')) if request['after'] else ()
    rows, inspected, bytes_used, complete, last = [], 0, 0, True, ''
    deadline = time.monotonic() + 12
    def visit(directory, prefix):
        nonlocal inspected, bytes_used, complete, last
        with directory.names() as entries:
            names = []
            for item in entries:
                need(len(names) < 500000, 'metadata_budget')
                names.append(item.name)
        for name in sorted(names):
            if request.get('results_only') and (name.startswith('.') or name.casefold() in
                    ('input', 'inputs', 'msa', 'msas', 'templates', 'msa_cache', '__pycache__')):
                continue
            parts = prefix + (name,)
            ancestor = bool(after) and after[:len(parts)] == parts
            if parts < after and not ancestor:
                continue
            path = '/'.join(parts)
            try:
                relative(path)
                info = directory.info(name)
                safe_stat(info)
            except (Fault, FileNotFoundError, PermissionError):
                complete = False
                continue
            if parts > after:
                inspected += 1
                last = path
                if stat.S_ISREG(info.st_mode) and Path(name).suffix.lower() in ('.cif', '.mmcif', '.pdb'):
                    row = [name, path, info.st_size]
                    rows.append(row)
                    bytes_used += len(json.dumps(row, ensure_ascii=True))
                if len(rows) >= 500 or inspected >= 16000 or bytes_used >= 2*1024*1024 or time.monotonic() >= deadline:
                    return True
            if stat.S_ISDIR(info.st_mode):
                if len(parts) > 12:
                    complete = False
                    continue
                try:
                    with directory.child(name) as child:
                        if visit(child, parts):
                            return True
                except (FileNotFoundError, PermissionError):
                    complete = False
        return False
    with Directory(root) as base:
        more = visit(base, ())
    return dict(next=last if more else None, complete=complete, files=rows)

scan_page = main

from pathlib import PurePosixPath
def _native_slot(root, path, hint):
    """Candidate, sampling identity and companion path all come from the same model."""
    rel = PurePosixPath(path)
    full = PurePosixPath(root) / rel
    stem, parent = rel.stem, full.parent
    match = re.fullmatch(r"(.+)_sample_(\d+)", stem)
    if match and rel.suffix == ".cif":
        seed = re.fullmatch(r"seed_(\d{1,13})", parent.parent.name) if parent.name == "predictions" else None
        return ("sample_summary", match[1], int(seed[1]) if seed else None, int(match[2]),
                sample_summary_paths(path)[0])
    match = re.fullmatch(r"seed(\d{1,13})_sample(\d{1,13})", parent.name)
    if match and rel.name == "model.cif":
        engine = hint or result_engine(parent.parent.parent.name)
        if engine in {"af3", "boltz2", "esmfold2", "openfold3"}:
            return (engine, parent.parent.name, int(match[1]), int(match[2]),
                    str(rel.with_name("score.json")))
    match = re.fullmatch(r"seed-(\d+)_sample-(\d+)", parent.name)
    if match and rel.name == "model.cif":
        return ("af3", parent.parent.name, int(match[1]), int(match[2]),
                str(rel.with_name("summary_confidences.json")))
    match = re.fullmatch(r"(.+)_seed_(\d+)_sample_(\d+)_model", stem)
    if match:
        return ("openfold3", match[1], int(match[2]), int(match[3]),
                str(rel.with_name(stem.removesuffix("_model") + "_confidences_aggregated.json")))
    match = re.fullmatch(r"(.+)_model_(\d+)", stem)
    if match:
        return ("boltz2", match[1], None, int(match[2]), str(rel.with_name("confidence_" + stem + ".json")))
    match = re.fullmatch(r"seed(\d+)", stem)
    if match:
        return ("esmfold2", parent.name, int(match[1]), None, str(rel.with_suffix(".score.json")))
    return None


import csv, io, math, re

def file_identity(base, path, digest=False):
    directory, _, name = relative(path).rpartition('/')
    with base.subdir(directory) as parent:
        before = parent.info(name)
        safe_stat(before)
        need(stat.S_ISREG(before.st_mode), 'unsafe_path')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        fd = os.open(name, flags, dir_fd=parent.fd) if parent.fd is not None else os.open(parent.path / name, flags)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            header = stream.read(8192)
            sha = hashlib.sha256(header)
            if digest:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    sha.update(block)
            after = os.fstat(stream.fileno())
        def signature(st):
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        need(signature(before) == signature(opened) == signature(after) == signature(parent.info(name)), 'file_changed')
        return header, [path, after.st_size, sha.hexdigest() if digest else '']

def score_values(data, fields):
    values = {}
    for key in fields:
        value = data.get(key)
        if type(value) in (int, float) and math.isfinite(value):
            if ('iptm' in key or 'ptm' in key or key == 'confidence_score') and not 0 <= value <= 1:
                continue
            values[key] = value
    return values

def native_models(base, request):
    rows = []
    for model, engine, cid, seed, sample, score_path in request['models']:
        head, structure = file_identity(base, model, request.get('hash_structures', True))
        marker = next((line.strip().lower() for line in head.splitlines() if line.lower().startswith(b'data_')), b'')
        claimed = None
        if b'_predicted_by_' in marker:
            claimed = marker.rsplit(b'_predicted_by_', 1)[-1].decode('ascii', 'replace')
        try:
            raw = base.read_path(score_path, maximum=16 * 1024 * 1024)
        except FileNotFoundError:
            raw = None
        score = {}
        source = None
        if raw:
            try:
                data = json.loads(raw)
            except (UnicodeError, ValueError):
                data = None
            if isinstance(data, dict):
                score = data
                source = [score_path, len(raw), hashlib.sha256(raw).hexdigest()]
        declared = result_engine(score.get('engine'))
        if engine == 'sample_summary':
            names = {result_engine(value) for value in (claimed, score.get('engine')) if value}
            if request['engine'] in SAMPLE_SUMMARY_ENGINES:
                names.add(request['engine'])
            need(len(names) <= 1, 'source_conflict')
            engine = next(iter(names), None)
            if engine not in SAMPLE_SUMMARY_ENGINES:
                continue
        if claimed and result_engine(claimed) != engine:
            if request['engine'] == engine:
                raise Fault('source_conflict')
            continue
        if score.get('engine') is not None and declared != engine:
            raise Fault('source_conflict')
        proven = request['engine'] == engine or claimed is not None or declared == engine
        if not proven:
            if engine == 'af3':
                proven = 'iptm' in score and ('ptm' in score or 'chain_pair_iptm' in score)
            elif engine == 'openfold3':
                proven = 'sample_ranking_score' in score and ('iptm' in score or 'ptm' in score)
            elif engine == 'boltz2':
                # Boltz 1 and derivative writers also use confidence_<stem>.json.
                proven = isinstance(score.get('boltz_version'), str) and score['boltz_version'].startswith('2.')
        if not proven:
            continue
        id_fields = ('candidate_id', 'record_id', 'id') if score_path.endswith('/score.json') else ('candidate_id', 'record_id')
        if any(score.get(key, cid) != cid for key in id_fields):
            raise Fault('source_conflict')
        for key, expected in (('seed', seed), ('sample', sample)):
            actual = score.get(key)
            if actual is not None:
                need(type(actual) is int and 0 <= actual <= 10**12 and
                     (expected is None or expected == actual), 'source_conflict')
                if key == 'seed':
                    seed = actual
                else:
                    sample = actual
        fields = ('iptm', 'ptm', 'confidence_score', 'ranking_score', 'plddt', 'mean_plddt', 'plddt_mean')
        values = score_values(result_scores(engine, score), fields)
        if engine == 'boltz2':
            values.update(score_values(score, ('complex_plddt',)))
        if engine in SAMPLE_SUMMARY_ENGINES and not 0 <= values.get('plddt', 0) <= 100:
            values.pop('plddt')
        if engine == 'openfold3' and type(score.get('sample_ranking_score')) in (int, float):
            values.update(score_values({'ranking_score':score['sample_ranking_score']}, ('ranking_score',)))
        rows.append([engine, cid, seed, sample, structure, source, values])
    return {'rows': rows}

def px_table(base, request):
    prefix = request['prefix']
    def joined(name):
        return relative(prefix + '/' + name if prefix else name)
    info_path = joined('task_info.json')
    try:
        info = json.loads(base.read_path(info_path))
        raw = base.read_path(joined('summary.csv'), maximum=64 * 1024 * 1024)
    except FileNotFoundError:
        return {'rows': [], 'found': False}
    need(isinstance(info, dict) and info.get('mode') in ('Preview', 'Extended'), 'invalid_summary')
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    fields = reader.fieldnames or []
    need(len(fields) == len(set(fields)) and {'rank','task_name','chosen_struct_type','chosen_struct_path'} <= set(fields), 'invalid_summary')
    groups = {'orig':'orig_designed', 'af2':'passing-AF2-IG-easy','ptx':'passing-Protenix-basic'}
    ranks, rows = set(), []
    job = None
    offset, limit = request['offset'], request['limit']
    for index, entry in enumerate(reader):
        rank = entry['rank'] or ''
        kind = entry['chosen_struct_type']
        if job is None:
            job = entry['task_name']
            need(isinstance(job, str) and 0 < len(job) <= 235 and
                 all(ord(c) >= 32 for c in job), 'invalid_summary')
        need(re.fullmatch('[1-9][0-9]{0,11}', rank) and rank not in ranks and kind in groups and
             entry['task_name'] == job and entry['chosen_struct_path'] == groups[kind] + '/rank_' + rank + '.cif',
             'invalid_summary')
        ranks.add(rank)
        need(len(ranks) <= 100000, 'model_limit')
        if not offset <= index < offset + limit:
            continue
        numbers = {}
        for name in request['fields']:
            try:
                numbers[name] = float(entry[name])
            except (KeyError, ValueError, TypeError):
                continue
        values = score_values(numbers, request['fields'])
        values['pxdesign_rank'] = int(rank)
        path = joined(entry['chosen_struct_path'])
        try:
            structure = file_identity(base, path, True)[1]
        except FileNotFoundError:
            structure = None
        rows.append([structure, rank, values])
    return {'rows': rows, 'found': True, 'total': len(ranks), 'job': job,
            'source': [joined('summary.csv'), len(raw), hashlib.sha256(raw).hexdigest()]}

def main(request):
    root = absolute(request['root'])
    with Directory(root) as base:
        if request['action'] == 'provenance':
            try:
                return evidence(base)
            except Fault as exc:
                if str(exc) == 'engine_unknown':
                    return {}
                raise
        if request['action'] == 'px':
            return px_table(base, request)
        if request['action'] == 'identity':
            return {'file': file_identity(base, request['path'], True)[1]}
        return native_models(base, request)
if not globals().get('INVENTORY_LIBRARY'):
    dispatch(main)


def inventory_pages(source, checkpoint):
    root = str(INVENTORY_ROOT)
    def read(action, **data):
        return main(dict(action=action, root=root, **data))
    def check_anchor():
        if read('identity', path=source['identity_path'])['file'][2] != source['identity_sha256']:
            raise ValueError('task_source_changed')
    check_anchor()
    declared = read('provenance').get('engine', '')
    if declared and declared != source['engine']:
        raise ValueError('engine_mismatch')
    after = ''
    slots = set()
    while True:
        checkpoint()
        batch = scan_page(dict(root=root, after=after, results_only=True))
        if not batch['complete']:
            raise ValueError('incomplete_model_inventory')
        specs = []
        for _, path, _ in batch['files']:
            slot = _native_slot(root, path, source['engine'])
            if slot:
                specs.append((path, *slot))
        for start in range(0, len(specs), 48):
            checkpoint()
            rows, files = [], []
            for engine, cid, seed, sample, structure, score, values in read(
                    'models', models=specs[start:start+48], engine=declared)['rows']:
                if engine != source['engine']:
                    raise ValueError('engine_mismatch')
                key = cid, seed, sample
                if seed is not None and sample is not None and key in slots:
                    raise ValueError('duplicate_model_identity')
                slots.add(key)
                model_id = structure[0]
                rows.append(dict(model_id=model_id, candidate_id=cid))
                for item, kind in ((structure, 'structure'), (score, 'score')):
                    if item:
                        files.append(dict(relative_path=item[0], kind=kind, model_id=model_id,
                                          expected_sha256=item[2]))
            yield dict(rows=rows, files=files)
        if not batch['next']:
            break
        after = batch['next']
    check_anchor()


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

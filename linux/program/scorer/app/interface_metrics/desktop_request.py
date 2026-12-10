"""Convert an already verified desktop snapshot; never infer antibody roles."""
from .io import Invalid, atomic_json, checked_path, digest, read_json, sha, verified_file

CANDIDATE_ROLES = {'vhh', 'heavy', 'light', 'antibody_heavy', 'antibody_light', 'candidate'}
TARGET_ROLES = {'target', 'antigen', 'receptor'}
ENGINES = {'af3': 'af3', 'boltz2': 'boltz2', 'esmfold2': 'esmfull', 'esmfull': 'esmfull', 'protenix': 'protenix', 'openfold3': 'openfold3'}


def prepare(root, payload, params):
    """Prefer an explicit, provenance-bound request when a project provides one.

    Otherwise use the live snapshot's exact IDs and input chain hashes. Native
    neighbors have engine-defined names; none is taken from a different model.
    Missing token maps produce partial metrics, never a guessed ESM mapping.
    """
    if payload.get('request_path'):
        request = read_json(checked_path(root, payload['request_path']), 128 * 1024**2)
        return request, []
    snapshot = payload.get('snapshot', {})
    engine = ENGINES.get(snapshot.get('engine'))
    if not engine:
        raise Invalid('engine_interface_adapter_not_supported')
    verified_file(root, snapshot.get('identity'), 128 * 1024**2)
    inputs = snapshot.get('task_inputs') or {}
    bindings = inputs.get('bindings', {})
    for key, name in inputs.get('source_paths', {}).items():
        verified_file(root, {'path': name, 'sha256': bindings.get(key)}, 128 * 1024**2)
    chains = {c['candidate_id']: c.get('chains', []) for c in inputs.get('candidates', [])}
    files = {}
    for f in snapshot.get('files', []):
        files.setdefault(f.get('model_id'), []).append(f)
    models, skipped = [], []
    for row in snapshot.get('rows', []):
        mid, cid = row.get('model_id'), row.get('candidate_id')
        try:
            records = files.get(mid, [])
            structs = [f for f in records if f['kind'] == 'structure']
            if len(structs) != 1 or not structs[0].get('expected_sha256'):
                raise Invalid('verified_model_source_missing')
            chain_records = chains.get(cid, [])
            sequence_hashes = {c['chain_id']: c['sequence_sha256'] for c in chain_records
                               if c.get('chain_id') and c.get('sequence_sha256')}
            candidate = [c['chain_id'] for c in chain_records if c.get('role') in CANDIDATE_ROLES and c.get('chain_id')]
            targets = [c['chain_id'] for c in chain_records if c.get('role') in TARGET_ROLES and c.get('chain_id')]
            antibodies = [c['chain_id'] for c in chain_records if c.get('role') in CANDIDATE_ROLES - {'candidate'} and c.get('chain_id')]
            if any(type(row.get(k)) is not int or row[k] < 0 for k in ('seed', 'sample')):
                raise Invalid('verified_seed_sample_missing')
            source = structs[0]
            model = verified_file(root, {'path': source['relative_path'], 'sha256': source['expected_sha256']}, params['max_file_bytes'])
            from .adapters import chain_hashes, structure
            residues, _ = structure(model, sequence_hashes or None)
            sequence_hashes = chain_hashes(residues)
            if model.suffix.lower() not in {'.cif', '.mmcif'}:
                raise Invalid('native_cif_required')
            from .native_projection import find_companions, esm_queue_map
            relatives = find_companions(root, engine, source['relative_path'])
            relatives.pop('native_request', None)  # Consumed only to construct the SHA-bound ESM token map below.
            bound = {f['relative_path']: f.get('expected_sha256') for f in records}
            specs = {}
            for role, relative in relatives.items():
                path = checked_path(root, relative)
                if path.stat().st_size > params['max_file_bytes']:
                    raise Invalid('source_file_too_large')
                checksum = source['expected_sha256'] if role == 'model' else sha(path)
                if bound.get(relative) and bound[relative] != checksum:
                    raise Invalid('source_sha256_changed')
                specs[role] = {'path': relative, 'sha256': checksum}
            if 'pae' in specs and 'token_map' not in specs:
                mapping = None
                if engine == 'boltz2':
                    from .native_boltz_map import token_map
                    mapping = token_map(model, checked_path(root, specs['pae']['path']), specs, params)
                elif engine == 'esmfull' and relatives['pae'].endswith('.npz'):
                    mapping = esm_queue_map(root, relatives, residues, specs, params)
                if mapping is not None:
                    relative = 'analysis/interface_metrics_inputs/maps/' + digest(specs) + '.json'
                    destination = checked_path(root, relative)
                    atomic_json(destination, mapping)
                    specs['token_map'] = {'path': relative, 'sha256': sha(destination)}
            models.append(dict(model_id=mid, candidate_id=cid, config_id=snapshot.get('group_id') or 'default',
                               engine=engine, seed=row['seed'], sample=row['sample'], sealed=True, files=specs,
                               chain_sequences_sha256=sequence_hashes, candidate_chains=candidate,
                               target_chains=targets, antibody_chains=antibodies))
        except (Invalid, OSError, KeyError, TypeError) as exc:
            skipped.append({'model_id': mid, 'reason': str(exc) if isinstance(exc, Invalid) else 'model_metadata_incomplete'})
    if not models:
        reasons = sorted({m['reason'] for m in skipped})
        raise Invalid('no_verified_models:' + ','.join(reasons[:4]))
    return {'schema_version': 1, 'models': models}, skipped

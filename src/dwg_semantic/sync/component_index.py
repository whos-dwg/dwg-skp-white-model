"""Verified incremental recognition; never a replacement for native mesh reads.

The last successful observation is a disposable, checksum-bound job-side index.
Every use requires a fresh complete native snapshot, including reference geometry.
"""
from __future__ import annotations

import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.geometry.source_delta import source_delta
from dwg_semantic.recognition.decision_binding import runtime_identity

SCHEMA = 'dwg-skp-component-index-v1'
INDEX_NAME = 'sync-component-index.json'


def snapshot_evidence(snapshot):
    return digest({k: snapshot.get(k) for k in
        ('root', 'containers', 'entities', 'protected_entities', 'references', 'global_read')} |
        {'model': {k: snapshot['model'].get(k) for k in ('guid', 'path')}})


def context_identity(document, context=None):
    from dwg_semantic.recognition.canonical_arrangement import SCHEMA as planar_contract
    return {'source': digest(document['intake']),
            'intent': digest(context['intent']) if context else None,
            'planar_geometry_contract':planar_contract,
            'runtime': runtime_identity()}


def bounds(row):
    points = (row.get('footprint') or {}).get('outer', [])
    if not points:
        points = [p for t in row.get('triangles_mm', []) for p in t]
    if not points:
        points = row.get('outer', [])
    return [min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points)] if points else None


def intersects(a, b):
    return a is None or b is None or (a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3])


def family_id(keys):
    return digest(sorted(keys))


def record_dependencies(snapshot, old, current, context=None):
    from dwg_semantic.sync.model_sources import _families, _opening_source_keys, _source_refs
    records = {}
    for members, keys in _families(snapshot, old, current):
        from dwg_semantic.recognition.annotation_bindings import applied_opening_height_bindings
        height_keys={k for r in applied_opening_height_bindings([m['provenance']for m in members],snapshot).values()
                     for k in r['source_entity_ids']}
        endpoint_keys={key for m in members for key in m['provenance'].get('source_endpoint_evidence',{}).get('source_entity_ids',[])}
        identity = family_id(keys)
        contract_keys={key for m in members for key in m['provenance'].get('source_planar_contract',{}).get('source_entity_ids',[])}
        records[identity] = {'kind': 'family', 'sources': sorted(keys | _opening_source_keys(
            [r['provenance'] for r in members], snapshot, old, current, (context or {}).get('rules')) | height_keys | endpoint_keys | contract_keys),
            'entity_ids': sorted(r['entity_id'] for r in members),
            'bounds': [bounds(r) for r in members], 'dependencies': []}
    for row in snapshot.get('protected_entities', []):
        if row.get('category') != 'slab':
            continue
        proof = row['provenance']
        keys = _source_refs(proof, old, current)
        saved = proof.get('model_sync_slab_state', {})
        config = saved.get('config', {})
        if not config:
            from dwg_semantic.sync.slab_sync import recover
            from dwg_semantic.core.live_plan_contract import LiveRepairError
            try: config = recover(row)
            except LiveRepairError: pass  # Unsupported slab stays protected.
        def refs(value):
            if isinstance(value, dict):
                for key, v in value.items():
                    if key in ('source_entity_ids', 'annotation_source_ids', 'reference_annotation_source_ids') and isinstance(v, list):
                        keys.update(v)
                    elif key == 'source_entity_id' and isinstance(v, str):
                        keys.add(v)
                    else:
                        refs(v)
            elif isinstance(value, list):
                for v in value: refs(v)
        refs(config)
        identity = 'slab:' + row['group_id']
        records[identity] = {'kind': 'slab', 'sources': sorted(keys), 'entity_ids': [row['entity_id']],
                             'bounds': [bounds(row)], 'dependencies': []}
        if proof.get('slab_role') == 'overhead_slab':
            for record in records.values():
                if record['kind'] == 'family' and any(intersects(bounds(row), b) for b in record['bounds']):
                    record['dependencies'].append(identity)
    return records


def make_index(document, sources, snapshot, context=None):
    from dwg_semantic.sync.model_sources import _index, _historical_sources
    old = _historical_sources(snapshot, _index(document), sources)
    result = {'schema': SCHEMA, 'context': context_identity(document, context),
              'snapshot_sha256': snapshot_evidence(snapshot), 'sources': deepcopy(sources),
              'components': record_dependencies(snapshot, old, sources, context)}
    result['sha256'] = digest(result)
    return result


def load_index(path, document, snapshot, context=None):
    if path is None or not Path(path).is_file():
        return None, 'missing'
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return validate_index(value, document, snapshot, context)
    except (ValueError, KeyError, TypeError, OSError):
        return None, 'corrupt'


def validate_index(value, document, snapshot, context=None):
    try:
        value = deepcopy(value)
        checksum = value.pop('sha256')
        if value.get('schema') != SCHEMA or digest(value) != checksum:
            return None, 'corrupt'
        value['sha256'] = checksum
        if value['context'] != context_identity(document, context):
            return None, 'source_decision_rules_or_runtime_changed'
        if value['snapshot_sha256'] != snapshot_evidence(snapshot):
            return None, 'native_model_changed_or_undo_redo'
        if not isinstance(value['sources'], dict) or not isinstance(value['components'], dict):
            return None, 'corrupt'
        # Rebuild cheap identity/dependency records from genuine native evidence.
        # A stale/corrupt edge must not omit a host or a roof dependency.
        from dwg_semantic.sync.model_sources import _index, _historical_sources
        old = _historical_sources(snapshot, _index(document), value['sources'])
        if value['components'] != record_dependencies(snapshot, old, value['sources'], context):
            return None, 'corrupt_dependencies'
        return value, 'verified'
    except (ValueError, KeyError, TypeError, OSError):
        return None, 'corrupt'


def source_influence(previous, current, delta):
    from dwg_semantic.geometry.openings.selection_openings import _entity_polygon
    def extent(e):
        if e is None: return None
        p = _entity_polygon(e)
        if p is not None: return list(p.bounds)
        # No fabricated shape for linework or unsupported evidence.
        return None
    return [{'source_entity_id': k, 'change': change, 'old_bounds_mm': extent(previous.get(k)),
             'new_bounds_mm': extent(current.get(k))}
            for change, keys in delta.items() for k in keys]


def affected_components(index, current):
    if index is None:
        return None, None
    delta = source_delta(index['sources'], current)
    changed = set().union(*map(set, delta.values()))
    affected = {k for k, r in index['components'].items() if changed.intersection(r['sources'])}
    while True:
        closure = affected | {k for k, r in index['components'].items() if set(r['dependencies']) & affected}
        if closure == affected:
            break
        affected = closure
    return affected, delta


def persist_verified(path, index):
    """Publish one complete generation; no partial JSON is ever visible."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            json.dump(index, stream, ensure_ascii=False, allow_nan=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if Path(temporary).exists(): Path(temporary).unlink()

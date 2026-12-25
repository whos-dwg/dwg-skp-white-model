"""One explicit, replayable source constructor; no approval or model writes.

The directed native LINE supplies the two flat ends. Job decisions supply its
side, thickness and resolution; effective job dimensions supply the Z range.
Contours and claimed source hashes are never used as construction inputs.
"""

import math
from copy import deepcopy

from shapely.geometry import Polygon

from dwg_semantic.core.primitives import finite_number

FIELDS = ('method', 'side', 'thickness_mm', 'precision_mm')
METHOD = 'directed_line_strip_v1'
MANIFEST_FIELDS = ('source_path', 'source_sha256', 'dependencies', 'units', 'input_units', 'scale_to_mm')
IDENTITY_FIELDS = ('type', 'source_file', 'source_id', 'source_handle', 'handle', 'instance_path',
                   'layer', 'original_layer', 'effective_layer', 'normal', 'normal_world', 'transform', 'transform_world')


def _number(value, name, *, positive=False):
    if not finite_number(value) or positive and value <= 0:
        raise ValueError('Source construction requires a finite ' + name)
    return float(value)


def _spec(value):
    if (not isinstance(value,dict)or not set(FIELDS)<=set(value)
            or set(value)-set(FIELDS)-{'source_entity_id','boundary_source_entity_ids'}or value.get('method')!=METHOD):
        raise ValueError('Unsupported or incomplete source construction; explicit line-strip recipe required')
    if value['side'] not in ('left', 'right', 'center'):
        raise ValueError('Source construction side must be explicit: left, right or center')
    result={'method': METHOD, 'side': value['side'],
            'thickness_mm': _number(value['thickness_mm'], 'thickness_mm', positive=True),
            'precision_mm': _number(value['precision_mm'], 'precision_mm', positive=True)}
    if 'source_entity_id'in value:
        if not isinstance(value['source_entity_id'],str)or not value['source_entity_id']:
            raise ValueError('An exact native construction source ID is required')
        result['source_entity_id']=value['source_entity_id']
    if 'boundary_source_entity_ids'in value:
        ids=value['boundary_source_entity_ids']
        if ('source_entity_id'not in result or not isinstance(ids,list)or not ids
                or any(not isinstance(k,str)or not k for k in ids)or len(ids)!=len(set(ids))):
            raise ValueError('Exact distinct boundary dependencies require an explicit candidate anchor')
        result['boundary_source_entity_ids']=list(ids)
    return result


def reconstruct_line_strip(document, source_ids, spec, base_z_mm, height_mm, *, decision_id):
    from dwg_semantic.recognition.source_entities import entity_key, model_entities
    from dwg_semantic.core.primitives import source_plane
    spec = _spec(spec)
    if not isinstance(decision_id, str) or not decision_id:
        raise ValueError('Source construction requires its exact job decision identity')
    manifest = {key: deepcopy(document.get('intake', {}).get(key)) for key in MANIFEST_FIELDS}
    if manifest['units'] != 'mm':
        raise ValueError('Source construction requires normalized mm units')
    _number(manifest['scale_to_mm'], 'scale_to_mm', positive=True)
    if not isinstance(source_ids,list)or not source_ids or len(source_ids)!=len(set(source_ids)):
        raise ValueError('Distinct complete constructor dependencies required')
    anchor=spec.get('source_entity_id')
    if anchor is not None and anchor not in source_ids:
        raise ValueError('Construction anchor must belong to this exact candidate')
    if len(source_ids)!=1 and anchor is None:
        raise ValueError('Line-strip construction requires exactly one complete placed native LINE')
    source_ids=list(dict.fromkeys([*source_ids,*spec.get('boundary_source_entity_ids',[])]))
    matches = [e for e in model_entities(document) if entity_key(e) in source_ids]
    chosen=[e for e in matches if entity_key(e)==(anchor or source_ids[0])]
    if len(matches)!=len(source_ids)or len(chosen)!=1 or chosen[0].get('type')!='LINE'or chosen[0].get('unsupported'):
        raise ValueError('Line-strip native source is absent, ambiguous or unsupported')
    entity = chosen[0]
    plane = source_plane(entity)
    if plane['nonplanar'] or plane['plane_z_mm'] is None:
        raise ValueError('Line-strip source must be horizontal; projection was not authorized')
    ends = []
    for key in ('start', 'end'):
        point = entity.get(key + '_world') or entity.get(key)
        if isinstance(point, dict):
            xyz = [point.get(axis, entity.get('elevation', 0)) if axis == 'z' else point.get(axis) for axis in ('x', 'y', 'z')]
        elif isinstance(point, (list, tuple)) and len(point) in (2, 3):
            xyz = [*point[:2], point[2] if len(point) == 3 else entity.get('elevation', 0)]
        else:
            raise ValueError('Complete native source endpoints required')
        ends.append([_number(value, 'source endpoint') for value in xyz])
    a, b = ends
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    if length <= 0:
        raise ValueError('Source line has zero length')
    nx, ny = -(b[1] - a[1]) / length, (b[0] - a[0]) / length
    width = spec['thickness_mm']
    lo, hi = {'left': (0, width), 'right': (-width, 0), 'center': (-width / 2, width / 2)}[spec['side']]
    polygon = Polygon([(p[0] + nx * distance, p[1] + ny * distance) for p, distance in ((a, lo), (b, lo), (b, hi), (a, hi))])
    if polygon.is_empty or not polygon.is_valid or polygon.area <= 0:
        raise ValueError('Source line strip cannot form positive bounded material')
    from dwg_semantic.recognition.plan_geometry import SourceIndex
    if spec.get('boundary_source_entity_ids'):
        index=SourceIndex({'intake':document.get('intake',{}),'entities':matches})
        for key in spec['boundary_source_entity_ids']:
            boundary=index.by_id[key]
            if (boundary.get('type')!='LINE'or boundary.get('unsupported')
                    or any(boundary.get(k)!=entity.get(k)for k in ('source_file','instance_path','layer'))
                    or index.planes[key]['nonplanar']or index.planes[key]['plane_z_mm']!=plane['plane_z_mm']
                    or sum(line.intersection(polygon.boundary.buffer(spec['precision_mm'])).length for line in index.lines_by_id[key])<=spec['precision_mm']):
                raise ValueError('Added boundary source has no actual same-instance finite strip-boundary contribution')
    base = _number(base_z_mm, 'base_z_mm')
    top = _number(base + _number(height_mm, 'height_mm', positive=True), 'top_z_mm')
    proof = {**spec, 'decision_id': decision_id, 'source_entity_ids': list(source_ids),
             'source_entities': deepcopy(matches), 'source_manifest': manifest,
             'base_z_mm': base, 'top_z_mm': top}
    return polygon, proof


def sync_line_strip_profile(document, proofs, keys, decisions, baseline_entities):
    """Replay saved construction and current raw source, preserving native cuts."""
    from dwg_semantic.recognition.source_entities import entity_key, model_entities
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    contracts = [p.get('source_construction') for p in proofs]
    if not contracts or any(not isinstance(c, dict) for c in contracts):
        raise ValueError('Source construction is incomplete across this family; review required')
    first = contracts[0]
    if first.get('source_entity_id')is not None:
        raise ValueError('Explicit candidate-anchor material needs complete fresh family preparation; legacy single-strip sync cannot flatten its dependencies')
    if any(c != first for c in contracts):
        raise ValueError('Conflicting applied source constructions; review required')
    spec = _spec({key: first[key] for key in FIELDS})
    ids = first['source_entity_ids']
    historical = {'intake': deepcopy(first['source_manifest']), 'entities': deepcopy(first['source_entities'])}
    previous, checked = reconstruct_line_strip(historical, ids, spec, first['base_z_mm'],
        first['top_z_mm'] - first['base_z_mm'], decision_id=first['decision_id'])
    if checked != first or set(ids) != set(keys):
        raise ValueError('Stored source construction does not match its complete raw dependencies')
    if any(baseline_entities.get(entity_key(e)) != e for e in first['source_entities']):
        raise ValueError('Stored source lines differ from the immutable or last-applied source baseline')
    if {key: document.get('intake', {}).get(key) for key in MANIFEST_FIELDS} != first['source_manifest']:
        raise ValueError('Source construction identity or units changed; review required')
    current = [e for e in model_entities(document) if entity_key(e) in ids]
    if len(current) != 1 or any(current[0].get(key) != first['source_entities'][0].get(key) for key in IDENTITY_FIELDS):
        raise ValueError('Source construction instance, role or native type changed; review required')
    if not decisions:
        raise ValueError('Approved job construction intent required; legacy evidence cannot supply intent')
    layer = _raw_layer(current[0], decisions.get('source_tag_policy', 'effective'))
    overrides = decisions.get('object_overrides', {})
    config = {**(decisions.get('layer_mapping', {}).get(layer) or {}),
              **(overrides.get(ids[0]) or {}), **(overrides.get(first['decision_id']) or {})}
    if _spec(config.get('source_construction')) != spec or config.get('footprint'):
        raise ValueError('Source construction side, thickness or precision intent changed; review required')
    base = config.get('base_z_mm', 0)
    height = config.get('height_mm', decisions.get('default_height_mm'))
    if base != first['base_z_mm'] or height is not None and base + height != first['top_z_mm']:
        raise ValueError('Source construction vertical intent changed; review required')
    polygon, fresh = reconstruct_line_strip(document, ids, spec, first['base_z_mm'],
        first['top_z_mm'] - first['base_z_mm'], decision_id=first['decision_id'])
    from dwg_semantic.core.primitives import source_plane
    old_z = source_plane(first['source_entities'][0])['plane_z_mm']
    new_z = source_plane(current[0])['plane_z_mm']
    if old_z != new_z:
        raise ValueError('Source construction plane Z changed; review required')
    return {'material': polygon, 'previous_material': previous, 'plane_z_mm': new_z,
            'source_construction': fresh}

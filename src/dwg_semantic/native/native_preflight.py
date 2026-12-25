"""Prepare and probe reviewed geometry before approval, in disposable SDK models."""
import ctypes
import hashlib
import math
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path

from shapely.geometry import Polygon

from dwg_semantic.core.primitives import json_sha256 as fingerprint


def probe_geometry_identity(group):
    """All geometric inputs actually consumed by the native probe.

    Component names, source IDs and audit/config digests do not alter these
    inputs. Kernel and historical authority are checked separately by callers.
    """
    def contours(rows):
        return [{key: row[key] for key in ('outer', 'holes') if key in row} for row in rows]

    value = {key: group[key] for key in ('mode', 'outer', 'holes') if key in group}
    if group.get('parts') is not None:
        value['parts'] = contours(group['parts'])
    if group.get('mode') == 'boundary_mesh':
        if 'faces' in group:
            value['faces'] = contours(group['faces'])
    else:
        value.update({key: group[key] for key in ('base_z_mm', 'height_mm') if key in group})
    return fingerprint(value)


@lru_cache(maxsize=8)
def _library_sha256(path, _size, _mtime_ns):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def probe_native_geometry(payload, cache):
    from dwg_semantic.geometry.mesh_audit import _extrusion, _volume
    from dwg_semantic.geometry.geometry_support import _audit_footprint
    from dwg_semantic.native.skp_native import Native, discover_library
    try:
        library = discover_library()
    except (FileNotFoundError, OSError, RuntimeError):
        return {'schema': 'dwg-native-preflight-v1', 'available': False,
                'status': 'native_sdk_unavailable', 'checks': []}
    # A different installed kernel invalidates the probe even if Python did not change.
    library = library.resolve()
    stat = library.stat()
    kernel = _library_sha256(str(library), stat.st_size, stat.st_mtime_ns)
    checks = []
    with ExitStack() as stack:
        api = None
        def probe(group):
            nonlocal api
            if api is None:
                api = stack.enter_context(Native(path=library))
            model = api.create('SUModelCreate')
            try:
                parent = api.get('SUModelGetEntities', model)
                ref, entities = api.group(parent, 'Native preflight')
                faces = ([(f['outer'], f.get('holes', [])) for f in group['faces']]
                         if group.get('mode') == 'boundary_mesh' else _extrusion(group))
                condition = api.solid_geometry(ref, entities, faces,
                    minimum_clearance_mm=_audit_footprint(group).minimum_clearance)
                edges = api.edges(entities)
                native_faces = api.refs('SUEntitiesGetNumFaces', 'SUEntitiesGetFaces', entities)
                closed = bool(edges and native_faces) and all(
                    api.count('SUEdgeGetNumFaces', edge) == 2 for edge in edges)
                transform = api.group_transform(ref)
                volume = _volume([tri for face in native_faces for tri in api.triangle_mesh(face, transform)])
                expected = (Polygon(group['outer'], group.get('holes', [])).area * group['height_mm']
                            if group.get('mode') != 'boundary_mesh' else None)
                from dwg_semantic.geometry.geometry_support import volume_tolerance
                area=Polygon(group['outer'],group.get('holes',[])).area
                volume_ok = math.isfinite(volume) and volume > 0 and (
                    expected is None or abs(volume - expected) <= volume_tolerance(expected,area,absolute=.01,relative=1e-6))
                return {'pass': closed and volume_ok,
                        'closed': closed, 'face_count': len(native_faces), 'edge_count': len(edges),
                        'volume_mm3': volume, 'expected_volume_mm3': expected,
                        'construction_scale': condition['scale']}
            except (ValueError, TypeError, KeyError, RuntimeError, OverflowError) as error:
                return {'pass': False, 'error': str(error)}
            finally:
                api.call('SUModelRelease', ctypes.byref(model))
        for group in payload.get('groups', []):
            from dwg_semantic.core.workflow_observation import measured
            group_digest = fingerprint(group)
            try:
                identity = probe_geometry_identity(group)
            except (KeyError, ValueError, TypeError, OverflowError):
                identity = group_digest  # Still let the probe report malformed geometry.
            result = cache.run('native_component', {'kernel': kernel, 'geometry': identity},
                               lambda: measured('sdk_component_probe', probe, group), copy_result=False)
            # The published digest still binds the current complete component.
            checks.append({**result, 'component_id': group.get('id'), 'geometry_sha256': group_digest})
    for row in checks:
        if not row['pass']:
            payload['blockers'].append({'code': 'native_geometry_preflight_failed',
                                        'component_id': row['component_id'], 'details': row})
    return {'schema': 'dwg-native-preflight-v1', 'available': True,
            'native_library_sha256': kernel, 'status': 'pass' if all(r['pass'] for r in checks) else 'fail',
            'checks': checks}

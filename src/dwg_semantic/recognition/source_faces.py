"""Replay selected straight-native arrangement cells by labelled topology."""
import hashlib
import math
from copy import deepcopy
from pathlib import Path

from shapely import set_precision, snap
from shapely.geometry import LineString, MultiLineString, MultiPoint, Point, Polygon
from shapely.ops import polygonize, unary_union

from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.recognition.plan_geometry import SourceIndex, node_linework, shape_of
from dwg_semantic.recognition.source_construction import IDENTITY_FIELDS, MANIFEST_FIELDS

METHOD = 'native_line_faces_v1'


def _graph(document, ids, precision):
    from dwg_semantic.recognition.source_entities import entity_key
    if (not isinstance(precision, (int, float)) or isinstance(precision, bool)
            or not math.isfinite(precision) or precision <= 0):
        raise ValueError('Native face precision must be explicit and positive')
    if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)):
        raise ValueError('Complete distinct placed source IDs required')
    intake = document.get('intake', {})
    if (intake.get('units') != 'mm' or not isinstance(intake.get('scale_to_mm'), (int, float))
            or isinstance(intake['scale_to_mm'],bool) or not math.isfinite(intake['scale_to_mm']) or intake['scale_to_mm'] <= 0):
        raise ValueError('Native face requires normalized mm and its original scale')
    subset = {'intake': deepcopy(intake)}
    for field in ('entities', 'resolved_instances'):
        subset[field] = [e for e in document.get(field, []) if entity_key(e) in ids]
    index = SourceIndex(subset, precision=precision)
    if set(index.by_id) != set(ids):
        raise ValueError('Native face source is missing or has changed placed identity')
    planes = {index.planes[k]['plane_z_mm'] for k in ids}
    if None in planes or len(planes) != 1 or any(index.planes[k]['nonplanar'] for k in ids):
        raise ValueError('Native face sources must have one unchanged horizontal plane')
    rows = []
    for key in sorted(ids):
        e = index.by_id[key]
        if (e.get('type') not in {'LINE', 'LWPOLYLINE', 'POLYLINE'} or e.get('unsupported')
                or any(e.get('bulges', [])) or any(isinstance(v, dict) and v.get('bulge', 0)
                    for v in e.get('vertices_world', e.get('vertices', [])))):
            raise ValueError('Native face supports complete straight LINE/polyline sources only: ' + key)
        for no, line in enumerate(index.lines_by_id[key]):
            coords = list(line.coords)
            for segment, (a, b) in enumerate(zip(coords, coords[1:])):
                if a == b:
                    raise ValueError('Native face source segment collapsed')
                rows.append({'id': digest([key, no, segment]), 'role': 'native_source_line',
                             'source_entity_ids': [key], 'coordinates': [list(a), list(b)]})
    if not rows:
        raise ValueError('Native face has no complete source linework')
    # Use precisely the native-face producer's existing shared-endpoint kernel.
    lines=[LineString(row['coordinates'])for row in rows]
    targets=sorted({(round(p[0]/precision)*precision,round(p[1]/precision)*precision)
                    for line in lines for p in (line.coords[0],line.coords[-1])})
    common=snap(MultiLineString(lines),MultiPoint(targets),precision*1.01)
    routes=list(zip(rows,common.geoms));support=[]
    noded=unary_union(common)
    noded_routes=[noded]if noded.geom_type=='LineString'else list(noded.geoms)
    atoms=[LineString([a,b])for route in noded_routes for a,b in zip(route.coords,list(route.coords)[1:])if a!=b]
    for atom in atoms:
        rounded=set_precision(atom,precision)
        if rounded.is_empty:continue
        # Retain labels at the SAME operation boundary as node_linework:
        # intersections first, grid reduction second. Rounding a long source
        # first loses the identity of short, legitimately rounded corner atoms.
        a,b=atom.coords[0],atom.coords[-1]
        labels=[]
        for row,route in routes:
            for c,d in zip(route.coords,list(route.coords)[1:]):
                line=LineString([c,d]);dot=(b[0]-a[0])*(d[0]-c[0])+(b[1]-a[1])*(d[1]-c[1])
                if abs(dot)<.9*atom.length*line.length:continue
                if max(line.distance(Point(a)),line.distance(Point(b)))>precision*1e-4:continue
                labels.append((row['id'],1 if dot>0 else -1))
        if not labels:raise ValueError('Native noded atom has no actual source support at '+repr((a,b)))
        for a,b in zip(rounded.coords,list(rounded.coords)[1:]):
            if a==b:continue
            for label,sign in labels:
                support.append((label,LineString([a,b]if sign>0 else[b,a])))
    network=node_linework(lines,precision)
    def cycle(ring):
        tokens=[]
        for a,b in zip(ring.coords,list(ring.coords)[1:]):
            labels={}
            for label,line in support:
                c,d=line.coords[0],line.coords[-1]
                dot=(b[0]-a[0])*(d[0]-c[0])+(b[1]-a[1])*(d[1]-c[1])
                if abs(dot)<.9*math.dist(a,b)*line.length:continue
                if max(line.distance(Point(a)),line.distance(Point(b)))>precision*1.01:continue
                sign=1 if dot>0 else -1
                if label in labels and labels[label]!=sign:
                    raise ValueError('Ambiguous native source edge direction')
                labels[label]=sign
            if not labels:raise ValueError('Unlabelled native face boundary at '+repr((a,b)))
            token=tuple(sorted(labels.items()))
            if not tokens or token!=tokens[-1]:tokens.append(token)
        if len(tokens)>1 and tokens[0]==tokens[-1]:tokens.pop()
        reverse=[tuple((label,-sign)for label,sign in token)for token in reversed(tokens)]
        return min(tuple(seq[i:]+seq[:i])for seq in (tokens,reverse)for i in range(len(seq)))
    cells = {}
    for polygon in polygonize(network):
        key = digest({'outer': cycle(polygon.exterior), 'holes': sorted(cycle(r) for r in polygon.interiors)})
        if key in cells:
            raise ValueError('Native face topology has no unique cell identity')
        cells[key] = polygon
    return index, cells, next(iter(planes))


def capture(document, source_ids, selected, *, precision_mm, decision_id):
    from dwg_semantic.recognition.closed_profile_evidence import _native_insunits
    native_units=_native_insunits(document)
    if native_units is None:raise ValueError('Native source INSUNITS metadata is required')
    index, cells, plane = _graph(document, source_ids, precision_mm)
    region = shape_of(selected)
    if region.geom_type != 'Polygon' or not region.is_valid or region.area <= 0:
        raise ValueError('An existing valid selected native face is required')
    chosen = sorted(k for k, p in cells.items() if region.covers(p.representative_point()))
    rebuilt = unary_union([cells[k] for k in chosen])
    if (not chosen or rebuilt.geom_type != 'Polygon' or rebuilt.symmetric_difference(region).area > precision_mm**2
            or len(rebuilt.interiors) != len(region.interiors)
            or any(rebuilt.covers(Polygon(r).representative_point()) for r in region.interiors)):
        raise ValueError('Selected material is not a unique union of complete native arrangement cells')
    return {'method': METHOD, 'decision_id': decision_id, 'precision_mm': precision_mm,
            'source_entity_ids': sorted(source_ids), 'source_entities': [deepcopy(index.by_id[k]) for k in sorted(source_ids)],
            'source_manifest': {k: deepcopy(document.get('intake', {}).get(k)) for k in MANIFEST_FIELDS},
            'plane_z_mm': plane, 'native_insunits':native_units,'topology_cells': sorted(cells), 'selected_cells': chosen,
            'implementation_sha256': implementation_identity()}


def implementation_identity():
    from dwg_semantic.recognition import canonical_arrangement as canonical_arrangement
    from dwg_semantic.recognition import plan_geometry as plan_geometry
    return digest({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                   (Path(__file__), Path(canonical_arrangement.__file__), Path(plan_geometry.__file__))})


def replay(document, contract):
    from dwg_semantic.recognition.closed_profile_evidence import _native_insunits
    if _native_insunits(document)!=contract.get('native_insunits') or contract.get('native_insunits')is None:
        raise ValueError('Native source INSUNITS metadata changed or is missing')
    if contract.get('method') != METHOD or contract.get('implementation_sha256') != implementation_identity():
        raise ValueError('Native face constructor method or generator changed; review required')
    if {k: document.get('intake', {}).get(k) for k in MANIFEST_FIELDS} != contract['source_manifest']:
        raise ValueError('Native face source identity, units or scale changed')
    index, cells, plane = _graph(document, contract['source_entity_ids'], contract['precision_mm'])
    if sorted(cells) != contract['topology_cells'] or plane != contract['plane_z_mm']:
        raise ValueError('Native face topology/plane changed or is ambiguous')
    originals = {e['entity_id']: e for e in contract['source_entities']}
    if any(index.by_id[k].get(f) != originals[k].get(f) for k in index.by_id for f in IDENTITY_FIELDS):
        raise ValueError('Native face placed source type, role or identity changed')
    selected = contract['selected_cells']
    if not selected or len(set(selected)) != len(selected) or any(k not in cells for k in selected):
        raise ValueError('Native face selected-cell contract is incomplete')
    result = unary_union([cells[k] for k in selected]).normalize()
    if result.geom_type != 'Polygon' or not result.is_valid or result.area <= 0:
        raise ValueError('Native face no longer forms one bounded material domain')
    fresh = deepcopy(contract)
    fresh['source_entities'] = [deepcopy(index.by_id[k]) for k in sorted(index.by_id)]
    return result, fresh

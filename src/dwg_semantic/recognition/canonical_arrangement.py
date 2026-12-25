"""Labelled common planar arrangement; construction is recomputed, not trusted.

Every source, producer boundary and verified guide enters the same snap/noding
operation. Rational intersections precede grid rounding. Labels survive every
split, including intersections created by rounding, so a guide is never rounded
independently and subsequently matched to the nearest material edge.
"""

import hashlib
import json
import math
from collections import defaultdict
from fractions import Fraction

from shapely import get_coordinates, set_coordinates, snap
from shapely.geometry import GeometryCollection, LineString, MultiPoint, Polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import json_sha256 as digest

SCHEMA = 'dwg-common-planar-arrangement-v1'


def rational(value):
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        raise ValueError('Finite planar coordinates required')
    try:result=Fraction(str(value))
    except (ValueError,TypeError,ZeroDivisionError)as error:
        raise ValueError('Finite rational planar coordinate required')from error
    if not math.isfinite(float(result)):raise ValueError('Finite planar coordinates required')
    return result


def point(value):
    return tuple(rational(x) for x in value[:2])


def cross(a, b):
    return a[0]*b[1]-a[1]*b[0]


def sub(a, b):
    return (a[0]-b[0], a[1]-b[1])


def station(p, a, b):
    d = sub(b, a)
    return (p[0]-a[0])/d[0] if d[0] else (p[1]-a[1])/d[1]


def on_segment(p, a, b):
    return a != b and cross(sub(p, a), sub(b, a)) == 0 and 0 <= station(p, a, b) <= 1


def intersection(a, b, c, d, *, extend_second=False):
    """Exact finite first support and optionally infinite second constructor."""
    a, b, c, d = map(point, (a, b, c, d))
    u, v = sub(b, a), sub(d, c)
    divisor = cross(u, v)
    if not divisor:
        raise ValueError('Unique transverse native intersection required')
    t, s = cross(sub(c, a), v)/divisor, cross(sub(c, a), u)/divisor
    if not 0 <= t <= 1 or (not extend_second and not 0 <= s <= 1):
        raise ValueError('Intersection lacks finite native support')
    return (a[0]+u[0]*t, a[1]+u[1]*t), t, s


def _split(routes):
    """Node all paths together, carrying input labels through exact splits."""
    segments = [(label, a, b) for label, coords in routes.items()
                for a, b in zip(coords, coords[1:]) if a != b]
    shapes = [LineString([(float(x), float(y)) for x, y in (a, b)]) for _, a, b in segments]
    tree = STRtree(shapes)
    cuts = [{a, b} for _, a, b in segments]
    for i, (_, a, b) in enumerate(segments):
        for j in tree.query(shapes[i]):
            j = int(j)
            if j <= i:
                continue
            _, c, d = segments[j]
            if cross(sub(b, a), sub(d, c)):
                try:
                    p, _, _ = intersection(a, b, c, d)
                except ValueError:
                    continue
                cuts[i].add(p); cuts[j].add(p)
            elif cross(sub(c, a), sub(b, a)) == 0:
                for p in (a, b, c, d):
                    if on_segment(p, a, b): cuts[i].add(p)
                    if on_segment(p, c, d): cuts[j].add(p)
    result = defaultdict(list)
    for (label, a, b), nodes in zip(segments, cuts):
        ordered = sorted(nodes, key=lambda p: station(p, a, b))
        dest = result[label]
        if dest and dest[-1] != ordered[0]:
            raise ValueError('Disconnected labelled input chain')
        dest.extend(ordered if not dest else ordered[1:])
    return dict(result)


def _round(p, grid):
    def coordinate(x):
        q = x/grid + Fraction(1, 2)
        return (q.numerator//q.denominator)*grid
    return tuple(coordinate(x) for x in p)


def _dedup(coords):
    return [p for i, p in enumerate(coords) if not i or p != coords[i-1]]


def _producer_source_routes(rows, grid):
    """Normalize uniquely source-supported producer edges onto finite originals.

    This is an edge relation, not replacement by a native polygon. Unsupported
    producer edges, native holes and verified constructions remain independent
    labelled inputs. All movements and source labels enter the receipt.
    """
    routes={r['id']:[point(p)for p in r['coordinates']]for r in rows}
    natives=[r for r in rows if r['role']=='native_source_line' and len(routes[r['id']])==2]
    native_sources={r['id']:set(r.get('source_entity_ids',[]))for r in natives}
    shapes=[LineString([(float(x),float(y))for x,y in routes[r['id']]])for r in natives]
    tree=STRtree(shapes);limit=grid*Fraction(101,100);audit=[]
    for row in rows:
        coords=routes[row['id']]
        if row['role']!='current_source_producer_material' or len(coords)!=2:continue
        a,b=coords
        if sum((b[n]-a[n])**2 for n in(0,1))<=4*grid*grid:continue
        physical=set(row.get('source_entity_ids',[]));matches={}
        shape=LineString([(float(x),float(y))for x,y in coords])
        for no in tree.query(shape.buffer(float(limit),cap_style=2).envelope):
            native=natives[int(no)]
            if not physical.intersection(native.get('source_entity_ids',[])):continue
            c,d=routes[native['id']];delta=sub(d,c);size=sum(x*x for x in delta)
            if not size:continue
            projected=[];movement=[]
            for p in coords:
                t=sum((p[n]-c[n])*delta[n]for n in(0,1))/size
                t=max(Fraction(0),min(Fraction(1),t))
                q=tuple(c[n]+t*delta[n]for n in(0,1))
                projected.append(q);movement.append(sum((p[n]-q[n])**2 for n in(0,1)))
            if max(movement)>limit*limit or projected[0]==projected[1]:continue
            matches.setdefault(tuple(projected),[]).append(native['id'])
        if len(matches)!=1:continue
        normalized,native_ids=next(iter(matches.items()))
        if list(normalized)==coords:continue
        routes[row['id']]=list(normalized)
        audit.append({'producer_edge_id':row['id'],'finite_native_edge_ids':sorted(native_ids),
            'source_entity_ids':sorted(physical.intersection(set().union(*(native_sources[k]for k in native_ids)))),
            'raw_producer_coordinates':[[str(x),str(y)]for x,y in coords],
            'finite_source_coordinates':[[str(x),str(y)]for x,y in normalized],
            'maximum_endpoint_displacement_mm':max(math.dist([float(x)for x in p],[float(x)for x in q])for p,q in zip(coords,normalized)),
            'declared_grid_mm':float(grid),'method':'unique_same_source_finite_edge_support'})
    return routes,audit


def _snap_shared_atoms(routes, target_shape, grid):
    """Coincident labels use one snapped atom, independent of ring traversal."""
    cache={};output={}
    for label,coords in routes.items():
        chain=[]
        for a,b in zip(coords,coords[1:]):
            if a==b:continue
            key=tuple(sorted((a,b)))
            if key not in cache:
                line=LineString([(float(x),float(y))for x,y in key])
                atom=[point(p)for p in snap(line,target_shape,float(grid)*1.01).coords]
                # A graph node has one image regardless of the atom's length,
                # orientation or nearby targets selected by GEOS heuristics.
                atom[0],atom[-1]=_round(key[0],grid),_round(key[1],grid)
                cache[key]=atom
            atom=cache[key] if a==key[0] else list(reversed(cache[key]))
            if chain and chain[-1]!=atom[0]:
                raise ValueError('Shared atom snapping disconnected a labelled source route')
            chain.extend(atom if not chain else atom[1:])
        output[label]=chain
    return output


def lattice_shape(geometry, precision, origin=(0,0), *, to_world=False):
    """Exact declared-grid conversion, never round an off-grid model point."""
    grid=rational(precision);origin=point(origin)
    def one(x,y,z=None):
        result=[]
        for value,base in zip((x,y),origin):
            if to_world:
                q=rational(value)
                if q.denominator!=1:raise ValueError('Unlabelled nongrid intersection in common graph')
                result.append(float(base+q*grid))
            else:
                q=(rational(value)-base)/grid
                if q.denominator!=1:raise ValueError('Actual model coordinate is outside its declared common lattice')
                if abs(q)>2**52:raise ValueError('Common local lattice exceeds exact integer kernel range')
                result.append(int(q))
        return tuple(result)
    coordinates=get_coordinates(geometry)
    for i,(x,y)in enumerate(coordinates):coordinates[i]=one(x,y)
    return set_coordinates(geometry,coordinates)


class CanonicalArrangement:
    def __init__(self, rows, precision, *, context):
        self.precision = float(precision)
        if not math.isfinite(self.precision) or self.precision <= 0:
            raise ValueError('Positive common precision required')
        self.rows = {r['id']: r for r in rows}
        if len(self.rows) != len(rows) or any(not r.get('role') for r in rows):
            raise ValueError('Unique typed arrangement input labels required')
        grid = rational(precision)
        # This is the source kernel's common endpoint operation, applied once
        # to the complete set, including verified guides and producer rings.
        supported_routes,support_audit=_producer_source_routes(rows,grid)
        native_routes = _split(supported_routes)
        targets = sorted({_round(p, grid) for route in native_routes.values() for p in route})
        target_shape = MultiPoint([(float(x), float(y)) for x, y in targets])
        routes = _snap_shared_atoms(native_routes,target_shape,grid)
        routes = _split(routes)
        routes = {k: _dedup([_round(p, grid) for p in v]) for k, v in routes.items()}
        for iteration in range(12):
            noded = _split(routes)
            updated = {k: _dedup([_round(p, grid) for p in v]) for k, v in noded.items()}
            if updated == routes:
                if noded!=routes:raise ValueError('Precision cannot preserve complete labelled noding')
                break
            routes = updated
        else:
            raise ValueError('Common arrangement did not reach stable labelled noding')
        if any(len(v) < 2 for v in routes.values()) or set(routes) != set(self.rows):
            raise ValueError('Common precision collapsed a complete source/guide chain')
        self.routes = routes
        self.edges = defaultdict(set)
        for label, coords in routes.items():
            for a, b in zip(coords, coords[1:]):
                if a != b: self.edges[tuple(sorted((a, b)))].add(label)
        self.origin=tuple(min(p[a]for route in routes.values()for p in route)for a in (0,1))
        def grid_line(edge):
            return LineString([[int((p[a]-self.origin[a])/grid)for a in (0,1)]for p in edge])
        self.grid_geometry=unary_union([grid_line(edge)for edge in self.edges])if self.edges else GeometryCollection()
        self.geometry=lattice_shape(self.grid_geometry,precision,self.origin,to_world=True)
        self.grid_cells=list(polygonize(self.grid_geometry))
        self.cells=[lattice_shape(p,precision,self.origin,to_world=True)for p in self.grid_cells]
        self.context = context
        mapping = [{'id': k, 'role': self.rows[k]['role'],
                    'source_entity_ids': self.rows[k].get('source_entity_ids', []),
                    'constructor': self.rows[k].get('constructor'),
                    'chain': [[str(x), str(y)] for x, y in routes[k]]}
                   for k in sorted(routes)]
        self.receipt = {'schema': SCHEMA, 'precision_mm': self.precision,
                        'context_sha256': digest(context), 'input_sha256': digest(rows),
                        'source_to_chain': mapping,
                        'cell_count': len(self.cells), 'edge_count': len(self.edges),
                        'grid_origin_world_mm':[str(x)for x in self.origin],
                        'producer_finite_source_edge_support':support_audit,
                        'noding_iterations': iteration+1}
        self.receipt['arrangement_sha256'] = digest(self.receipt)

    def line(self, label):
        return LineString([(float(x), float(y)) for x, y in self.routes[label]])

    def region(self, label, original):
        """Produce a region from its labelled rings in the common graph."""
        rings = []
        for ring_no, ring in enumerate([original.exterior, *original.interiors]):
            labels = [f'{label}:ring:{ring_no}:edge:{i}' for i in range(len(ring.coords)-1)]
            faces = list(polygonize(unary_union([lattice_shape(self.line(k),self.precision,self.origin) for k in labels])))
            if len(faces) != 1 or faces[0].interiors:
                raise ValueError('Common arrangement lost or split an original region ring')
            rings.append(faces[0])
        result = rings[0].difference(unary_union(rings[1:]))
        if result.geom_type != 'Polygon' or not result.is_valid or len(result.interiors) != len(original.interiors):
            raise ValueError('Common arrangement changed source region parts or holes')
        # A native void that vanishes into its boundary is a feature loss even
        # when its area is smaller than a nominal precision-area threshold.
        if any(not rings[0].contains(h.representative_point()) for h in rings[1:]):
            raise ValueError('Native void has no preserved interior in common arrangement')
        return lattice_shape(result,self.precision,self.origin,to_world=True)

    def cell_ids(self, region):
        region=lattice_shape(region,self.precision,self.origin)
        ids=[i for i, cell in enumerate(self.grid_cells) if region.covers(cell.representative_point())]
        if not unary_union([self.grid_cells[i]for i in ids]).equals(region):
            raise ValueError('Region is not a complete union of current arrangement cells')
        return ids


def region_rows(label, polygon, *, role, source_ids, constructor):
    return [{'id': f'{label}:ring:{j}:edge:{i}', 'role': role,
             'coordinates': [list(a), list(b)], 'source_entity_ids': sorted(source_ids),
             'constructor': constructor}
            for j, ring in enumerate([polygon.exterior, *polygon.interiors])
            for i, (a, b) in enumerate(zip(ring.coords, list(ring.coords)[1:]))]


def native_faces(index, identities, *, constructed_routes=()):
    """Exact noding with source labels, before any precision operation."""
    routes = {f'{k}:{i}': [point(p) for p in line.coords]
              for k in sorted(identities) for i, line in enumerate(index.lines_by_id[k])}
    for row in constructed_routes:
        key=row['id']
        if key in routes:raise ValueError('Constructed proof route collides with a native route')
        routes[key]=[point(p)for p in row['coordinates']]
    routes = _split(routes)
    points = {(float(x), float(y)): (x, y) for route in routes.values() for x, y in route}
    network = unary_union([LineString([(float(x), float(y)) for x, y in route])
                           for route in routes.values()])
    return [(p, [[points[tuple(v)] for v in ring.coords]
                 for ring in [p.exterior, *p.interiors]]) for p in polygonize(network)]


def ring_location(p, ring):
    """-1 outside, 0 boundary, 1 inside, using exact source constructors."""
    inside = False
    for a, b in zip(ring, ring[1:]):
        if on_segment(p, a, b): return 0
        if (a[1] > p[1]) != (b[1] > p[1]):
            x = a[0] + (p[1]-a[1])*(b[0]-a[0])/(b[1]-a[1])
            if x > p[0]: inside = not inside
    return 1 if inside else -1


def finite_boundary_support(rings, a, b):
    """Full interval coverage, not distance to a rounded derived point."""
    intervals = []
    for ring in rings:
        for c, d in zip(ring, ring[1:]):
            if cross(sub(c, a), sub(b, a)) or cross(sub(d, a), sub(b, a)): continue
            lo, hi = sorted((station(c, a, b), station(d, a, b)))
            if hi >= 0 and lo <= 1: intervals.append((max(lo, 0), min(hi, 1)))
    covered = Fraction(0)
    for lo, hi in sorted(intervals):
        if lo > covered: return False
        covered = max(covered, hi)
    return covered == 1


def face_covers_tile(rings, tile):
    def location(p):
        outer = ring_location(p, rings[0])
        return outer >= 0 and not any(ring_location(p, h) == 1 for h in rings[1:])
    probes = [*tile, *[((a[0]+b[0])/2, (a[1]+b[1])/2)
                       for a, b in zip(tile, tile[1:]+tile[:1])],
              (sum(p[0] for p in tile)/len(tile), sum(p[1] for p in tile)/len(tile))]
    if not all(location(p) for p in probes): return False
    closed_tile = tile+[tile[0]]
    if any(ring_location(p, closed_tile) == 1 for h in rings[1:] for p in h[:-1]): return False
    # A proper crossing proves the tile leaves the native material, regardless
    # of how small the excursion is. No physical epsilon waives a native void.
    for a, b in zip(closed_tile, closed_tile[1:]):
        for ring in rings:
            for c, d in zip(ring, ring[1:]):
                try: _, t, s = intersection(a, b, c, d)
                except ValueError: continue
                if 0 < t < 1 and 0 < s < 1: return False
    return True

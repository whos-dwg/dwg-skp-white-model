"""Partition point-touching material without adding/removing any material."""
import copy

from shapely.geometry import LineString, Polygon
from shapely.ops import split, unary_union

from dwg_semantic.core.primitives import encode_polygon as footprint


def ring_contacts(polygon):
    rings=[LineString(polygon.exterior.coords),
           *[LineString(hole.coords)for hole in polygon.interiors]]
    return [first.intersection(second)for no,first in enumerate(rings)
            for second in rings[no+1:]if first.intersects(second)]


def manifold_parts(polygon):
    pending=[polygon];result=[]
    for _ in range(64):
        if not pending:return sorted(result,key=lambda p:p.normalize().wkb_hex)
        current=pending.pop();contacts=ring_contacts(current)
        if not contacts:
            result.append(current);continue
        contact=contacts[0]
        if contact.geom_type!='Point':
            raise ValueError('Only exact point contacts may be partitioned')
        x,y=contact.coords[0];bounds=current.bounds
        span=max(bounds[2]-bounds[0],bounds[3]-bounds[1],1)*4
        options=[]
        for no,(u,v)in enumerate([(1,0),(0,1),(1,1),(1,-1)]):
            line=LineString([(x-u*span,y-v*span),(x+u*span,y+v*span)])
            pieces=list(split(current,line).geoms)
            if len(pieces)<2 or any(p.geom_type!='Polygon'or not p.is_valid for p in pieces):
                continue
            if sum(len(ring_contacts(p))for p in pieces)>=len(contacts):continue
            joined=unary_union(pieces)
            if not joined.equals(current)or abs(sum(p.area for p in pieces)-current.area)>1e-6:
                continue
            options.append((len(pieces),no,pieces))
        if not options:raise ValueError('Cannot partition material point contact exactly')
        pending.extend(min(options,key=lambda row:row[:2])[2])
    raise ValueError('Material point-contact partition limit exceeded')


def prepare_manifold_material(payload):
    groups=[];audit=[]
    for group in payload['groups']:
        if group.get('category')=='slab' or group.get('mode')!='solid_extrusion':
            groups.append(group);continue
        original=Polygon(group['outer'],group.get('holes',[]))
        if not ring_contacts(original):
            groups.append(group);continue
        try:
            pieces=manifold_parts(original)
        except ValueError as error:
            groups.append(group)
            payload['blockers'].append({'code':'material_point_contact_partition_unresolved',
                'component_id':group['id'],'detail':str(error)})
            continue
        ids=[]
        for no,part in enumerate(pieces):
            child=copy.deepcopy(group)
            identity=group['id'] if no==0 else f"{group['id']}/manifold/{no}"
            child.update(footprint(part),id=identity,name=f"{group['name']} part {no+1}",
                         area_mm2=part.area,manifold_partition_parent_id=group['id'],
                         host_lineage_ids=sorted(set(group.get('host_lineage_ids',[]))|{group['id']}))
            groups.append(child);ids.append(identity)
        audit.append({'original_component_id':group['id'],'result_component_ids':ids,
            'source_entity_ids':group['source_entity_ids'],'original_footprint':footprint(original),
            'partition_footprints':[footprint(p)for p in pieces],
            'symmetric_difference_mm2':original.symmetric_difference(unary_union(pieces)).area,
            'summed_part_area_mm2':sum(p.area for p in pieces),'original_area_mm2':original.area,
            'method':'exact_material_partition_at_ring_point_contact_no_material_change'})
    payload['groups']=groups
    payload['material_manifold_partition_audit']=audit

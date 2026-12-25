"""Local straight-source witnesses shared by initial and delta review.

These are auditable proposals, not a license to close arbitrary CAD gaps.
"""

import math
from itertools import combinations

from shapely import set_precision
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import (
    encode_polygon as footprint,
    finite_number,
    polygon_parts as parts,
)
from dwg_semantic.recognition.plan_geometry import shape_of, stable_id


def _number(value):
    if not finite_number(value)or value<=0:
        raise ValueError('positive finite source-bound local extension limit required')
    return value


def local_topology_proposals(index, source_ids, materials, *, maximum_extension_mm, forbidden=()):
    limit=_number(maximum_extension_mm);precision=index.precision;selected=set(source_ids)
    missing=selected-set(index.by_id)
    if missing:raise ValueError('topology source identity missing: '+str(sorted(missing)))
    plane={index.planes[k]['plane_z_mm']for k in selected}
    if not plane or None in plane or max(plane)-min(plane)>precision:
        return {'status':'coplanar_source_evidence_required','candidates':[],'rejected':[],'degenerate_sources':[]}
    segments=[];degenerate=[];unsupported=[]
    for key in sorted(selected):
        entity=index.by_id[key];kind=entity['type']
        curved=any(entity.get('bulges',[]))or any(isinstance(v,dict)and v.get('bulge',0)for v in entity.get('vertices_world',entity.get('vertices',[])))
        if kind not in {'LINE','LWPOLYLINE','POLYLINE'}or curved:unsupported.append(key);continue
        lines=index.lines_by_id[key]
        if not lines:degenerate.append({'source_entity_id':key,'status':'no_planar_segment_requires_source_review','z_range_mm':index.planes[key]['z_range_mm']});continue
        for line in lines:
            if line.length<=precision:continue
            segments.append({'source':key,'line':line})
    material=unary_union([shape_of(r)for r in materials]);reserved=unary_union([shape_of(r)for r in forbidden])
    endpoints=[]
    for n,row in enumerate(segments):
        a,b=map(tuple,row['line'].coords)
        for start,finish in [(a,b),(b,a)]:
            vector=((finish[0]-start[0])/row['line'].length,(finish[1]-start[1])/row['line'].length)
            endpoints.append({'segment':n,'point':Point(start),'vector':vector})
    points=[r['point']for r in endpoints];tree=STRtree(points);corners=[]
    dot=lambda a,b:a[0]*b[0]+a[1]*b[1]
    for i,first in enumerate(endpoints):
        for j in tree.query(first['point'],predicate='dwithin',distance=precision):
            j=int(j)
            if j<=i:continue
            second=endpoints[j]
            if first['segment']==second['segment']or abs(dot(first['vector'],second['vector']))>1e-6:continue
            corners.append({'point':first['point'],'directions':[first['vector'],second['vector']],
                'sources':sorted({segments[first['segment']]['source'],segments[second['segment']]['source']})})
    candidates=[];rejected=[];seen=set()
    segment_tree=STRtree([r['line']for r in segments])
    def emit(kind,raw,sources,measurements):
        q=set_precision(raw,precision)
        if q.is_empty or not q.is_valid:return
        # Compare the same source precision graph, preserving raw displacement.
        addition=q.difference(set_precision(material,precision));polys=parts(addition)
        if len(polys)!=1 or addition.area<=precision**2:return
        identity=stable_id('LOCAL-TOPOLOGY',sources,addition)
        if identity in seen:return
        seen.add(identity)
        row={'id':identity,'category':'architectural_wall','kind':kind,'footprint':footprint(addition),
            'source_entity_ids':sorted(sources),'source_layers':sorted({index.layers[k]for k in sources}),
            'source_plane_z_mm':min(plane),'maximum_extension_mm':limit,'precision_mm':precision,
            'added_area_mm2':addition.area,'maximum_grid_displacement_mm':raw.hausdorff_distance(q),
            'existing_material_footprints':[footprint(p)for p in parts(material.intersection(q))],
            'context_material_footprints':[footprint(p)for p in parts(material.intersection(q.buffer(limit)))],
            'measurements':measurements,'requires_review':True,'status':'source_supported_candidate_requires_semantic_review'}
        if reserved.intersection(addition).area>precision**2:
            row['status']='rejected_opening_or_void_conflict';rejected.append(row);return
        # Two distinct contacting material faces are necessary for continuity.
        if material.buffer(precision*2).intersection(addition.boundary).length<measurements['minimum_contact_mm']-precision*8:
            row['status']='rejected_insufficient_material_contact';rejected.append(row);return
        candidates.append(row)
    if corners:
        corner_tree=STRtree([c['point']for c in corners])
        for i,outer in enumerate(corners):
            origin=outer['point'];u,v=outer['directions']
            for j in corner_tree.query(origin,predicate='dwithin',distance=limit):
                if int(j)==i:continue
                inner=corners[int(j)]
                if len(set(outer['sources']+inner['sources']))<4:continue
                if not all(any(dot(d,e)>1-1e-6 for e in inner['directions'])for d in [u,v]):continue
                delta=(inner['point'].x-origin.x,inner['point'].y-origin.y);a,b=dot(delta,u),dot(delta,v)
                if min(a,b)<=precision or max(a,b)>limit:continue
                p=(origin.x,origin.y);pu=(p[0]+u[0]*a,p[1]+u[1]*a);pv=(p[0]+v[0]*b,p[1]+v[1]*b)
                emit('L_material_continuation',Polygon([p,pu,inner['point'].coords[0],pv]),set(outer['sources']+inner['sources']),
                    {'source_widths_mm':[a,b],'minimum_contact_mm':a+b,'outer_corner_mm':list(p),'inner_corner_mm':list(inner['point'].coords[0])})
    # A T witness needs an inner-face gap, a continuous parallel outer face,
    # and both original branch faces. It cannot be inferred from a gap alone.
    for i,first in enumerate(endpoints):
        p=first['point'];u=first['vector']
        for j in tree.query(p,predicate='dwithin',distance=limit):
            j=int(j)
            if j<=i:continue
            second=endpoints[j];q=second['point'];v=second['vector']
            if first['segment']==second['segment']or dot(u,v)>-1+1e-6:continue
            d=(q.x-p.x,q.y-p.y);length=math.hypot(*d)
            if length<=precision or abs(d[0]*u[1]-d[1]*u[0])>precision or dot(d,u)>=0:continue
            gap=LineString([p,q]);g=(d[0]/length,d[1]/length)
            branch=[endpoints[int(k)]for k in tree.query(gap,predicate='dwithin',distance=precision)
                    if abs(dot(endpoints[int(k)]['vector'],g))<1e-6]
            for a,b in combinations(branch,2):
                if a['segment']==b['segment']or dot(a['vector'],b['vector'])<1-1e-6:continue
                if a['point'].distance(b['point'])<=precision:continue
                for outer_id in segment_tree.query(gap,predicate='dwithin',distance=limit):
                    outer=segments[int(outer_id)]
                    line=outer['line'];start,end=map(tuple,line.coords);direction=((end[0]-start[0])/line.length,(end[1]-start[1])/line.length)
                    if abs(dot(direction,g))<1-1e-6:continue
                    pa=line.interpolate(line.project(p));pb=line.interpolate(line.project(q));width=pa.distance(p)
                    if not precision<width<=limit or abs(pb.distance(q)-width)>precision:continue
                    if abs(pa.distance(pb)-length)>precision:continue
                    away=(pa.x-p.x,pa.y-p.y)
                    if dot(away,a['vector'])>=-precision:continue
                    sources={segments[first['segment']]['source'],segments[second['segment']]['source'],outer['source'],
                             segments[a['segment']]['source'],segments[b['segment']]['source']}
                    if len(sources)<5:continue
                    emit('T_material_continuation',Polygon([p.coords[0],q.coords[0],pb.coords[0],pa.coords[0]]),sources,
                        {'source_widths_mm':[width,length],'minimum_contact_mm':width*2,'inner_gap_mm':[list(p.coords[0]),list(q.coords[0])]})
    candidates.sort(key=lambda r:(r['maximum_grid_displacement_mm'],r['added_area_mm2'],r['id']))
    return {'status':'proposals_only','candidates':candidates,'rejected':rejected,'degenerate_sources':degenerate,
            'unsupported_curve_sources':unsupported,'source_coordinates_modified':False}


def verify_local_topology_witness(index, candidate, materials, *, forbidden=()):
    """Recompute adopted evidence; source changes cannot silently replay a patch."""
    result=local_topology_proposals(index,candidate['source_entity_ids'],materials,
        maximum_extension_mm=candidate['maximum_extension_mm'],forbidden=forbidden)
    matches=[r for r in result['candidates']if r['kind']==candidate['kind']and
             shape_of(r).symmetric_difference(shape_of(candidate)).area<=index.precision**2]
    if len(matches)!=1:raise ValueError('local topology evidence is missing, changed, ambiguous or conflicts with an opening')
    return matches[0]


def topology_forbidden(automatic):
    result=[{'footprint':r['clearance_footprint']}for r in automatic.get('door_assemblies',[])if r.get('clearance_footprint')]
    for name in ['canonical_symbol_cut_regions','elevator_shafts','staircase_openings']:
        result.extend(r for r in automatic.get('slab_openings',{}).get(name,[])if r.get('footprint'))
    return result


def endpoint_adoption_proposals(index, source_ids, materials, *, maximum_extension_mm, forbidden=()):
    """Measure an original closing line beyond a rectangular wall's short end."""
    from dwg_semantic.core.primitives import json_sha256 as digest
    limit=_number(maximum_extension_mm);p=index.precision;ids=set(source_ids)
    if not ids<=index.by_id.keys():raise ValueError('endpoint evidence source missing')
    planes={index.planes[k]['plane_z_mm']for k in ids}
    if not planes or None in planes or max(planes)-min(planes)>p:
        return {'status':'coplanar_source_evidence_required','candidates':[],'rejected':[]}
    reserved=unary_union([shape_of(r)for r in forbidden]);out=[];rejected=[];seen=set()
    for material in materials:
        shape=shape_of(material)
        if shape.interiors or len(shape.exterior.coords)!=5:continue
        if shape.symmetric_difference(shape.minimum_rotated_rectangle).area>p*p:continue
        coords=list(shape.exterior.coords);edges=[LineString([a,b])for a,b in zip(coords,coords[1:])];width=min(e.length for e in edges)
        for edge in edges:
            if edge.length>width+p:continue
            a,b=map(tuple,edge.coords);u=((b[0]-a[0])/edge.length,(b[1]-a[1])/edge.length)
            for key in sorted(ids):
                if index.by_id[key]['type']!='LINE':continue
                for cap in index.lines_by_id[key]:
                    if abs(cap.length-edge.length)>p*4:continue
                    c,d=map(tuple,cap.coords);v=((d[0]-c[0])/cap.length,(d[1]-c[1])/cap.length)
                    if abs(u[0]*v[0]+u[1]*v[1])<1-1e-6:continue
                    delta=(cap.centroid.x-edge.centroid.x,cap.centroid.y-edge.centroid.y)
                    distance=math.hypot(*delta)
                    if not p<distance<=limit or abs(delta[0]*u[0]+delta[1]*u[1])>p:continue
                    if shape.covers(cap.centroid):continue
                    if math.dist(a,c)+math.dist(b,d)>math.dist(a,d)+math.dist(b,c):c,d=d,c
                    q=set_precision(Polygon([a,b,d,c]),p);before=set_precision(shape,p);addition=q.difference(before)
                    if addition.is_empty or not addition.is_valid or len(parts(addition))!=1:continue
                    refs=sorted({key,*material.get('source_entity_ids',[])}&ids)
                    if len(refs)<2:continue
                    identity=stable_id('SOURCE-ENDCAP',refs,addition)
                    if identity in seen:continue
                    seen.add(identity);replacement=before.union(addition)
                    if replacement.geom_type!='Polygon':continue
                    row={'id':identity,'kind':'native_endcap_adoption','target_id':material['id'],'source_entity_ids':refs,
                        'cap_source_id':key,'source_plane_z_mm':min(planes),'original_footprint':footprint(shape),
                        'footprint':footprint(addition),'replacement_footprint':footprint(replacement),'maximum_extension_mm':limit,
                        'maximum_displacement_mm':shape.hausdorff_distance(replacement),'added_area_mm2':addition.area,
                        'precision_mm':p,'maximum_grid_displacement_mm':Polygon([a,b,d,c]).hausdorff_distance(q),
                        'source_signatures':{ref:digest(index.by_id[ref])for ref in refs},'requires_review':True,'status':'source_supported_candidate_requires_semantic_review'}
                    if reserved.intersection(addition).area>p*p:row['status']='rejected_opening_or_void_conflict';rejected.append(row)
                    else:out.append(row)
    return {'status':'proposals_only','candidates':out,'rejected':rejected,'source_coordinates_modified':False}


def verify_endpoint_adoption(index, evidence, candidate=None, *, forbidden=()):
    from dwg_semantic.core.primitives import json_sha256 as digest
    ids=evidence['source_entity_ids']
    if any(key not in index.by_id or digest(index.by_id[key])!=evidence['source_signatures'].get(key)for key in ids):
        raise ValueError('native endpoint source changed; local confirmation required')
    original={'id':evidence['target_id'],'source_entity_ids':ids,'footprint':evidence['original_footprint']}
    if candidate is not None:
        if candidate['id']!=original['id']or shape_of(candidate).symmetric_difference(shape_of(original)).area>index.precision**2:
            raise ValueError('endpoint wall material changed')
    result=endpoint_adoption_proposals(index,ids,[original],maximum_extension_mm=evidence['maximum_extension_mm'],forbidden=forbidden)
    matches=[r for r in result['candidates']if r['cap_source_id']==evidence['cap_source_id']and
             shape_of(r['replacement_footprint']).symmetric_difference(shape_of(evidence['replacement_footprint'])).area<=index.precision**2]
    if len(matches)!=1:raise ValueError('endpoint adoption cannot be uniquely reproduced')
    return matches[0]

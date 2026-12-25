"""Measured sill/lintel material spanning existing 2D plan gaps."""
import copy
import math

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from dwg_semantic.core.primitives import polygon_parts as parts
from dwg_semantic.recognition.opening_recognition import _local


def inherited_reference_sources(parents):
    """A source is reference-only only if no participating parent uses it as material."""
    references=set();material=set()
    for parent in parents:
        sources=set(parent.get('source_entity_ids',[]))
        local=sources&set(parent.get('reference_source_entity_ids',[]))
        references.update(local);material.update(sources-local)
    return sorted(references-material)


def _opening_material_prisms(slices):
    """Keep exact per-level occupancy; merge only identical adjacent profiles."""
    result=[]
    for lo,hi,shape in slices:
        for part in parts(shape):
            previous=next((i for i,(a,b,p)in enumerate(result)if b==lo and p.equals(part)),None)
            if previous is None:result.append((lo,hi,part))
            else:
                a,_,p=result[previous];result[previous]=(a,hi,p)
    return result


def _partition_derived_neck(polygon):
    """Partition a derived neck exactly before the unchanged native lattice.

    A Boolean air cut can leave two positive bodies joined by a sub-grid neck.
    Split at an actual result vertex, retaining the complete original union;
    each child still has to pass the existing material topology check.
    """
    from shapely import set_precision
    from shapely.ops import split
    from dwg_semantic.geometry.native_lattice import GRID_MM, material_lattice_polygon
    if set_precision(polygon,GRID_MM).geom_type!='MultiPolygon':return [polygon]
    left,bottom,right,top=polygon.bounds;span=max(right-left,top-bottom,1)*2
    for x,y in polygon.exterior.coords:
        for a,b in (((left-span,y),(right+span,y)),((x,bottom-span),(x,top+span))):
            children=parts(split(polygon,LineString([a,b])))
            if len(children)<2 or not unary_union(children).equals(polygon):continue
            try:
                for child in children:material_lattice_polygon(child)
            except ValueError:continue
            return sorted(children,key=lambda p:p.normalize().wkb_hex)
    return [polygon]


def reconcile_derived_opening_material(groups,openings):
    """Respect every accepted air volume; union compatible duplicated lintels.

    Only derived opening pieces participate. Different materials/Tags/assembly
    intent and real source solids retain the existing overlap/clearance guards.
    """
    from dwg_semantic.core.primitives import json_sha256 as digest
    from dwg_semantic.geometry.geometry_support import area_tolerance
    from dwg_semantic.core.primitives import encode_polygon as footprint
    result=[];audit=[]
    def polygon(g):return Polygon(g['outer'],g.get('holes',[]))
    def derived(g):return g.get('mode')=='solid_extrusion'and g.get('opening_part_role')in ('sill','lintel')and bool(g.get('opening_ids'))
    def shape_row(template,p,lo,hi,identity):
        row=copy.deepcopy(template);row.update(id=identity,**footprint(p),base_z_mm=lo,height_mm=hi-lo,
            area_mm2=p.area,volume_mm3=p.area*(hi-lo))
        row.pop('footprint',None)
        return row
    for group in groups:
        if not derived(group):result.append(group);continue
        p=polygon(group);lo=group['base_z_mm'];hi=lo+group['height_mm']
        cuts=[o for o in openings if min(hi,o['top_z_mm'])>max(lo,o['base_z_mm'])
              and p.intersection(o['shape']).area>area_tolerance(p,o['shape'])]
        if not cuts:result.append(group);continue
        levels=sorted({lo,hi,*[z for o in cuts for z in (max(lo,o['base_z_mm']),min(hi,o['top_z_mm']))]})
        slices=[]
        for a,b in zip(levels,levels[1:]):
            air=unary_union([o['shape']for o in cuts if o['base_z_mm']<b and o['top_z_mm']>a])
            slices.append((a,b,p.difference(air)))
        children=[]
        for a,b,part in _opening_material_prisms(slices):
            pieces=_partition_derived_neck(part)
            for piece in pieces:
                identity=group['id']+'/air-clip/'+digest([a,b,piece.normalize().wkb_hex])[:16]
                child=shape_row(group,piece,a,b,identity)
                child['opening_ids']=sorted(set(group['opening_ids'])|{o['id']for o in cuts})
                child['opening_air_clip']={'original_component_id':group['id'],'opening_ids':[o['id']for o in cuts],
                    'basis':'existing_accepted_source_opening_air_volumes_not_material_priority'}
                if len(pieces)>1:
                    child['opening_material_exact_partition']={'before_footprint':footprint(part),
                        'part_footprints':[footprint(p)for p in pieces],
                        'symmetric_difference_mm2':unary_union(pieces).symmetric_difference(part).area,
                        'basis':'exact_result_vertex_split_before_unchanged_native_lattice_no_material_discarded'}
                children.append(child)
        result.extend(children)
        audit.append({'operation':'subtract_other_accepted_opening_air','component_id':group['id'],
            'opening_ids':[o['id']for o in cuts],'before_volume_mm3':p.area*(hi-lo),
            'after_volume_mm3':sum(c['volume_mm3']for c in children)})
    def compatible(a,b):
        fields=('category','tag','material','source_id','source_layer','component_assembly','source_material_family_id')
        return (derived(a)and derived(b)and a['opening_part_role']==b['opening_part_role']=='lintel'
                and all(a.get(k)==b.get(k)for k in fields))
    clusters=[]
    for g in result:
        hit=[]
        for i,cluster in enumerate(clusters):
            if any(compatible(g,h)and min(g['base_z_mm']+g['height_mm'],h['base_z_mm']+h['height_mm'])>max(g['base_z_mm'],h['base_z_mm'])
                   and polygon(g).intersection(polygon(h)).area>area_tolerance(polygon(g),polygon(h))for h in cluster):hit.append(i)
        joined=[g]
        for i in reversed(hit):joined+=clusters.pop(i)
        clusters.append(joined)
    output=[]
    for cluster in clusters:
        if len(cluster)==1:output+=cluster;continue
        levels=sorted({z for g in cluster for z in (g['base_z_mm'],g['base_z_mm']+g['height_mm'])})
        slices=[(a,b,unary_union([polygon(g)for g in cluster if g['base_z_mm']<b and g['base_z_mm']+g['height_mm']>a]))
                for a,b in zip(levels,levels[1:])]
        children=[]
        for a,b,part in _opening_material_prisms(slices):
            contributors=[g for g in cluster if min(b,g['base_z_mm']+g['height_mm'])>max(a,g['base_z_mm'])
                and part.intersection(polygon(g)).area>area_tolerance(part,polygon(g))]
            identity='shared-opening-material:'+digest([sorted(g['id']for g in contributors),a,b,part.normalize().wkb_hex])[:24]
            child=shape_row(contributors[0],part,a,b,identity)
            for key in ('source_entity_ids','source_handles','source_layers','opening_ids'):
                child[key]=sorted({v for g in contributors for v in g.get(key,[])})
            child['reference_source_entity_ids']=inherited_reference_sources(contributors)
            traces={p['entity_id']:p for g in contributors for p in g.get('source_provenance',[])}
            if traces:child['source_provenance']=[traces[k]for k in sorted(traces)]
            child['opening_material_union']={'component_ids':sorted(g['id']for g in contributors),
                'basis':'same_material_Tag_category_and_assembly_union_no_priority',
                'source_constructors':[copy.deepcopy(g[k])for g in contributors for k in ('source_construction','source_face_construction')if k in g]}
            children.append(child)
        output+=children
        audit.append({'operation':'union_compatible_derived_lintels','component_ids':sorted(g['id']for g in cluster),
            'before_volume_mm3':sum(polygon(g).area*g['height_mm']for g in cluster),
            'after_volume_mm3':sum(g['volume_mm3']for g in children)})
    return output,audit


def verified_bearing(opening, record, possible, tolerance):
    measured=copy.deepcopy(record.get('opening_assembly_audit',{}).get('host_audit')or{})
    native=record.get('opening_assembly_audit',{}).get('native_endcap_throat_evidence')
    if native is not None:
        from dwg_semantic.core.primitives import json_sha256 as digest
        from dwg_semantic.recognition.canonical_arrangement import lattice_shape
        from dwg_semantic.core.primitives import encode_polygon as footprint
        geometry=native.get('canonical_footprint_geometry_sha256')
        same=(geometry==digest(footprint(opening.normalize()))if geometry is not None else
              native.get('canonical_footprint_sha256')==digest(footprint(opening)))
        if (native.get('schema')!='dwg-native-opening-construction-v2'
            or not same
            or len(native.get('canonical_cap_chains',[]))!=2):return {}
        try:
            precision=native['precision_mm'];origin=native['grid_origin_world_mm']
            material=unary_union([lattice_shape(shape,precision,origin)for _,shape in possible])
            caps=[lattice_shape(LineString(coords),precision,origin)for coords in native['canonical_cap_chains']]
            air=lattice_shape(opening,precision,origin)
        except (KeyError,TypeError,ValueError):return {}
        # Compare actual prepared model material with the common cap chains.
        # No local ownership tolerance is repurposed as missing support.
        if any(not material.boundary.covers(cap)for cap in caps):return {}
        if material.intersection(air).area>0:return {}
        measured.update(footprint=footprint(opening),status='opposite_jamb_faces_resolved',
            native_common_arrangement_evidence=copy.deepcopy(native),
            actual_model_jamb_bearing_lengths_mm=[cap.length*precision for cap in caps],
            actual_model_bearing_tolerance_mm=0)
        return measured
    local=measured.get('source_bound_local_alignment_decision')
    if local is not None:
        if (not isinstance(local,dict) or measured.get('alignment_candidate_id')!=record.get('id')
            or not isinstance(local.get('reason'),str) or not local['reason'].strip()
            or isinstance(local.get('tolerance_mm'),bool) or not isinstance(local.get('tolerance_mm'),(int,float))
            or not math.isfinite(local['tolerance_mm']) or local['tolerance_mm']<=0):
            return {}
        tolerance=local['tolerance_mm']
    if measured.get('status')!='opposite_jamb_faces_resolved' or not measured.get('footprint'):
        return {}
    target=Polygon(measured['footprint']['outer'],measured['footprint'].get('holes',[]))
    if target.hausdorff_distance(opening)>tolerance:
        return {}
    axis=record['opening_assembly_audit']['axis_world_mm']
    p=_local(target,axis);lo,low,hi,high=p.bounds
    material=unary_union([_local(shape,axis)for _,shape in possible])
    caps=[LineString([(x,low),(x,high)])for x in(lo,hi)]
    support=[line.intersection(material.buffer(tolerance)).length for line in caps]
    if any(value<line.length*.98 for value,line in zip(support,caps)):
        return {}
    measured['actual_model_jamb_bearing_lengths_mm']=support
    measured['actual_model_bearing_tolerance_mm']=tolerance
    return measured


def complete_gap(record, possible, measured):
    primary=record['config'].get('lintel_primary_source_layer')
    if primary is None and len({g['source_layer'] for g,_ in possible})==1:
        primary=possible[0][0]['source_layer']
    eligible=[group for group,_ in possible if group['source_layer']==primary]
    if not eligible:
        return [],{'code':'opening_primary_host_layer_unresolved','entity_id':record['id']}
    bases={g['base_z_mm']for g in eligible};tops={g['base_z_mm']+g['height_mm']for g in eligible}
    if len(tops)!=1 or any(g['base_z_mm']!=min(bases)and not(g.get('opening_ids')and g.get('opening_part_role')in('side','lintel','sill'))for g in eligible):
        return [],{'code':'opening_host_vertical_extent_conflict','entity_id':record['id']}
    host=min(eligible,key=lambda g:g['base_z_mm']);base=min(bases);top=next(iter(tops))
    bottom=record['base_z_mm'];head=bottom+record['height_mm']
    if bottom<base-.001 or head>top+.001:
        return [],{'code':'opening_outside_host_height','entity_id':record['id']}
    target=Polygon(measured['footprint']['outer'],measured['footprint'].get('holes',[]))
    missing=target.difference(unary_union([shape for _,shape in possible]))
    out=[]
    for role,z,height in [('sill',base,bottom-base),('lintel',head,top-head)]:
        if height<=.001:continue
        for no,p in enumerate(parts(missing)):
            if p.area<=.1:continue
            child=copy.deepcopy(host)
            child.update(id=f"{role}:{record['id']}:{no}",name=f"{record['name']} {role} {no+1}",
                base_z_mm=z,height_mm=height,opening_ids=[record['id']],opening_part_role=role,
                source_entity_ids=sorted({key for g,_ in possible for key in g['source_entity_ids']}),
                source_handles=sorted({key for g,_ in possible for key in g['source_handles']}),
                source_layers=sorted({key for g,_ in possible for key in g['source_layers']}),
                lintel_primary_source_layer_decision=primary,lintel_host_face_audit=copy.deepcopy(measured),
                geometry_basis='measured_source_host_material_over_existing_plan_gap')
            child['source_host_vertical_extent_mm']=[base,top]
            references=inherited_reference_sources(g for g,_ in possible)
            if references or 'reference_source_entity_ids'in child:
                child['reference_source_entity_ids']=references
            if role=='lintel':child['semantic_role']='door_lintel'
            child.pop('automatic_recognition_id',None)
            provenance={row['entity_id']:row for g,_ in possible for row in g.get('source_provenance',[])}
            if provenance:child['source_provenance']=[provenance[k]for k in sorted(provenance)]
            out.append((p,child))
    return out,None

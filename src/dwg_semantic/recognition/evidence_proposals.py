"""Measured proposals, not automatic geometry repairs or architectural approval."""
import math

from shapely.geometry import LineString
from shapely.ops import polygonize, unary_union

from dwg_semantic.core.primitives import encode_polygon as footprint, polygon_parts as parts
from dwg_semantic.recognition.plan_geometry import collinear_gap_repairs, shape_of, stable_id


def junction_proposals(index, cfg, walls, *, maximum_extension_mm):
    if isinstance(maximum_extension_mm,bool) or not math.isfinite(maximum_extension_mm) or maximum_extension_mm <= 0:
        raise ValueError('A positive job-specific maximum source extension is required')
    ids={k for k in index.by_id if index.layers[k] in cfg['wall_layers']}
    planes={index.planes[k]['plane_z_mm'] for k in ids}
    if None in planes or not planes or max(planes)-min(planes)>index.precision:
        return {'candidates':[],'status':'coplanar_source_evidence_required'}
    lines=[l for k in sorted(ids) for l in index.lines_by_id[k]]
    repairs=collinear_gap_repairs(lines,maximum_extension_mm,index.precision,
        minimum_source_length=cfg.get('minimum_repair_source_length_mm',0))
    material=unary_union([shape_of(r) for r in walls]); candidates=[]
    for face in polygonize(unary_union([*lines,*repairs])):
        supporting=[l for l in repairs if face.boundary.intersection(l).length>index.precision]
        if not supporting: continue
        if 2*face.area/face.length > cfg['maximum_material_hydraulic_width_mm'] or not face.buffer(-cfg['maximum_material_inradius_mm']).is_empty: continue
        for addition in parts(face.difference(material)):
            if addition.area <= index.precision**2: continue
            refs=index.refs(face.boundary,ids)
            if len(refs)<2: continue
            candidates.append({'id':stable_id('JUNCTION-PROPOSAL',refs,addition), 'category':'architectural_wall',
                'source_entity_ids':refs,'source_layers':sorted({index.layers[k] for k in refs}),
                'footprint':footprint(addition),'original_material_footprint':[footprint(p) for p in parts(material.intersection(face))],
                'added_area_mm2':addition.area,'source_plane_z_mm':min(planes),
                'source_extensions':[{'segment_mm':list(l.coords),'length_mm':l.length} for l in supporting],
                'maximum_extension_mm':maximum_extension_mm,
                'status':'source_supported_material_proposal_requires_semantic_review',
                'geometry_origin':'local_collinear_source_continuations_only_no_slab_edits'})
    return {'candidates':candidates,'status':'proposals_only','source_coordinates_modified':False}


def host_alignment_proposal(axis, hosts, *, maximum_deviation_mm, search_mm, recess_mm, current_tolerance_mm):
    from dwg_semantic.recognition.opening_recognition import _local, host_footprint
    if (isinstance(maximum_deviation_mm,bool) or not math.isfinite(maximum_deviation_mm)
        or maximum_deviation_mm <= current_tolerance_mm):
        raise ValueError('Maximum measured deviation must be a finite explicit job limit above current tolerance')
    axis_length=math.dist(*axis); measurements=[]
    for host in hosts:
        local=_local(shape_of(host),axis)
        if local.distance(LineString([(0,0),(axis_length,0)]))>search_mm: continue
        for ring in [local.exterior,*local.interiors]:
            for a,b in zip(ring.coords,list(ring.coords)[1:]):
                drift=abs(a[0]-b[0]); depth=abs(a[1]-b[1]); station=(a[0]+b[0])/2
                if (depth>drift and current_tolerance_mm < drift <= maximum_deviation_mm
                    and min(abs(station),abs(station-axis_length))<=recess_mm):
                    measurements.append({'host_id':host['id'],'station_mm':station,
                        'endcap_station_drift_mm':drift,'endcap_normal_span_mm':depth})
    if not measurements: return {'status':'no_supported_micro_skew_proposal','measurements':[]}
    limit=math.nextafter(max(r['endcap_station_drift_mm'] for r in measurements),math.inf)
    result=host_footprint(axis,hosts,search=search_mm,recess=recess_mm,tolerance=limit,allow_frame_bearing=True)
    return {'status':'measured_local_host_proposal_requires_review' if result.get('footprint') else 'host_remains_unresolved',
        'measurements':measurements,'proposed_alignment_tolerance_mm':limit,
        'maximum_deviation_mm':maximum_deviation_mm,'host_audit':result,
        'scope':'this_opening_only','source_coordinates_modified':False}


def equivalent_candidate_mapping(previous, current):
    """Exact source-set AND geometric equality; never authorize changed objects."""
    mapping=[]
    for old in previous:
        matches=[new for new in current if set(new['source_entity_ids'])==set(old['source_entity_ids'])
                 and new.get('source_plane_z_mm')==old.get('source_plane_z_mm')
                 and shape_of(new).equals(shape_of(old))]
        if len(matches)==1 and matches[0]['id'] != old['id']:
            mapping.append({'previous_id':old['id'],'current_id':matches[0]['id'],
                'source_entity_ids':old['source_entity_ids'],'symmetric_difference_area_mm2':0,
                'basis':'exact_source_set_same_plane_topologically_equal_geometry',
                'approval_transferred':False})
    return mapping


def propose_job(job, *, maximum_junction_extension_mm=None, maximum_host_deviation_mm=None):
    from dwg_semantic.recognition.job_context import load_job_context
    from dwg_semantic.recognition.plan_geometry import SourceIndex
    context=load_job_context(job,require_decisions=True,include_classification=True)
    automatic=context['classification'].get('automatic_plan',{})
    walls=automatic.get('wall_materials',[]); hosts=walls+automatic.get('columns',[])
    cfg=automatic.get('source_network_config'); result={
        'schema':'dwg-job-evidence-proposals-v1','source_sha256':context['document']['intake']['source_sha256'],
        'input_file_hashes':context['view']['file_hashes'],'approval_granted':False,
        'job_modified':False,'junctions':None,'opening_hosts':[],
        'source_coverage_remainders':[],'primary_layer_proposals':[]}
    if context['decisions'].get('opening_annotation_bindings')is not None:
        from dwg_semantic.recognition.annotation_bindings import propose_opening_height_bindings
        result['opening_height_proposals']=propose_opening_height_bindings(context['document'],automatic.get('door_assemblies',[]),
            context['decisions']['opening_annotation_bindings'])
    if maximum_junction_extension_mm is not None:
        if not cfg: raise ValueError('Junction proposals require confirmed source-network roles')
        result['junctions']=junction_proposals(SourceIndex(context['document']),cfg,walls,
            maximum_extension_mm=maximum_junction_extension_mm)
        from dwg_semantic.recognition.local_topology import local_topology_proposals, topology_forbidden
        index=SourceIndex(context['document'])
        result['local_topology']=local_topology_proposals(index,[k for k in index.by_id if index.layers[k]in cfg['wall_layers']],
            walls,maximum_extension_mm=maximum_junction_extension_mm,forbidden=topology_forbidden(automatic))
        from dwg_semantic.recognition.local_topology import endpoint_adoption_proposals
        result['endpoint_adoptions']=endpoint_adoption_proposals(index,[k for k in index.by_id if index.layers[k]in cfg['wall_layers']],
            walls,maximum_extension_mm=maximum_junction_extension_mm,forbidden=topology_forbidden(automatic))
    if maximum_host_deviation_mm is not None:
        if not cfg: raise ValueError('Host proposals require confirmed source-network settings')
        for row in automatic.get('door_assemblies',[]):
            if row.get('axis_world_mm'):
                proposal=host_alignment_proposal(row['axis_world_mm'],hosts,maximum_deviation_mm=maximum_host_deviation_mm,
                    search_mm=cfg['host_search_mm'],recess_mm=cfg['frame_recess_mm'],current_tolerance_mm=cfg['host_face_alignment_tolerance_mm'])
                if proposal.get('measurements'):result['opening_hosts'].append({'candidate_id':row['id'],**proposal})
    for row in walls+automatic.get('columns',[]):
        if len(row.get('source_layers',[]))>1:
            index=SourceIndex(context['document']) if 'index' not in locals() else index
            p=shape_of(row)
            scores={layer:sum(l.intersection(p.boundary.buffer(index.precision)).length
                for k in row['source_entity_ids'] if index.layers[k]==layer for l in index.lines_by_id[k]) for layer in row['source_layers']}
            values=sorted(scores,key=lambda k:(-scores[k],k))
            result['primary_layer_proposals'].append({'candidate_id':row['id'],'boundary_support_lengths_mm':scores,
                'proposed_primary_source_layer':values[0] if len(values)<2 or scores[values[0]]>scores[values[1]]+index.precision else None,
                'requires_review':True})
    from pathlib import Path
    from dwg_semantic.core.workflow_io import _read
    plan=Path(job)/'model.plan.json'
    if plan.is_file():
        for row in _read(plan).get('final_source_accounting',{}).get('records',[]):
            validation=row.get('geometry_validation') or {}
            if validation.get('uncovered_length_mm',0)>0:
                result['source_coverage_remainders'].append({'source_entity_id':row['source_entity_id'],
                    'source_layer':row['source_layer'],'status':row['status'],'geometry_validation':validation})
    return result

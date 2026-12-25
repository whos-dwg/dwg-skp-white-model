"""Typed relations copied from existing source-bound recipes and audits."""
import json
from collections import Counter, defaultdict
from copy import deepcopy

from dwg_semantic.core.primitives import finite_number
from dwg_semantic.geometry.source_queries import decision_view, instance_ref, location


def height_view(row):
    base, height, top = row.get('base_z_mm'), row.get('height_mm'), row.get('top_z_mm')
    result = {'base_z_mm': base if finite_number(base) else None,
              'height_mm': height if finite_number(height) else None,
              'top_z_mm': top if finite_number(top) else None,
              'kind': 'envelope' if row.get('mode') == 'boundary_mesh' else 'extrusion'}
    if result['top_z_mm'] is None and finite_number(base) and finite_number(height):
        result.update(top_z_mm=base + height, top_basis='base_plus_height')
    result['state'] = 'available' if all(result[k] is not None for k in ('base_z_mm', 'height_mm', 'top_z_mm')) else 'unresolved'
    return result


def relation_view(context, index, scope, payloads, *, classification_artifact='classification'):
    """Follow explicit outgoing dependencies; never expand via a shared source."""
    def token(ref):
        if ref.get('kind') == 'source':
            return ('source', ref.get('source_entity_id'))
        return json.dumps(ref, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    nodes, edges, roots = {}, [], set()
    seen_edges = set()
    def node(ref, *, evidence=None, **data):
        key = token(ref)
        entry = nodes.get(key)
        if entry is None:
            entry = nodes[key] = {'ref': deepcopy(ref), 'resolution': 'unresolved', 'evidence': []}
        entry.update(deepcopy(data))
        if evidence and evidence not in entry['evidence']:
            entry['evidence'].append(evidence)
        return key
    def edge(kind, first, second, evidence, validity):
        a, b = node(first), node(second)
        key = (kind, a, b, token(evidence), validity)
        if key not in seen_edges:
            seen_edges.add(key)
            edges.append((a, b, {'type': kind, 'from': deepcopy(first), 'to': deepcopy(second),
                                 'evidence': evidence, 'validity': validity}))
    def source_ref(key):
        return {'kind': 'source', 'source_entity_id': key}
    def component_ref(key):
        return {'kind': 'component', 'component_id': key}
    def depends(ref, row, evidence, validity):
        for field, kind in [('source_entity_ids', 'depends_on_source'), ('annotation_source_ids', 'depends_on_annotation')]:
            for identity in row.get(field, []):
                if isinstance(identity, str):
                    edge(kind, ref, source_ref(identity), {**evidence, 'field': field}, validity)
    direct_sources = set(scope['direct_source_ids'])
    for key, row in index.by_id.items():
        ref = source_ref(key)
        key_token = token(ref)
        nodes[key_token] = {'ref': ref, 'resolution': 'available', 'evidence': [], 'source_layer': index.layers[key],
                            'instance_ref': instance_ref(row, context['document'])}
        if key in direct_sources:
            roots.add(key_token)
    candidate_nodes = defaultdict(list)
    for i, row in enumerate(scope['candidates']):
        ref = {'kind': 'candidate', 'candidate_ref': deepcopy(row.get('candidate_ref'))}
        if ref['candidate_ref'] is None:
            ref['record_location'] = location('candidates', '/candidates/' + str(i))
        ptr = location('candidates', '/candidates/' + str(i))
        roots.add(node(ref, evidence=ptr, resolution='available', candidate_kind=row['kind'],
                       reference_state='selector_available' if row.get('candidate_ref') else 'record_location_only'))
        depends(ref, row, ptr, 'saved_candidate_not_new_geometry_validation')
        if row.get('id'):
            candidate_nodes[row['id']].append(ref)
    boundary_nodes=defaultdict(list)
    for i,system in enumerate(context['classification'].get('automatic_plan',{}).get('facade_systems',[])):
        for j,boundary in enumerate(system.get('bay_air_regions',[])):
            if not isinstance(boundary.get('id'),str):continue
            ref={'kind':'boundary','system_id':system.get('id'),'boundary_id':boundary['id']}
            ptr=location(classification_artifact,f'/automatic_plan/facade_systems/{i}/bay_air_regions/{j}')
            node(ref,evidence=ptr,resolution='available',boundary_role='facade_bay_air_not_material',
                 validity='classification_observation_not_new_geometry_validation')
            depends(ref,boundary,ptr,'classification_observation_not_new_geometry_validation')
            boundary_nodes[boundary['id']].append(ref)
    actual_openings = []
    for payload, basis, artifact in payloads:
        if payload is None:
            continue
        validity = basis['state']
        def component(row, pointer, shell=None):
            identity = row.get('id')
            if not isinstance(identity, str):
                return
            ref = component_ref(identity); ptr = location(artifact, pointer)
            node(ref, evidence=ptr, resolution='available', category=row.get('category'),
                 height=height_view(row), validity=validity)
            depends(ref, row, ptr, validity)
            if direct_sources & set(row.get('source_entity_ids', [])) or row.get('automatic_recognition_id') in candidate_nodes:
                roots.add(token(ref))
            for candidate in candidate_nodes.get(row.get('automatic_recognition_id'), []):
                edge('derived_from_candidate', ref, candidate, {**ptr, 'field': 'automatic_recognition_id'}, validity)
            if row.get('category') == 'slab' or shell is not None:
                system = row.get('slab_system_id') or (shell or {}).get('system_id')
                sysref = {'kind': 'system', 'system_id': system}
                node(sysref, resolution='available', validity=validity)
                kind = 'shell' if row.get('mode') == 'boundary_mesh' else 'region'
                slabref = {'kind': kind, 'system_id': system, 'component_id': identity}
                node(slabref, evidence=ptr, resolution='available', height=height_view(row), validity=validity,
                     region_basis='construction_cell_or_prism' if kind == 'region' else 'boundary_mesh_not_XY_projection')
                edge('has_slab_' + kind, ref, slabref, ptr, validity)
                edge('member_of_system', slabref, sysref, ptr, validity)
                if shell:
                    edge('construction_region_of_shell', slabref, shell, ptr, validity)
                if kind == 'shell':
                    for i, cell in enumerate(row.get('construction_cells', [])):
                        component(cell, pointer + '/construction_cells/' + str(i), slabref)
            trace = row.get('geometry_modifier_provenance') or {}
            for roof in trace.get('roof_component_ids', []):
                edge('height_constrained_by_roof', ref, component_ref(roof), {**ptr, 'field': 'geometry_modifier_provenance.roof_component_ids'}, validity)
            for field, kind in [('height_projection_region_ids', 'height_projection_region'), ('cap_region_ids', 'height_cap_region')]:
                for identity in trace.get(field, []):
                    target = {'kind': kind, 'region_id': identity}
                    node(target, evidence=ptr, resolution='declared_reference_only', validity=validity)
                    edge('height_depends_on_' + kind, ref, target, {**ptr, 'field': 'geometry_modifier_provenance.' + field}, validity)
        for i, group in enumerate(payload.get('groups', [])):
            component(group, '/groups/' + str(i))
        refs = {r.get('id'): (i,r) for i,r in enumerate(payload.get('references', []))}
        for collection in ('opening_audit', 'selection_opening_audit'):
            for i, opening in enumerate(payload.get(collection, [])):
                ref = {'kind': 'opening', 'domain': 'building', 'opening_id': opening.get('id')}
                ptr = location(artifact, '/' + collection + '/' + str(i))
                node(ref, evidence=ptr, resolution='available', height=height_view(opening), validity=validity)
                record,source_ptr=opening,ptr
                if not opening.get('source_entity_ids'):
                    original=refs.get(opening.get('id'))
                    record=original[1]if original else{}
                    source_ptr=location(artifact,'/references/'+str(original[0]))if original else ptr
                depends(ref, record, source_ptr, validity)
                if direct_sources & set(record.get('source_entity_ids', [])):
                    roots.add(token(ref))
                for host in opening.get('host_ids', []):
                    edge('opening_host', ref, component_ref(host), {**ptr, 'field': 'host_ids'}, validity)
                for host in opening.get('cut_host_ids', []):
                    edge('opening_cuts_host', ref, component_ref(host), {**ptr, 'field': 'cut_host_ids'}, validity)
                for result in opening.get('result_component_ids', []):
                    edge('opening_result_component', ref, component_ref(result), {**ptr, 'field': 'result_component_ids'}, validity)
                actual_openings.append((ref, opening.get('host_ids'), ptr))
        for i, opening in enumerate(payload.get('slab_audit', {}).get('openings', [])):
            ref = {'kind': 'opening', 'domain': 'slab', 'opening_id': opening.get('id'), 'owner_system_id': opening.get('owner_system_id')}
            ptr = location(artifact, '/slab_audit/openings/' + str(i))
            node(ref, evidence=ptr, resolution='available', validity=validity)
            depends(ref, opening, ptr, validity)
            if direct_sources & set(opening.get('source_entity_ids', [])):
                roots.add(token(ref))
            target = opening.get('applies_to_system_id')
            if isinstance(target, str):
                edge('opening_applies_to_system', ref, {'kind': 'system', 'system_id': target}, ptr, validity)
        for i,account in enumerate(payload.get('final_source_accounting',{}).get('records',[])):
            identity=account.get('source_entity_id');ptr=location(artifact,'/final_source_accounting/records/'+str(i))
            for target in account.get('component_or_boundary_ids',[]):
                ref=component_ref(target)
                component_exists=token(ref)in nodes and nodes[token(ref)]['resolution']=='available'
                boundaries=boundary_nodes.get(target,[])
                if not component_exists and len(boundaries)==1:
                    ref=boundaries[0]
                elif(not component_exists and not boundaries)or boundaries:
                    ref={'kind':'accounting_target','record_id':target}
                edge('accounts_for_source_material_or_boundary',ref,source_ref(identity),ptr,validity)
                if identity in direct_sources:roots.add(token(ref))
    config = (context['decisions'] or {}).get('slabs') or {}
    systems=config.get('systems',[])if isinstance(config,dict)else[]
    for i, system in enumerate(systems if isinstance(systems,list)else[]):
        if not isinstance(system,dict):continue
        ref = {'kind': 'system', 'system_id': system.get('id')}; ptr = location('decisions', '/slabs/systems/' + str(i))
        node(ref, evidence=ptr, resolution='available', role=system.get('role'), decision_state=context['view']['decision_state'])
        depends(ref, system, ptr, 'declared_decision')
        if direct_sources & set(system.get('source_entity_ids', [])):
            roots.add(token(ref))
    # Host queries expose openings that explicitly name the direct host; a
    # dependency host does not pull its unrelated openings or neighbours in.
    for a, b, relation in edges:
        if relation['type'] in {'opening_host', 'opening_cuts_host'} and b in roots:
            roots.add(a)
    if not scope['filtered']:
        roots = set(nodes)
        keep = roots
    else:
        outgoing = defaultdict(list)
        for a, b, _ in edges:
            outgoing[a].append(b)
        keep, todo = set(roots), list(roots)
        while todo:
            for target in outgoing[todo.pop()]:
                if target not in keep:
                    keep.add(target)
                    todo.append(target)

    selected_edges = []
    node_relations = defaultdict(list)
    for a, b, relation in edges:
        if a not in keep or b not in keep:
            continue
        selected_edges.append(relation)
        kind, evidence, validity = relation['type'], relation['evidence'], relation['validity']
        node_relations[a].append({'direction': 'outgoing', 'type': kind, 'target_ref': relation['to'],
                                  'evidence': evidence, 'validity': validity})
        if a != b:
            node_relations[b].append({'direction': 'incoming', 'type': kind, 'target_ref': relation['from'],
                                      'evidence': evidence, 'validity': validity})
    selected_nodes = [{**row, 'selection': 'direct' if key in roots else 'dependency',
                       'relations': node_relations.get(key, [])}
                      for key, row in nodes.items() if key in keep]
    unresolved = [{'ref': n['ref'], 'field': 'reference_target', 'reason': 'no_matching_record'}
                  for n in selected_nodes if n['resolution'] == 'unresolved']
    unresolved.extend({'ref':n['ref'],'field':'height_bounds','reason':'height_evidence_unavailable'}
        for n in selected_nodes if isinstance(n.get('height'),dict)and n['height']['state']=='unresolved')
    unresolved.extend({'ref':n['ref'],'field':'region_record','reason':'declared_projection_reference_only'}
        for n in selected_nodes if n['resolution']=='declared_reference_only')
    for ref, hosts, ptr in actual_openings:
        if token(ref) in keep and not hosts:
            unresolved.append({'ref': ref, 'field': 'host_ids', 'reason': 'host_relation_unavailable', 'evidence': ptr})
    if not payloads or all(p is None for p, _, _ in payloads):
        unresolved.append({'field': 'model.plan.json', 'reason': 'actual_component_and_host_relations_unavailable'})
    handles=Counter(str(e.get('source_handle')or e.get('handle')or'')for e in index.by_id.values())
    opening_sources={r['to'].get('source_entity_id')for r in selected_edges
        if r['from']['kind']=='opening'and r['to']['kind']=='source'}
    for key in direct_sources:
        if decision_view(key,index.by_id[key],context['decisions']or{},handles)['category']=='opening'and key not in opening_sources:
            unresolved.append({'ref':source_ref(key),'field':'opening_host_relation','reason':'opening_audit_missing'})
    dependencies = [n['ref']['source_entity_id'] for n in selected_nodes if n['ref']['kind'] == 'source'
                    and n['ref']['source_entity_id'] not in direct_sources]
    return {'schema': 'dwg-source-relations-v1', 'nodes': selected_nodes, 'edges': selected_edges,
            'unresolved': unresolved, 'dependency_source_ids': dependencies,
            'scope_rule': 'direct_targets_then_explicit_outgoing_dependencies_no_reverse_source_expansion',
            'geometry_recomputed': False}

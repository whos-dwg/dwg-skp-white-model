"""Bound, planar underside/boundary diagnostics; never a material/QA receipt."""

from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.workflow_io import _read
from dwg_semantic.core.workflow_observation import measured
from dwg_semantic.geometry.remainder_contract import material_sources


SAVED_GAP_CODES = {'wall_under_roof_projected_coverage_incomplete', 'fixed_standard_underside_coverage_required'}


def candidate_materials(document, classification, decisions):
    """Current declared footprints, without recognition, assembly or native work.

    These are evidence, not final conditioned/partitioned building geometry.
    The prepare-base gate checks the actual assembled base again.
    """
    from dwg_semantic.recognition.candidate_contract import candidate_records, PHYSICAL
    from dwg_semantic.recognition.candidate_config import candidate_config
    from dwg_semantic.recognition.candidate_contract import MATERIAL_KINDS
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    from dwg_semantic.recognition.source_footprints import _footprint
    from dwg_semantic.recognition.plan_geometry import shape_of
    sources = {entity_key(e): e for e in model_entities(document)}
    groups = []
    represented = set()
    for row in candidate_records(classification):
        if row.get('kind') not in MATERIAL_KINDS or not row.get('id'):
            continue  # Hatch-loop evidence uses a typed ref, not a material ID.
        config = candidate_config(row, sources, decisions)[0]
        if config.get('category') not in PHYSICAL - {'slab', 'opening'} or not row.get('footprint'):
            continue
        # An unresolved semantic form is not a second physical material recipe.
        if row.get('kind') == 'facade_unresolved_faces':
            continue
        shape = shape_of(config.get('footprint') or row['footprint'])
        groups.append({'id': row['id'], 'category': config['category'], 'shape': shape,
                       'source_entity_ids': row.get('source_entity_ids', [])})
        represented.update(row.get('source_entity_ids', []))
    for key, entity in sources.items():
        if key in represented:
            continue
        config = {**decisions.get('layer_mapping', {}).get(_raw_layer(entity, decisions.get('source_tag_policy', 'effective')), {}),
                  **decisions.get('object_overrides', {}).get(key, {})}
        if config.get('category') not in PHYSICAL - {'slab', 'opening'}:
            continue
        shape, _ = _footprint(entity, config)
        if shape is not None and shape.is_valid and not shape.is_empty:
            groups.append({'id': key, 'category': config['category'], 'shape': shape, 'source_entity_ids': [key]})
    return groups


def spatial_diagnostics(document, classification, decisions, slab_packet, *, base=None):
    from shapely.ops import unary_union
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    from dwg_semantic.geometry.slabs.wall_under_roof import _encoded, _projection_shape
    from dwg_semantic.recognition.plan_geometry import SourceIndex, shape_of
    from dwg_semantic.geometry.fixed_rules import active
    from dwg_semantic.geometry.modeling_standard import filter_fixed_fire_groups
    from dwg_semantic.recognition.candidate_contract import slab_references
    slabs = slab_packet['payload']
    cells = expand_groups(slabs.get('groups', []))
    catalog = slab_references(decisions.get('slabs'), slabs)
    roofs = [g for g in cells if g.get('slab_role') == 'overhead_slab' or g.get('host_slab_role') == 'overhead_slab']
    regions = [{'ref': next(r for r in catalog if r['kind'] == 'region' and r['component_id'] == g['id']),
                'role': g.get('slab_role'), 'bottom_z_mm': g.get('base_z_mm'),
                'footprint': {'outer': g['outer'], 'holes': g.get('holes', [])},
                'source_entity_ids': g.get('source_entity_ids', [])}
               for g in cells if g.get('slab_role') == 'overhead_slab']
    roof_shape = unary_union([shape_of(g) for g in roofs])
    policy = decisions.get('wall_under_roof', {})
    projections = policy.get('height_projection_regions', []) if policy.get('uncovered_policy') == 'height_projection_regions' else []
    projected = unary_union([_projection_shape(r['footprint']) for r in projections])
    if base is None:
        materials = candidate_materials(document, classification, decisions)
        basis = 'current_declared_candidate_contours_not_final_material'
    else:
        groups = base.get('groups', [])
        if active(decisions):
            from dwg_semantic.geometry.vertical_extent import fixed_vertical_scope
            groups = filter_fixed_fire_groups(document, groups, decisions)
            groups, _, extent_issues = fixed_vertical_scope(groups, [*base.get('opening_audit', []), *base.get('selection_opening_audit', [])])
            if extent_issues:
                raise WorkflowError('板底診斷的垂直範圍未解。', issues=extent_issues)
        materials = [{**g, 'shape': shape_of(g)} for g in groups if g.get('category') != 'slab']
        basis = 'current_assembled_building_base_before_independent_review'
    categories = set(policy.get('target_categories', []))
    targets = policy.get('target_component_ids')
    if not policy.get('enabled'):
        materials = []
    gaps = []
    for group in materials:
        if group['category'] not in categories or targets is not None and group['id'] not in targets:
            continue
        missing = group['shape'].difference(roof_shape).difference(projected)
        if missing.area > .001:
            gaps.append({'component_id': group['id'], 'source_entity_ids': group.get('source_entity_ids', []),
                         'area_mm2': missing.area, 'category': group['category'],
                         'effective_layer': group.get('source_layer'), 'footprint': _encoded(missing)})
    index = SourceIndex(document)
    building = material_sources(document, classification, decisions)
    supports = []
    issues = []
    # The source-accounting contract uses .01mm for source-line coverage.
    # This observation never changes boundaries or material tolerances.
    for offset, system in enumerate(decisions.get('slabs', {}).get('systems', [])):
        if not system.get('extent'):
            continue
        band = shape_of(system['extent']).boundary.buffer(.01)
        for key in system.get('source_entity_ids', []):
            lines = unary_union(index.lines_by_id.get(key, []))
            total, supported = lines.length, lines.intersection(band).length
            partial = total > 0 and supported < total - max(.1, total * 1e-6)
            row = {'owner_ref': {'kind': 'system', 'system_id': system['id']}, 'system_index': offset,
                   'source_entity_id': key, 'source_length_mm': total, 'boundary_support_length_mm': supported,
                   'supported_geometry_wkt': lines.intersection(band).wkt,
                   'remainder_geometry_wkt': lines.difference(band).wkt,
                   'partial_boundary_support': partial, 'building_material_adopted': key in building,
                   'material_coverage_proven': False}
            supports.append(row)
            if total <= 0:
                issues.append({'code':'slab_boundary_source_geometry_unavailable','state':'pending','blocks':'model',
                    'field':f'decisions.slabs.systems[{offset}].source_entity_ids','source_entity_ids':[key],
                    'owner_ref':row['owner_ref'],'next_step':'Inspect exact source geometry; unavailable linework is not full boundary coverage'})
            if partial and key not in building:
                issues.append({'code': 'slab_partial_boundary_source_role_required', 'state': 'pending', 'blocks': 'model',
                    'field': f'decisions.slabs.systems[{offset}].source_entity_ids', 'source_entity_ids': [key],
                    'owner_ref': row['owner_ref'],
                    'next_step': 'Review partial source role; select exact boundary entry in underside-draft.json, retain support evidence, then edit-decisions or revise --draft-only'})
    if gaps:
        issues.append({'code': 'underside_projection_evidence_required', 'state': 'pending', 'blocks': 'model',
            'field': 'decisions.wall_under_roof.height_projection_regions', 'affected_component_count': len(gaps),
            'next_step': 'Use underside-draft.json exact footprint/parts; choose actual region refs, bottom, source IDs and reason; no RC boundary changes'})
    return {'schema': 'dwg-underside-diagnostics-v1', 'basis': basis, 'spatial_check': 'performed_2d_only',
            'roof_regions': regions, 'uncovered_regions': gaps, 'boundary_supports': supports, 'issues': issues,
            'approval_granted': False, 'trusted_base_written': False, 'native_validation_performed': False}


def saved_review_diagnostics(review, payload):
    """Read exact gap polygons and roof cells from an already bound review."""
    from shapely.ops import unary_union
    from dwg_semantic.geometry.slabs.wall_under_roof import _encoded, _projection_shape
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    from dwg_semantic.recognition.candidate_contract import slab_references

    from collections import defaultdict

    issues = [row for row in review.get('blockers', [])
              if isinstance(row, dict) and row.get('code') in SAVED_GAP_CODES]
    if not issues:
        return None
    audit = payload.get('wall_under_roof_audit') or {}
    originals = {row['id']: row for row in audit.get('original_groups', [])}
    originals.update({row['id']: row for row in payload.get('groups', []) if row['id'] not in originals})
    shapes = {}
    for row in audit.get('changes', []):
        shapes[row['original_component_id']] = [region['footprint'] for region in row.get('cap_regions', [])
                                                if region.get('coverage') == 'uncovered']
    exact = defaultdict(list)
    for row in issues:
        if row.get('footprint'):
            exact[row['component_id']].append(row['footprint'])
    gaps = []
    for key in sorted({row['component_id'] for row in issues}):
        original = originals.get(key)
        parts = exact[key] or shapes.get(key)
        if original is None or not parts:
            raise WorkflowError('組裝後阻擋缺實際構件或板底缺口範圍：' + key)
        gap = unary_union([_projection_shape(value) for value in parts])
        gaps.append({'component_id': key, 'category': original['category'], 'area_mm2': gap.area,
                     'source_entity_ids': original.get('source_entity_ids', []),
                     'effective_layer': original.get('source_layer'), 'footprint': _encoded(gap)})
    catalog = {row['component_id']: row for row in slab_references(payload=payload) if row['kind'] == 'region'}
    roofs = [{'ref': catalog[row['id']], 'role': row['slab_role'], 'bottom_z_mm': row['base_z_mm'],
              'footprint': {'outer': row['outer'], 'holes': row.get('holes', [])},
              'source_entity_ids': row.get('source_entity_ids', [])}
             for row in expand_groups(payload.get('groups', []))
             if row.get('slab_role') == 'overhead_slab' and row['id'] in catalog]
    return {'schema': 'dwg-underside-diagnostics-v1', 'basis': 'current_blocked_review_exact_gap_polygons',
            'spatial_check': 'performed_2d_only', 'roof_regions': roofs, 'uncovered_regions': gaps,
            'boundary_supports': [], 'issues': issues, 'approval_granted': False,
            'trusted_base_written': False, 'native_validation_performed': False}


def report_diagnostics(context, classification, decisions, *, base=None, packet=None):
    """Independent slab diagnostics remain visible alongside semantic pending."""
    from dwg_semantic.geometry.slabs.roof_inputs import check_roof_inputs
    from dwg_semantic.geometry.data_contract import check_inputs
    basic = check_inputs(context['document'], decisions, classification)
    relevant = [i for i in basic['issues'] if i['state'] == 'error' and
                (i['field'].startswith('decisions.wall_under_roof') or i['field'].startswith('decisions.slabs') or
                 i['field'].startswith('document.'))]
    if relevant or not decisions.get('slabs', {}).get('enabled'):
        return {'schema': 'dwg-underside-diagnostics-v1', 'spatial_check': 'not_executed',
                'reason': 'invalid_slab_or_projection_metadata' if relevant else 'slabs_not_enabled',
                'issues': relevant, 'roof_regions': [], 'uncovered_regions': [], 'boundary_supports': []}
    if packet is None:
        checked, packet = check_roof_inputs(context['document'], classification, decisions, required=True)
        slab_issues = [i for i in (checked or {}).get('issues', []) if
                       i.get('field', '').startswith(('decisions.wall_under_roof', 'decisions.slabs'))]
        if slab_issues:
            return {'schema': 'dwg-underside-diagnostics-v1', 'spatial_check': 'not_executed',
                    'reason': 'actual_slab_region_inputs_blocked', 'issues': slab_issues,
                    'roof_regions': [], 'uncovered_regions': [], 'boundary_supports': []}
    return measured('underside_boundary_2d_diagnostic', spatial_diagnostics, context['document'], classification, decisions, packet, base=base)


def decision_draft(context, diagnostics, report_directory):
    from dwg_semantic.core.runtime_hashes import _runtime_digest
    from dwg_semantic.geometry.slabs.wall_under_roof import _encoded, _projection_shape
    from shapely.ops import unary_union
    entries = []
    gaps = diagnostics['uncovered_regions']
    if gaps:
        entries.append({'id': 'uncovered-height-scope', 'kind': 'projection', 'selected': False,
                        'footprint': _encoded(unary_union([_projection_shape(g['footprint']) for g in gaps])),
                        'decision': {'roof_component_ids': [], 'cap_z_mm': None, 'source_entity_ids': [], 'reason': None}})
    partial = sorted({r['source_entity_id'] for r in diagnostics['boundary_supports']
                      if r['partial_boundary_support'] and not r['building_material_adopted']})
    entries.extend({'id': key, 'kind': 'partial_boundary_source', 'selected': False,
                    'decision': {'status': None, 'reason': None}} for key in partial)
    return {'schema': 'dwg-underside-decision-draft-v1', 'report_directory': str(report_directory),
            'source_version_sha256': context['view']['source_version_sha256'], 'runtime_sha256': _runtime_digest(),
            'expected_input_file_hashes': deepcopy(context['view']['file_hashes']), 'reason': None, 'entries': entries}


def draft_patch(context, draft):
    from dwg_semantic.geometry.source_report_reuse import read_report
    from dwg_semantic.core.runtime_hashes import _runtime_digest
    directory=Path(draft.get('report_directory', ''))
    binding=draft.get('binding_kind')
    if binding not in (None,'blocked_prepare_base'):raise WorkflowError('未知板底草案binding；請重新prepare-base。')
    report = read_report(context, directory/'underside-result.json' if binding else directory, _underside_only=bool(binding))
    if (draft.get('expected_input_file_hashes') != context['view']['file_hashes'] or
            draft.get('runtime_sha256') != _runtime_digest() or
            draft.get('source_version_sha256') != context['view']['source_version_sha256']):
        raise WorkflowError('板底草案的來源／版本已漂移；'+('請重新prepare-base取得精確草案。' if binding else '請重建 source-report --underside。'))
    original = _read(Path(draft['report_directory']) / 'underside-draft.json')
    diagnostics = _read(Path(draft['report_directory']) / 'underside-diagnostics.json')
    expected = {r['id']: r for r in original['entries']}
    edits, seen, chosen_sources = [], set(), set()
    from dwg_semantic.core.primitives import finite_number
    from dwg_semantic.recognition.candidate_contract import resolve_slab_ref
    regions = diagnostics['roof_regions']
    if not isinstance(draft.get('entries'), list):raise WorkflowError('板底草案需entries清單。')
    for entry in draft['entries']:
        if not isinstance(entry, dict) or not isinstance(entry.get('selected'), bool):
            raise WorkflowError('板底草案需明確 selected。')
        if not entry['selected']:
            continue
        key = entry.get('id'); row = expected.get(key)
        if row is None or key in seen or {k:v for k,v in entry.items() if k not in ('selected','decision')} != {k:v for k,v in row.items() if k not in ('selected','decision')}:
            raise WorkflowError('板底草案來源或局部輪廓已改變。')
        seen.add(key); choice = entry.get('decision', {})
        if not isinstance(choice, dict) or not isinstance(choice.get('reason'), str) or not choice['reason'].strip():
            raise WorkflowError('已選板底／來源角色需明確依據。')
        if row['kind'] == 'partial_boundary_source':
            if set(choice) != {'status', 'reason'} or choice.get('status') != 'reference':
                raise WorkflowError('部分板界來源只能明確保留reference證據；未知用途不可自動排除。')
            chosen_sources.add(key)
            edits.append({'op': 'set', 'path': ['source_dispositions', key], 'value': {'status': 'reference', 'reason': choice['reason']}})
        else:
            if set(choice) != {'roof_component_ids', 'cap_z_mm', 'source_entity_ids', 'reason'}:
                raise WorkflowError('投影草案只接受實際region、板底、來源及理由；不可改寫輪廓。')
            refs = choice.get('roof_component_ids'); cap = choice.get('cap_z_mm'); sources = choice.get('source_entity_ids')
            if not isinstance(refs, list) or not refs or not finite_number(cap) or not isinstance(sources, list) or not sources:
                raise WorkflowError('投影需實際region、板底與來源ID。')
            for ref in refs:
                typed = resolve_slab_ref(ref, 'region', [r['ref'] for r in regions])
                region = next(r for r in regions if r['ref'] == typed)
                if region['bottom_z_mm'] != cap or not set(sources).intersection(region['source_entity_ids']):
                    raise WorkflowError('投影板底／來源與當版region不符。')
            if not set(sources) <= {s for r in regions if r['ref'] in refs for s in r['source_entity_ids']}:
                raise WorkflowError('投影來源未綁選定region。')
            values = deepcopy(context['decisions'].get('wall_under_roof', {}).get('height_projection_regions', []))
            values.append({'id': 'projection-' + key, 'footprint': row['footprint'], **choice})
            edits.extend([{'op': 'set', 'path': ['wall_under_roof', 'uncovered_policy'], 'value': 'height_projection_regions'},
                          {'op': 'set', 'path': ['wall_under_roof', 'require_projected_coverage'], 'value': True},
                          {'op': 'set', 'path': ['wall_under_roof', 'height_projection_regions'], 'value': values}])
    edits = refine_partial_boundaries(context['decisions'], diagnostics, chosen_sources, edits, draft.get('reason'))
    return {'schema': 'dwg-job-decision-patch-v1', 'source_sha256': context['document']['intake']['source_sha256'],
            'expected_decisions_file_sha256': context['view']['file_hashes']['decisions.json'],
            'reason': draft.get('reason'), 'edits': edits}


def refine_partial_boundaries(decisions, diagnostics, chosen_sources, edits, reason):
    """Retain perimeter evidence and refine source provenance without changing XY."""
    for i, system in enumerate(decisions.get('slabs', {}).get('systems', [])):
        removed = chosen_sources.intersection(system.get('source_entity_ids', []))
        if not removed:
            continue
        evidence = deepcopy(system.get('evidence', []))
        if not isinstance(evidence, list):evidence = [evidence]
        evidence.append({'method': 'reviewed_partial_boundary_source_support',
                         'source_entity_ids': deepcopy(system['source_entity_ids']),
                         'supports': [r for r in diagnostics['boundary_supports'] if r['owner_ref']['system_id'] == system['id']],
                         'reason': reason})
        edits.extend([{'op': 'set', 'path': ['slabs', 'systems', i, 'source_entity_ids'],
                       'value': [k for k in system['source_entity_ids'] if k not in removed]},
                      {'op': 'set', 'path': ['slabs', 'systems', i, 'evidence'], 'value': evidence}])
    # Existing projections must follow the reviewed provenance refinement.
    projections = next((e['value'] for e in edits if e['path'] == ['wall_under_roof','height_projection_regions']),
                       deepcopy(decisions.get('wall_under_roof', {}).get('height_projection_regions', [])))
    if chosen_sources and projections:
        for projection in projections:
            projection['source_entity_ids'] = [k for k in projection.get('source_entity_ids', []) if k not in chosen_sources]
            if not projection['source_entity_ids']:raise WorkflowError('來源角色修正後投影缺有效來源；請補齊region來源。')
        edits = [e for e in edits if e['path'] != ['wall_under_roof','height_projection_regions']]
        edits.append({'op':'set','path':['wall_under_roof','height_projection_regions'],'value':projections})
    return edits


def publish_blocked_draft(context, diagnostic):
    """Persist this exact observation, without any assembly or spatial work."""
    from uuid import uuid4
    from dwg_semantic.core.workflow_io import _write, _source_freshness
    from dwg_semantic.geometry.source_report_reuse import bind_report
    from dwg_semantic.recognition.job_context import verify_report_inputs
    job=Path(context['job'])
    def guard():
        if (job/'approval.json').exists() or _source_freshness(context['document']):
            raise WorkflowError('來源／核定狀態已變更；請重新讀取。')
        verify_report_inputs(context)
    guard()
    output=job/'performance'/('underside-blocked-'+uuid4().hex)
    output.mkdir(parents=True,exist_ok=False)
    draft=decision_draft(context,diagnostic,output)
    draft['binding_kind']='blocked_prepare_base'
    _write(output/'underside-diagnostics.json',diagnostic)
    _write(output/'underside-draft.json',draft)
    result={'schema':'dwg-underside-blocked-result-v1','selection':{'filtered':False},
            'approval_granted':False,'trusted_base_written':False}
    bind_report(result,context,output)
    guard()
    _write(output/'underside-result.json',result)
    return {'underside_draft':str(output/'underside-draft.json'),
            'underside_result':str(output/'underside-result.json'),
            'underside_diagnostics_file':str(output/'underside-diagnostics.json')}

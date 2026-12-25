"""Cheap, read-only contracts at workflow boundaries; no geometry or app calls.

Missing human choices are pending. Invalid supplied values are errors. Neither
state changes an approval or prevents a source-only diagnostic from being read.
"""

import math
from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import finite_number
from dwg_semantic.recognition.candidate_contract import (
    PHYSICAL,
    _text,
    candidate_records,
    resolve_slab_ref,
    slab_references,
)

SCHEMA = 'dwg-workflow-data-contract-v1'
WALLS = {'architectural_wall', 'structural_wall'}
POSITIVE = {'height_mm', 'default_height_mm', 'opening_height_mm', 'thickness_mm',
            'default_thickness_mm', 'width_mm', 'clear_height_mm', 'window_height_mm'}
LEVELS = {'base_z_mm', 'top_z_mm', 'bottom_z_mm', 'default_top_z_mm', 'shift_z_mm',
          'floor_datum_m', 'floor_z_mm', 'sill_z_mm', 'head_z_mm', 'sill_height_mm',
          'window_top_mm'}


def check_inputs(document, decisions=None, classification=None, *, operation='model', payload=None,
                 extra_candidate_ids=(), require_decisions=True, composites=None, _source_inputs=None):
    result = _check_inputs(document, decisions, classification, operation=operation, payload=payload,
        extra_candidate_ids=extra_candidate_ids, require_decisions=require_decisions, composites=composites,
        _source_inputs=_source_inputs)
    intake = document.get('intake', {}) if isinstance(document, dict) else {}
    limitations = []
    if isinstance(intake, dict) and intake.get('input_units') is None:
        limitations.append('original_source_unit_not_declared; normalized_mm_only')
    if isinstance(decisions, dict) and decisions.get('schema') is None:
        limitations.append('legacy_decisions_without_version; no_migration_or_approval')
    projections = (decisions or {}).get('wall_under_roof', {}) if isinstance(decisions, dict) else {}
    result['deferred_checks'] = (['spatial coverage requires original geometry validation; region identity/bottom/source checked only for supplied payload']
        if isinstance(projections, dict) and projections.get('height_projection_regions') else [])
    if isinstance(decisions, dict) and decisions.get('slabs', {}).get('enabled'):
        result['deferred_checks'].append('underside coverage and partial boundary support not executed by metadata check; source-report --underside performs required 2D work independently of semantic pending')
    result['compatibility'] = {'limitations': limitations, 'decision_heights': 'mm_without_source_rescaling',
                               'slab_shell_and_region_evidence': 'only_supplied_payload'}
    return result


def check_source_inputs(document):
    """Validate the placed source once for callers doing both preflight passes."""
    issues = []
    def add(code, field, **scope):
        issues.append({'code': code, 'field': field, 'state': 'error', 'blocks': 'model', **scope})
    if not isinstance(document, dict) or not isinstance(document.get('intake'), dict):
        add('contract_object_required', 'document.intake')
        return None, issues
    intake = document['intake']
    if intake.get('units') != 'mm':
        add('normalized_mm_required', 'document.intake.units')
    from dwg_semantic.intake.intake import UNIT_FACTORS
    unit, scale = intake.get('input_units'), intake.get('scale_to_mm')
    if unit is not None or scale is not None:
        if unit is not None and (not isinstance(unit, str) or unit not in UNIT_FACTORS):
            add('source_unit_invalid', 'document.intake.input_units')
        if not finite_number(scale) or scale <= 0:
            add('source_scale_invalid', 'document.intake.scale_to_mm')
        elif isinstance(unit, str) and unit in UNIT_FACTORS and not math.isclose(scale, UNIT_FACTORS[unit], rel_tol=1e-9):
            add('source_unit_scale_mismatch', 'document.intake.scale_to_mm')
    for collection in ('entities', 'resolved_instances'):
        values = document.get(collection, [])
        if not isinstance(values, list) or any(not isinstance(row, dict) for row in values):
            add('contract_array_of_objects_required', 'document.' + collection)
    if issues:
        return None, issues
    from dwg_semantic.recognition.source_entities import entity_key, model_entities
    entities = model_entities(document)
    sources = {entity_key(row): row for row in entities}
    z_fields = {'z', 'elevation', 'plane_z_mm'}
    point_paths = ('.vertices', '.curve_points', '.start', '.end', '.position', '.center')
    def source_z(node, field, identity):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in z_fields and not isinstance(value, dict) and not finite_number(value):
                    add('source_z_invalid', field + '.' + key, source_entity_ids=[identity])
                elif isinstance(value, (dict, list)):
                    source_z(value, field + '.' + key, identity)
        else:
            if (len(node) >= 3 and not isinstance(node[0], (dict, list)) and not finite_number(node[2])
                    and any(name in field for name in point_paths)):
                add('source_z_invalid', field + '[2]', source_entity_ids=[identity])
            for i, value in enumerate(node):
                if isinstance(value, (dict, list)):
                    source_z(value, field + '[' + str(i) + ']', identity)
    for identity, entity in sources.items():
        explicit = entity.get('entity_id', entity.get('id'))
        if explicit is not None and not _text(explicit):
            add('source_identity_invalid', 'document.sources[' + identity + '].entity_id')
        source_z(entity, 'document.sources[' + identity + ']', identity)
    return sources, issues


def require_source_inputs(document):
    inputs = check_source_inputs(document)
    if inputs[1]:
        require_ready(_result(inputs[1], 'source'))
    return inputs


def _check_inputs(document, decisions=None, classification=None, *, operation='model', payload=None,
                  extra_candidate_ids=(), require_decisions=True, composites=None, _source_inputs=None):
    """Validate supplied evidence without deriving geometry, roles or dimensions."""
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    sources, source_issues = check_source_inputs(document) if _source_inputs is None else _source_inputs
    issues = list(source_issues)
    if sources is None or operation == 'source':
        return _result(issues, operation)
    intake = document['intake']

    def add(code, field, *, pending=False, **scope):
        issues.append({'code': code, 'field': field, 'state': 'pending' if pending else 'error',
                       'blocks': 'model', **scope})

    if decisions is None:
        if require_decisions:
            add('decisions_required', 'decisions', pending=True)
        return _result(issues, operation)
    if not isinstance(decisions, dict):
        add('contract_object_required', 'decisions')
        return _result(issues, operation)
    if decisions.get('schema') not in (None, 'dwg-skp-decisions-v2'):
        add('decision_schema_unsupported', 'decisions.schema')
    if not _text(intake.get('source_sha256')):
        add('source_identity_required', 'document.intake.source_sha256')
    if decisions.get('source_sha256') != intake.get('source_sha256'):
        add('decision_source_mismatch', 'decisions.source_sha256')
    for name in ('layer_mapping', 'object_overrides'):
        values = decisions.get(name, {})
        if not isinstance(values, dict) or any(not isinstance(v, dict) for v in values.values()):
            add('contract_mapping_of_objects_required', 'decisions.' + name)
    if decisions.get('source_tag_policy', 'effective') not in ('original', 'effective'):
        add('source_tag_policy_invalid', 'decisions.source_tag_policy')
    if classification is not None and not isinstance(classification, dict):
        add('contract_object_required', 'classification')
    elif isinstance(classification, dict) and classification.get('automatic_plan') is not None:
        automatic = classification['automatic_plan']
        if not isinstance(automatic, dict):
            add('contract_object_required', 'classification.automatic_plan')
        else:
            for name in ('wall_materials', 'columns', 'wall_voids', 'door_assemblies', 'curtain_accessories', 'facade_systems', 'source_composite_materials'):
                rows = automatic.get(name, [])
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    add('contract_array_of_objects_required', 'classification.automatic_plan.' + name)
    for name in ('opening_patches', 'opening_selection_reviews'):
        if name in decisions and not isinstance(decisions[name], list):
            add('contract_array_of_objects_required', 'decisions.' + name)
    if issues:
        return _result(issues, operation)
    candidates = candidate_records(classification, copy_rows=False)
    known_candidates = {row['id'] for row in candidates if _text(row.get('id'))} | set(extra_candidate_ids)
    if isinstance(composites, dict) and isinstance(composites.get('components'), list):
        known_candidates.update(row['id'] for row in composites['components'] if isinstance(row, dict) and _text(row.get('id')))
    known = set(sources) | known_candidates
    handles = {}
    for identity, source in sources.items():
        handle = source.get('handle') or source.get('source_handle')
        if _text(handle):
            handles.setdefault(handle, []).append(identity)
    for key in decisions.get('object_overrides', {}):
        if key not in known and len(handles.get(key, [])) != 1:
            add('decision_target_unknown_or_ambiguous', 'decisions.object_overrides[' + str(key) + ']')

    def walk(node, field):
        if isinstance(node, dict):
            for key, value in node.items():
                path = field + '.' + str(key)
                if key in POSITIVE | LEVELS and value is not None:
                    if not finite_number(value) or (key in POSITIVE and value <= 0) or (key == 'sill_height_mm' and value < 0):
                        add('physical_number_invalid', path)
                if key == 'category' and value is not None and (not isinstance(value, str) or value not in PHYSICAL | {'reference', 'exclude'}):
                    add('category_invalid', path)
                if key in {'source_entity_ids', 'annotation_source_ids', 'reference_annotation_source_ids'}:
                    if not isinstance(value, list) or not all(_text(v) for v in value):
                        add('source_id_list_invalid', path)
                    elif set(value) - sources.keys():
                        add('source_id_unknown', path, source_entity_ids=sorted(set(value) - sources.keys()))
                elif key in {'source_entity_id', 'annotation_source_id'} and value is not None:
                    if not _text(value) or value not in sources:
                        add('source_id_unknown', path)
                if isinstance(value, (dict, list)):
                    walk(value, path)
            base, height, top = node.get('base_z_mm'), node.get('height_mm'), node.get('top_z_mm')
            from dwg_semantic.recognition.slab_rules import HEIGHT_TOLERANCE_MM
            tolerance = HEIGHT_TOLERANCE_MM if field.startswith('decisions.slabs') else .001
            if all(finite_number(v) for v in (base, height, top)) and abs(base + height - top) > tolerance:
                add('height_top_mismatch', field + '.top_z_mm')
            sill, clear, head = node.get('sill_height_mm'), node.get('window_height_mm'), node.get('window_top_mm')
            if all(finite_number(v) for v in (sill, clear, head)) and abs(sill + clear - head) > .001:
                add('window_sill_height_head_mismatch', field + '.window_top_mm')
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, field + '[' + str(i) + ']')
    walk(decisions, 'decisions')
    if decisions.get('material_partition') is not None:
        from dwg_semantic.geometry.material_partition import CATEGORIES
        partition = decisions['material_partition']
        if not isinstance(partition, dict) or type(partition.get('enabled')) is not bool:
            add('material_partition_enabled_boolean_required', 'decisions.material_partition')
        elif partition['enabled']:
            order = partition.get('priority_categories')
            if (not isinstance(order, list) or not order or any(
                    not isinstance(value, str) or value not in CATEGORIES for value in order)
                    or len(set(order)) != len(order) or not _text(partition.get('reason'))):
                add('material_partition_explicit_priority_and_reason_required', 'decisions.material_partition')
    mapping, overrides = decisions.get('layer_mapping', {}), decisions.get('object_overrides', {})
    roofs = decisions.get('slabs', {})
    if not isinstance(roofs, dict):
        add('contract_object_required', 'decisions.slabs')
        return _result(issues, operation)
    if 'enabled' in roofs and not isinstance(roofs['enabled'], bool):
        add('slab_enabled_must_be_boolean', 'decisions.slabs.enabled')
    systems = roofs.get('systems', [])
    if not isinstance(systems, list) or any(not isinstance(s, dict) for s in systems):
        add('contract_array_of_objects_required', 'decisions.slabs.systems')
        return _result(issues, operation)
    derived_roof = (isinstance(decisions.get('modeling_standard'), dict) and roofs.get('enabled') is True
                    and any(s.get('role') == 'overhead' for s in systems))
    _composite_checks(document, decisions, classification, composites, add, sources)
    annotation_bound, opening_constituents = _opening_checks(document, decisions, classification, add, sources)
    from dwg_semantic.recognition.source_composites import inherited_leaf_dispositions
    from dwg_semantic.recognition.candidate_contract import _recipe_candidate_view
    inherited = inherited_leaf_dispositions(
        _recipe_candidate_view(document, classification, composites), sources, decisions)
    from dwg_semantic.recognition.mixed_roles import facade_reference_by_source
    facade_references = facade_reference_by_source(classification, decisions)
    for identity, source in sources.items():
        if identity in inherited or identity in facade_references:
            continue
        layer = _raw_layer(source, decisions.get('source_tag_policy', 'effective'))
        local = {**mapping.get(layer, {}), **overrides.get(identity, overrides.get(source.get('handle'), {}))}
        category = local.get('category')
        if category == 'opening' and identity in opening_constituents:
            continue
        if isinstance(category, str) and category in PHYSICAL:
            height = local.get('height_mm')
            if height is None:
                height = local.get('thickness_mm') if category == 'slab' else decisions.get('opening_height_mm' if category == 'opening' else 'default_height_mm')
            if height is None and not (derived_roof and category != 'opening') and not (identity in annotation_bound and category == 'opening'):
                add('height_requires_decision', 'decisions.layer_mapping[' + layer + '].height_mm',
                    pending=True, source_entity_ids=[identity])
    host_categories = {key: {**mapping.get(_raw_layer(row, decisions.get('source_tag_policy', 'effective')), {}),
                             **overrides.get(key, {})}.get('category') for key, row in sources.items()}
    host_categories.update({row['id']: row.get('category') for row in (payload or {}).get('groups', []) if _text(row.get('id'))})
    for i, patch in enumerate(decisions.get('opening_patches', [])):
        if not isinstance(patch, dict):
            add('contract_object_required', f'decisions.opening_patches[{i}]')
            continue
        hosts = patch.get('host_ids')
        field = f'decisions.opening_patches[{i}].host_ids'
        if not isinstance(hosts, list) or not hosts or not all(_text(v) for v in hosts):
            add('opening_host_required', field)
        else:
            for host in hosts:
                if host not in host_categories:
                    add('opening_host_unknown', field, component_id=host)
                elif not isinstance(host_categories[host], str) or host_categories[host] not in WALLS:
                    add('opening_host_category_invalid', field, component_id=host)
    if roofs.get('enabled') is True:
        if roofs.get('confirmed_scope') is not True:
            add('slab_scope_requires_decision', 'decisions.slabs.confirmed_scope', pending=True)
        if roofs.get('floor_datum_m') is None:
            add('slab_value_requires_decision', 'decisions.slabs.floor_datum_m', pending=True)
        systems = roofs.get('systems')
        if not isinstance(systems, list) or not systems or any(not isinstance(s, dict) for s in systems):
            add('slab_systems_required', 'decisions.slabs.systems', pending=True)
        else:
            catalog = slab_references(roofs)
            for i, system in enumerate(systems):
                path = f'decisions.slabs.systems[{i}]'
                if not _text(system.get('id')) or sum(s.get('id') == system.get('id') for s in systems) != 1:
                    add('slab_system_identity_invalid', path + '.id')
                if system.get('role') not in ('floor', 'overhead'):
                    add('slab_role_requires_decision', path + '.role', pending=system.get('role') is None)
                for name in ('extent',):
                    if system.get(name) is None and not roofs.get('annotation_bindings'):
                        add('slab_value_requires_decision', path + '.' + name, pending=True)
                if system.get('default_thickness_mm') is None and system.get('thickness_policy', 'default_200') == 'explicit_required':
                    add('slab_value_requires_decision', path + '.default_thickness_mm', pending=True)
                zones = system.get('zones', [])
                if not isinstance(zones, list) or any(not isinstance(z, dict) for z in zones):
                    add('contract_array_of_objects_required', path + '.zones')
                else:
                    from dwg_semantic.geometry.slabs.slab_modeling import _profile
                    for j, zone in enumerate([{}, *zones]):
                        field = path if j == 0 else path + f'.zones[{j-1}]'
                        try:
                            profile = _profile(system, zone)
                            if profile['missing_parameters'] and not roofs.get('annotation_bindings'):
                                add('slab_value_requires_decision', field + '.top_z_mm', pending=True)
                        except (ValueError, TypeError) as error:
                            add('slab_height_profile_invalid', field, detail=str(error))
                if not isinstance(system.get('openings', []), list):
                    add('contract_array_of_objects_required', path + '.openings')
            def system_targets(node, field):
                if isinstance(node, dict):
                    for key, value in node.items():
                        path = field + '.' + str(key)
                        if key in ('applies_to_system_id', 'applies_to_system_ids'):
                            refs = [value] if key == 'applies_to_system_id' else value
                            if not isinstance(refs, list) or not refs:
                                add('slab_system_reference_invalid', path)
                            else:
                                for ref in refs:
                                    try:
                                        if not _text(ref):
                                            raise WorkflowError('system ID string required')
                                        resolve_slab_ref(ref, 'system', catalog)
                                    except WorkflowError:
                                        add('slab_system_reference_invalid', path)
                        if isinstance(value, (dict, list)):
                            system_targets(value, path)
                elif isinstance(node, list):
                    for i, value in enumerate(node):
                        system_targets(value, field + f'[{i}]')
            system_targets(roofs, 'decisions.slabs')
    from dwg_semantic.recognition.candidate_contract import role_issues
    issues.extend(role_issues(document, classification or {}, decisions, composites, _sources=sources))
    from dwg_semantic.geometry.remainder_contract import remainder_issues
    issues.extend(remainder_issues(document, classification or {}, decisions))
    _roof_checks(decisions, payload, add)
    return _result(issues, operation)


def _composite_checks(document, decisions, classification, recipe, add, sources):
    from dwg_semantic.recognition.candidate_config import candidate_config
    rows = ((classification or {}).get('automatic_plan') or {}).get('source_composite_materials', [])
    if recipe is not None:
        if not isinstance(recipe, dict) or recipe.get('schema') != 'dwg-source-composites-v1' or recipe.get('source_sha256') != document['intake'].get('source_sha256'):
            add('composite_source_binding_invalid', 'source-composites.source_sha256')
            return
        rows = recipe.get('components')
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            add('contract_array_of_objects_required', 'source-composites.components')
            return
    seen = set()
    for i, row in enumerate(rows):
        field = f'source-composites.components[{i}]'
        identity, ids = row.get('id'), row.get('source_entity_ids')
        if not _text(identity) or identity in seen:
            add('composite_identity_invalid', field + '.id')
            continue
        seen.add(identity)
        if not isinstance(ids, list) or not ids or any(not _text(k) or k not in sources for k in ids) or len(set(ids)) != len(ids):
            add('composite_source_binding_invalid', field + '.source_entity_ids', candidate_id=identity)
            continue
        config, primary, _, layers, references, conflicts = candidate_config(row, sources, decisions)
        for issue in conflicts:
            add(issue['code'], 'decisions.object_overrides[' + identity + '].' + issue['field'], candidate_id=identity, source_entity_ids=ids)
        category = config.get('category')
        local = decisions.get('object_overrides', {}).get(identity, {})
        if category in ('reference', 'exclude') and _text(local.get('reason')) and local.get('category') == category:
            continue
        if category != row.get('category') or category not in PHYSICAL or not config.get('footprint_confirmed') or primary not in layers:
            add('composite_role_requires_decision', 'decisions.object_overrides[' + identity + ']', pending=True,
                candidate_id=identity, source_entity_ids=ids, expected_category=row.get('category'), source_role=category,
                next_step='source-report --candidate-id; edit-decisions or revise --decisions-patch; review and current preview approval')
        elif set(ids) <= set(references):
            add('automatic_material_has_only_reference_sources', 'decisions.object_overrides[' + identity + '].category',
                candidate_id=identity, source_entity_ids=ids, source_role='reference', next_step='resolve exact source roles via edit-decisions or revise; review current preview')


def _roof_checks(decisions, payload, add):
    config = decisions.get('wall_under_roof', {})
    if not isinstance(config, dict):
        add('contract_object_required', 'decisions.wall_under_roof')
        return
    rows = config.get('height_projection_regions', [])
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        add('contract_array_of_objects_required', 'decisions.wall_under_roof.height_projection_regions')
        return
    catalog = slab_references(decisions.get('slabs'), payload)
    actual = []
    for g in (payload or {}).get('groups', []):
        if g.get('category') == 'slab':
            actual.extend(g.get('construction_cells', []) if g.get('mode') == 'boundary_mesh' else [g])
    systems = {s.get('id'): s for s in decisions.get('slabs', {}).get('systems', [])}
    for i, row in enumerate(rows):
        field = f'decisions.wall_under_roof.height_projection_regions[{i}]'
        refs = row.get('roof_component_ids')
        def polygon_metadata(value):
            if not isinstance(value, dict):return False
            if 'parts' in value:
                return isinstance(value['parts'], list) and bool(value['parts']) and all(polygon_metadata(p) for p in value['parts'])
            rings = [value.get('outer'), *value.get('holes', [])] if isinstance(value.get('holes', []), list) else [None]
            return all(isinstance(ring, list) and len(ring) >= 3 and all(
                isinstance(point, (list, tuple)) and len(point) == 2 and all(finite_number(v) for v in point) for point in ring) for ring in rings)
        if not polygon_metadata(row.get('footprint')):
            add('roof_projection_footprint_metadata_required', field + '.footprint',
                next_step='source-report --underside supplies footprint.outer/holes or footprint.parts; preserve exact local contours')
        sources = row.get('source_entity_ids')
        if not isinstance(sources, list) or not sources or any(not _text(k) for k in sources):
            add('roof_projection_source_required', field + '.source_entity_ids')
        if not finite_number(row.get('cap_z_mm')):
            add('physical_number_invalid', field + '.cap_z_mm', projection_region_id=row.get('id'))
        detail = {'projection_region_id': row.get('id'), 'expected_kind': 'region', 'expected_role': 'overhead_slab',
                  'next_step': 'source-report slab_references; edit-decisions or revise --decisions-patch with actual region ID and bottom; review'}
        if not isinstance(refs, list) or not refs:
            add('roof_region_reference_required', field + '.roof_component_ids', **detail)
            continue
        for ref in refs:
            if isinstance(ref, dict) and ref.get('kind') != 'region':
                add('roof_region_reference_invalid', field + '.roof_component_ids', reference=ref, **detail)
                continue
            if not actual:
                if (_text(ref) and ref in systems or
                    isinstance(ref, dict) and (ref.get('system_id') not in systems or
                                               systems[ref['system_id']].get('role') != 'overhead') or
                    not (_text(ref) or isinstance(ref, dict) and _text(ref.get('component_id')))):
                    add('roof_region_reference_invalid', field + '.roof_component_ids', reference=ref, **detail)
                continue  # Expanded current slab cells require the narrow slab stage.
            try:
                target = resolve_slab_ref(ref, 'region', catalog)
            except WorkflowError:
                add('roof_region_reference_invalid', field + '.roof_component_ids', reference=ref, **detail)
                continue
            g = next(g for g in actual if g.get('id') == target['component_id'])
            role = g.get('slab_role') or g.get('semantic_role')
            system = systems.get(target['system_id'])
            if role != 'overhead_slab' or system is not None and system.get('role') != 'overhead':
                add('roof_region_role_invalid', field + '.roof_component_ids', component_id=g['id'], source_role=role, **detail)
            cap = row.get('cap_z_mm')
            if not finite_number(cap) or not finite_number(g.get('base_z_mm')) or abs(cap - g['base_z_mm']) > 1e-6:
                add('roof_region_bottom_mismatch', field + '.cap_z_mm', component_id=g['id'], expected_bottom_z_mm=g.get('base_z_mm'), **detail)
            ids = row.get('source_entity_ids', [])
            if not isinstance(ids, list) or not ids or any(not _text(k) for k in ids) or not set(ids).intersection(g.get('source_entity_ids', [])) or not set(ids) <= {k for a in actual if a.get('id') in [r.get('component_id') if isinstance(r, dict) else r for r in refs] for k in a.get('source_entity_ids', [])}:
                add('roof_region_source_mismatch', field + '.source_entity_ids', component_id=g['id'], **detail)


def _opening_checks(document, decisions, classification, add, sources):
    """Use the existing note parser, without candidate footprint preparation."""
    from dwg_semantic.recognition.annotation_bindings import opening_height_targets
    targets = opening_height_targets(document, classification or {}, decisions, metadata_only=True, _sources=sources)
    constituents = {key for row in targets for key in row.get('owned_constituent_ids', [])}
    adopted = {r['id']: r for r in targets if r.get('adoption_status') == 'adopted'}
    for row in targets:
        if row['adoption_status'] == 'role_unresolved':
            opening_type = row.get('opening_type')
            graphic = row.get('graphic_evidence', {})
            proposed = opening_type and opening_type != 'door_or_window' and (
                graphic.get('type_basis') or graphic.get('explicit_tags') or graphic.get('matched_tagged_template'))
            add('opening_source_role_unresolved', 'decisions.object_overrides[' + row['id'] + ']', pending=True,
                candidate_id=row['id'], source_entity_ids=row.get('source_entity_ids', []), source_roles=row.get('source_roles', {}),
                next_step=('確認已提出的開口平面、採用範圍與標高。' if proposed else
                           'source-report --candidate-id; resolve source roles via edit-decisions or revise; review current preview'),
                **({'proposed_opening_type': opening_type, 'graphic_evidence': graphic} if proposed else {}))
    config = decisions.get('opening_annotation_bindings')
    if config is None:
        for identity, row in adopted.items():
            value = row['effective_config'].get('height_mm')
            if value is None:
                value = decisions.get('opening_height_mm')
            if value is None:
                add('height_requires_decision', 'decisions.object_overrides[' + identity + '].height_mm', pending=True, candidate_id=identity)
        return set(), constituents
    if (not isinstance(config, dict) or config.get('schema') != 'dwg-opening-height-bindings-v1'
            or not isinstance(config.get('conventions'), list) or not isinstance(config.get('bindings'), list)):
        add('opening_height_binding_format_invalid', 'decisions.opening_annotation_bindings')
        return set(), constituents
    from dwg_semantic.recognition.annotation_bindings import opening_note_tokens
    notes, tokens, token_issues = opening_note_tokens(document, config)
    for issue in token_issues:
        add(issue['code'], 'decisions.opening_annotation_bindings.conventions')
    bound = {}
    seen_bindings = set()
    for i, binding in enumerate(config['bindings']):
        path = f'decisions.opening_annotation_bindings.bindings[{i}]'
        if not isinstance(binding, dict):
            add('contract_object_required', path)
            continue
        identity = binding.get('id')
        if not _text(identity) or identity in seen_bindings:
            add('opening_binding_identity_invalid', path + '.id')
        seen_bindings.add(str(identity))
        ids = binding.get('target_ids')
        if not isinstance(ids, list) or not ids or not all(_text(k) for k in ids) or len(ids) != len(set(ids)) or not set(ids) <= adopted.keys():
            add('opening_binding_target_invalid', path + '.target_ids')
            continue
        relation = binding.get('relation')
        if (binding.get('policy') not in {'follow_source', 'confirmed_override'} or not isinstance(relation, dict)
                or relation.get('kind') not in {'explicit_source_scope', 'measured_width_and_scope', 'leader_attachment'} or not _text(relation.get('reason'))):
            add('opening_binding_scope_unresolved', path + '.relation')
        reference = binding.get('reference_z_mm')
        if not finite_number(reference):
            add('physical_number_invalid', path + '.reference_z_mm')
            continue
        matches = [t for t in tokens if t['annotation_source_id'] == binding.get('annotation_source_id')
                   and t['convention_id'] == binding.get('convention_id')]
        if len(matches) != 1:
            add('opening_binding_token_unresolved', path + '.annotation_source_id')
            continue
        token = matches[0]
        if isinstance(relation, dict) and relation.get('kind') == 'measured_width_and_scope':
            settings = config.get('proposal_settings')
            if not isinstance(settings, dict) or any(not finite_number(settings.get(k)) or settings[k] <= 0
                    for k in ('maximum_distance_mm', 'maximum_width_error_mm', 'minimum_score_margin_mm')):
                add('opening_binding_scope_unresolved', 'decisions.opening_annotation_bindings.proposal_settings')
        if isinstance(relation, dict) and relation.get('kind') == 'leader_attachment':
            leaders = notes.get(binding.get('annotation_source_id'), {}).get('leader_lines', [])
            if not isinstance(leaders, list) or not any(isinstance(line, dict) and line.get('start_world') is not None for line in leaders):
                add('opening_binding_scope_unresolved', path + '.relation', detail='source leader attachment missing')
        for target in ids:
            if any(k.split(':')[0] != binding['annotation_source_id'].split(':')[0]
                   for k in adopted[target].get('source_entity_ids', [])):
                add('opening_binding_source_mismatch', path + '.target_ids', candidate_id=target)
            if binding.get('policy') == 'confirmed_override':
                local = decisions.get('object_overrides', {}).get(target, {})
                if not (_text(local.get('reason')) and finite_number(local.get('base_z_mm'))
                        and finite_number(local.get('height_mm')) and local['height_mm'] > 0):
                    add('opening_override_requires_exact_values', 'decisions.object_overrides[' + target + ']', candidate_id=target)
            fields = bound.setdefault(target, {})
            meaning = token['meaning']
            if meaning in fields:
                add('opening_height_surface_ambiguous', path, candidate_id=target)
            fields[meaning] = token['value_mm'] + (reference if meaning != 'clear_height' else 0)
    for identity, row in adopted.items():
        effective = row['effective_config']
        fields = bound.get(identity, {})
        value = effective.get('height_mm')
        if not fields and not (finite_number(value) and value > 0 and _text(effective.get('reason'))):
            add('opening_height_coverage_missing', 'decisions.object_overrides[' + identity + '].height_mm',
                pending=True, candidate_id=identity, source_entity_ids=row.get('source_entity_ids', []),
                next_step='bind source annotation token and datum/scope or give reasoned exact opening override; review')
        elif fields and not ('clear_height' in fields or 'head_above_floor' in fields) and not (finite_number(value) and value > 0):
            add('opening_height_coverage_missing', 'decisions.object_overrides[' + identity + '].height_mm', pending=True, candidate_id=identity)
    for target, fields in bound.items():
        if all(k in fields for k in ('sill_above_floor', 'clear_height', 'head_above_floor')):
            if abs(fields['sill_above_floor'] + fields['clear_height'] - fields['head_above_floor']) > .001:
                add('opening_sill_height_head_mismatch', 'decisions.opening_annotation_bindings', candidate_id=target)
        elif 'sill_above_floor' in fields and 'head_above_floor' in fields:
            if fields['head_above_floor'] <= fields['sill_above_floor']:
                add('opening_clear_height_invalid', 'decisions.opening_annotation_bindings', candidate_id=target)
    return ({target for target, fields in bound.items() if 'clear_height' in fields or 'head_above_floor' in fields},
            constituents)


def _result(issues, operation):
    from dwg_semantic.core.issues import issue_records, issue_summary
    grouped = {}
    merged_source_ids = {}
    for issue in issues:
        key = (issue['code'], issue['field'], issue['state'], issue.get('candidate_id'), issue.get('component_id'))
        if key in grouped:
            if key not in merged_source_ids:
                merged_source_ids[key] = set(grouped[key].get('source_entity_ids', []))
            merged_source_ids[key].update(issue.get('source_entity_ids', []))
        else:
            grouped[key] = deepcopy(issue)
    for key, ids in merged_source_ids.items():
        grouped[key]['source_entity_ids'] = sorted(ids)
    issues = list(grouped.values())
    return {'schema': SCHEMA, 'operation': operation, 'status': 'blocked' if issues else 'ready',
            'decision_state': 'invalid' if any(i['state'] == 'error' for i in issues) else
                              'needs_decisions' if issues else 'consistent',
            'issues': issues, 'issue_records': issue_records(issues), 'summary': issue_summary(issues),
            'geometry_recomputed': False, 'applications_contacted': False, 'approval_granted': False}


def check_context(context, *, operation='model', payload=None, require_decisions=True, extra_candidate_ids=(),
                  composites=None, _source_inputs=None):
    from pathlib import Path
    from dwg_semantic.core.workflow_io import _read
    recipe = Path(context['job']) / 'source-composites.json'
    if composites is None and recipe.is_file():
        composites = _read(recipe)
    extra = composites.get('components', []) if isinstance(composites, dict) else []
    if not isinstance(extra, list):
        extra = []
    historical = (payload or {}).get('slab_replay_recipe', {}).get('config')
    if historical is not None:
        # A genuine slab change must be recalculated, not checked against the
        # old saved bottom/region IDs. Metadata kind checks still apply below.
        old = {k: v for k, v in historical.items() if k != 'source_tag_policy'}
        current = {k: v for k, v in (context['decisions'] or {}).get('slabs', {}).items() if k != 'source_tag_policy'}
        if old != current:
            payload = None
    return check_inputs(context['document'], context['decisions'], context.get('classification'),
                        operation=operation, payload=payload, require_decisions=require_decisions, composites=composites,
                        _source_inputs=_source_inputs,
                        extra_candidate_ids=[*extra_candidate_ids, *[r['id'] for r in extra if isinstance(r, dict) and _text(r.get('id'))]])


def require_ready(result):
    if result['issues']:
        raise WorkflowError('基本前置檢查未通過：' + '; '.join(i['field'] + ': ' + i['code'] for i in result['issues'][:8]),
                            issues=result['issues'])

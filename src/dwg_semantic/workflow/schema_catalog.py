"""Decision patch examples assembled from the supported decision contracts."""

from dwg_semantic.core.decision_edit import PATCH_OPERATIONS, PATCH_SCHEMA
from dwg_semantic.geometry.fixed_rules import CATEGORIES, FIXED
from dwg_semantic.geometry.material_partition import CATEGORIES as PARTITION_CATEGORIES
from dwg_semantic.geometry.modeling_standard import PROJECTION_CLOSURE
from dwg_semantic.geometry.slabs.wall_under_roof import OPERATION, TARGET_CATEGORIES
from dwg_semantic.recognition.candidate_contract import MATERIAL_KINDS, PHYSICAL

SECTIONS = ('slabs', 'stair_opening_bindings', 'approved_threshold_projection',
            'wall_under_roof', 'object_overrides', 'opening_height_rules',
            'partial_boundary_sources', 'unmodeled_remainder', 'plan_domain', 'material_assignments', 'material_partition', 'edit_patch')
ROLE_CHOICES = PHYSICAL | {'reference', 'exclude'}


def set_edit(path, value):
    return {'op': 'set', 'path': path, 'value': value}


def patch_envelope(source, decisions, reason, edits):
    return {'schema': PATCH_SCHEMA, 'source_sha256': source,
            'expected_decisions_file_sha256': decisions, 'reason': reason, 'edits': edits}


def threshold_binding(*, example=False):
    return {'closure_mode': PROJECTION_CLOSURE,
            'source_wall_entity_ids': ['wall-left', 'wall-right'] if example else [],
            'footprint': {'outer': [[100, 100], [900, 100], [900, 600], [100, 600]] if example else [],
                          'holes': []},
            'applies_to_system_ids': ['roof'] if example else [],
            'slab_owner_evidence': 'Reviewed roof scope spans the whole stair room' if example else '',
            'projection_closure_evidence': 'Reviewed inner faces and thresholds close the whole stair room' if example else ''}


def _section(edits, required, optional=(), enums=None, invariants=(), validators=()):
    return {'patch': patch_envelope('0' * 64, '0' * 64, 'Reviewed decision and source basis', edits),
            'required': list(required), 'optional': list(optional), 'enums': enums or {},
            'invariants': list(invariants), 'validators': list(validators)}


def catalog(section, *, job=None):
    roof = {'kind': 'region', 'system_id': 'roof', 'component_id': 'actual-overhead-region-id'}
    ring = {'outer': [[0, 0], [2000, 0], [2000, 2000], [0, 2000]], 'holes': []}
    material = {'category': 'curtain', 'footprint_confirmed': True, 'primary_source_layer': 'CAD-layer',
                'base_z_mm': 0, 'height_mm': 3300, 'reason': 'Confirmed source contour and dimensions'}
    source_review = 'Confirmed line remains evidence for the unmodified slab perimeter'
    sections = {
        'slabs': _section(
            [set_edit(['slabs', key], value) for key, value in {
                'enabled': True, 'confirmed_scope': True, 'floor_datum_m': 0,
                'assembly_mode': FIXED['slab_assembly_mode'],
                'derived_tag': {'tag': 'RC', 'source_layer': 'CAD-layer', 'kind': 'derived'},
                'systems': [{'id': 'roof', 'role': 'overhead', 'default_top_z_mm': 3500,
                             'default_thickness_mm': 200, 'extent': ring,
                             'source_entity_ids': ['boundary-id'], 'evidence': ['Reviewed source boundary']}],
            }.items()],
            ['enabled', 'confirmed_scope', 'floor_datum_m', 'systems[].id', 'systems[].role',
             'Tag for each system: tag_binding or derived_tag at system or slabs scope',
             'systems[].extent or annotation_bindings', 'systems[] vertical profile and source evidence'],
            ['systems[].zones', 'systems[].openings', 'systems[].default_thickness_mm',
             'annotation_bindings', 'stair_opening_bindings'],
            {'systems[].role': ['floor', 'overhead'], 'fixed assembly_mode': [FIXED['slab_assembly_mode']]},
            ['Preserve the actual outline and all approved holes. Explicit thickness policy requires a thickness; otherwise the standard default is 200 mm.',
             'For a source tag_binding, set kind to source, use a source_layer evidenced by the system source_entity_ids, and use its allocated Tag name.',
             'For a derived Tag, set kind to derived and supply nonempty, nonreserved tag and source_layer names. A system can inherit the slabs-level binding or derived_tag.'],
            ['data_contract.check_inputs', 'slab_modeling.prepare_slabs', 'modeling_standard.apply_standard_decisions']),
        'stair_opening_bindings': _section(
            [set_edit(['slabs', 'stair_opening_bindings', 'closed-stair-candidate-id'],
                      {'applies_to_system_ids': ['roof'], 'reason': 'Reviewed exact slab owner for the complete stair enclosure'})],
            ['exact closed stair candidate ID', 'applies_to_system_ids or applies_to_system_id', 'reason'],
            ['slab_owner_evidence'], invariants=['Only distinct existing slab system IDs. XY overlap alone does not establish the slab owner.'],
            validators=['modeling_standard.apply_standard_decisions']),
        'approved_threshold_projection': _section(
            [set_edit(['slabs', 'stair_opening_bindings', 'unresolved-stair-candidate-id'], threshold_binding(example=True))],
            list(threshold_binding()), ['reason'], {'closure_mode': [PROJECTION_CLOSURE]},
            ['Full enclosure including landings. A valid simple outer ring, empty holes and distinct native wall/threshold IDs touching the boundary.',
             'Actual stair marks must intersect the interior. No overlap with a closed stair enclosure. Every chosen slab must cover the entire cut.'],
            ['modeling_standard._projection_opening', 'modeling_standard.apply_standard_decisions']),
        'wall_under_roof': _section(
            [set_edit(['wall_under_roof', key], value) for key, value in {
                'enabled': True, 'operation': OPERATION, 'target_categories': list(CATEGORIES),
                'uncovered_policy': 'height_projection_regions', 'require_projected_coverage': True,
                'height_projection_regions': [{'id': 'projection-reviewed-gap', 'footprint': ring,
                    'roof_component_ids': [roof], 'cap_z_mm': 3300, 'source_entity_ids': ['boundary-id'],
                    'reason': 'Reviewed height projection over exact uncovered material'}],
            }.items()],
            ['enabled', 'operation', 'target_categories', 'height_projection_regions[].id',
             'footprint', 'roof_component_ids', 'cap_z_mm', 'source_entity_ids'],
            ['target_component_ids', 'require_projected_coverage', 'reason'],
            {'operation': [OPERATION], 'target_categories': sorted(TARGET_CATEGORIES),
             'projection reference.kind': ['region']},
            ['Use actual overhead horizontal regions and their actual bottoms and sources. Preserve exact gap polygons or disjoint parts. Review performs spatial coverage and material QA.'],
            ['data_contract._roof_checks', 'roof_inputs.check_roof_inputs', 'wall_under_roof.resolve_walls_under_roof']),
        'object_overrides': _section(
            [set_edit(['object_overrides', 'exact-candidate-or-source-id', 'category'], 'reference'),
             set_edit(['object_overrides', 'exact-candidate-or-source-id', 'reason'], 'Reviewed reference role')],
            ['exact candidate or placed source ID', 'category', 'reason for explicit reference/exclude'],
            ['height_mm', 'base_z_mm', 'thickness_mm', 'host_ids', 'primary_source_layer', 'footprint_confirmed',
             'material_candidate_refs', 'lintel_primary_source_layer'], {'category': sorted(ROLE_CHOICES)},
            ['Candidate role is local to the selected contour. Source assignments require exact placed identities. Positive physical heights and thicknesses must be finite.'],
            ['data_contract.check_inputs', 'candidate_contract.role_records', 'candidate_config.candidate_config']),
        'opening_height_rules': _section(
            [set_edit(['object_overrides', 'exact-adopted-opening-id', 'base_z_mm'], 900),
             set_edit(['object_overrides', 'exact-adopted-opening-id', 'height_mm'], 1200)],
            ['exact adopted opening ID', 'base_z_mm', 'height_mm'],
            ['opening_annotation_bindings', 'lintel_primary_source_layer'],
            invariants=['Use the job Z datum. Clear height equals head minus sill and is positive. Reference openings keep their source evidence. Annotation bindings have independent note, unit and coverage validation.',
                        'Set lintel_primary_source_layer on the opening object override to a source layer of the verified lintel hosts.'],
            validators=['data_contract._opening_checks', 'annotation_bindings.opening_height_targets']),
        'partial_boundary_sources': _section(
            [set_edit(['source_dispositions', 'partial-line-id'], {'status': 'reference', 'reason': source_review}),
             set_edit(['slabs', 'systems', 0, 'source_entity_ids'], ['boundary-id']),
             set_edit(['slabs', 'systems', 0, 'evidence'],
                      [{'method': 'reviewed_partial_boundary_source_support',
                        'source_entity_ids': ['boundary-id', 'partial-line-id'],
                        'supports': [{'source_entity_id': 'partial-line-id', 'partial_boundary_support': True}],
                        'reason': source_review}])],
            ['exact partial-boundary source ID', 'status', 'reason', 'original source support evidence'],
            enums={'status': ['reference']},
            invariants=['Use underside-project to preserve existing evidence and refine every affected system/projection. Preserve all boundaries; keep material-adopted sources out of the reference-only selection.'],
            validators=['underside_preflight.draft_patch', 'remainder_contract.remainder_issues']),
        'unmodeled_remainder': _section(
            [set_edit(['source_dispositions', 'exact-placed-source-id'],
                      {'status': 'reference', 'scope': 'unmodeled_remainder',
                       'reason': 'Confirmed the uncovered remainder is 2D reference linework'})],
            ['exact placed source ID', 'status', 'scope', 'reason'],
            enums={'status': ['reference'], 'scope': ['unmodeled_remainder']},
            invariants=['Use batch-decide --triage TRIAGE --action dispose-unmodeled-remainder --reason REASON with a source_disposition_incomplete cluster, --layer or --source-ids-file.',
                        'In --plan use clusters, layer or selector.source_ids. Each operation uses its own selectors.',
                        'Review the uncovered span before recording the reason. The exact source must already have final material provenance and measured partial coverage.'],
            validators=['source_accounting.final_source_accounting', 'remainder_contract.remainder_issues']),
        'plan_domain': _section(
            [set_edit(['object_overrides', 'exact-source-id-outside-selected-plan', 'category'], 'reference'),
             set_edit(['object_overrides', 'exact-source-id-outside-selected-plan', 'reason'],
                      'Reviewed another plan domain for modeling')],
            ['--triage TRIAGE', '--action select-plan-domain', '--cluster CL-DOMAIN-ID', '--reason REASON on apply'],
            invariants=['Plan operations use action select-plan-domain and a single ID in clusters.',
                        'The selected domain stays active. Exact sources and their wholly supported candidates in other domains receive reference dispositions.',
                        'Decision edit receipts retain the previous settings for reversal.'],
            validators=['batch-decide --dry-run']),
        'material_assignments': _section(
            [set_edit(['object_overrides', 'exact-material-candidate-id', key], value) for key, value in material.items()],
            list(material), ['thickness_mm', 'material_candidate_refs'],
            {'direct material candidate kind': sorted(MATERIAL_KINDS), 'category': sorted(PHYSICAL)},
            ['Category must match the recognized material candidate. Use a source-bound material recipe for unresolved faces. The white-model assignment sets semantic material role.'],
            ['candidate_review.draft_patch', 'candidate_contract.material_binding', 'data_contract._composite_checks']),
        'material_partition': _section(
            [set_edit(['material_partition', field], value) for field, value in {
                'enabled': True, 'priority_categories': ['column', 'structural_wall', 'architectural_wall',
                                                        'curtain', 'curtain_accessory'],
                'reason': 'Explicitly confirmed material ownership order for this source',
            }.items()],
            ['enabled', 'priority_categories', 'reason'], ['preserve_owner_source_bindings'],
            {'priority_categories': sorted(PARTITION_CATEGORIES)},
            ['Ownership changes apply within the same source and Z interval. The material union and its holes remain invariant.',
             'Supply the ordered categories and nonempty reason after explicit user confirmation. There is no default priority.',
             'Optional source binding pairs require exact owner_component_id, candidate_id, reason and verified intersection.'],
            ['data_contract.check_inputs', 'material_partition.partition_materials',
             'material_partition._binding_choices', 'partition_coverage.verified_source_coverage']),
        'edit_patch': _section(
            [set_edit(['object_overrides', 'exact-source-id', 'category'], 'reference'),
             set_edit(['object_overrides', 'exact-source-id', 'reason'], 'Reviewed source role')],
            ['schema', 'source_sha256', 'expected_decisions_file_sha256', 'reason', 'edits',
             'edits[].op', 'edits[].path', 'edits[].value for set'],
            ['job_input_binding', 'selection', 'batch_operations', 'source_composites generated by batch-decide'],
            enums={'op': sorted(PATCH_OPERATIONS), 'schema': [PATCH_SCHEMA]},
            invariants=['Replace both example hashes with the current source and raw decisions file hashes. Use exact IDs. Approval is separate and approved jobs use revise.',
                        'Export a supplementary contour patch with batch-decide --output-patch and replay it with edit-decisions. The patch binds the current job inputs, exact face contours and placed source IDs.'],
            validators=['decision_edit.prepare_patch', 'source_review.edit_decisions']),
    }
    if job is not None:
        from pathlib import Path
        from dwg_semantic.core.primitives import digest_file
        from dwg_semantic.core.workflow_io import _read
        job = Path(job).resolve()
        source = _read(job / 'document.json')['intake']['source_sha256']
        decisions = digest_file(job / 'decisions.json')
        for entry in sections.values():
            entry['patch'].update(source_sha256=source, expected_decisions_file_sha256=decisions)
    return sections if section == 'all' else sections[section]


def render_schema(section, sections):
    import json
    sections = sections if section == 'all' else {section: sections}
    lines = []
    for name, row in sections.items():
        lines += [f'## {name}', '', '```json', json.dumps(row['patch'], ensure_ascii=False, indent=2), '```',
                  '', 'Required · ' + ', '.join(row['required'])]
        if row['optional']:
            lines.append('Optional · ' + ', '.join(row['optional']))
        lines.extend(key + ' · ' + ', '.join(values) for key, values in row['enums'].items())
        lines.extend('- ' + invariant for invariant in row['invariants'])
        lines += ['Contract · ' + ', '.join(row['validators']), '']
    return '\n'.join(lines)

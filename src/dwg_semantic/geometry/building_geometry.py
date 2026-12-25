"""Prepare the shared source-bound construction geometry."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.core.workflow_observation import measured
from dwg_semantic.geometry.assembly_contract import (
    RECIPE_SCHEMA,
    _assembly_decisions,
    _prepared_base_rules,
)


def finalize_building_base(base, document, classification, decisions):
    """One deterministic source/derived contract for full and scoped assembly."""
    from dwg_semantic.core.primitives import json_sha256 as _json_hash
    from dwg_semantic.geometry.slabs.slab_validation import _solid_overlaps, evaluate_slab_joins
    from dwg_semantic.geometry.geometry import validate_opening_clearance
    from dwg_semantic.recognition.source_entities import _entities
    from dwg_semantic.geometry.source_accounting import attach_final_source_accounting
    from dwg_semantic.recognition.decision_binding import initial_binding
    from dwg_semantic.geometry.initial_index import initial_seed
    from dwg_semantic.geometry.assembly_contract import prepared_base_decisions
    base = deepcopy(base)
    for name in ('groups','references','excluded','opening_audit'):
        if name in base:
            base[name].sort(key=lambda row:str(row.get('id')))
    for name in ('native_lattice_preparation_audit','material_manifold_partition_audit','collapsed_boolean_residual_audit'):
        if name in base:
            base[name].sort(key=digest)
    for rows in base.get('automatic_recognition_transfer',{}).values():
        if isinstance(rows,list):rows.sort()
    replaced={'opening_conflicting_solids','overlapping_solid_components','source_disposition_incomplete','no_solid_components'}
    base['blockers']=[r for r in base['blockers'] if not isinstance(r,dict) or r.get('code') not in replaced]
    base['overlap_audit']=_solid_overlaps(base['groups'])
    joins=evaluate_slab_joins(base['groups'],policy=base.get('slab_join_policy'), _overlaps=base['overlap_audit'])
    if base.get('slab_join_policy') is not None:base['slab_join_audit']=joins
    base['blockers'].extend({'code':'overlapping_solid_components',**r} for r in joins['unresolved_overlaps'])
    base['blockers'].extend(validate_opening_clearance(base))
    base['blockers'].extend(attach_final_source_accounting(document,base,decisions,classification))
    if not base['groups']:base['blockers'].append({'code':'no_solid_components'})
    base['blockers'].sort(key=digest)
    effective=deepcopy(decisions)
    effective.update(_prepared_base_rules(base))
    context=prepared_base_decisions(effective)
    base.update(document_digest=_json_hash(document),classification_digest=_json_hash(classification),decisions_digest=_json_hash(context))
    base['decision_context']=initial_binding(document,context)
    base['initial_component_index']=initial_seed(document,base)
    base['counts']={'source_entities':len(_entities(document)),'solids':len(base['groups']),
        'references':len(base['references']),'excluded':len(base['excluded']),'blockers':len(base['blockers'])}
    clean=_assembly_decisions(decisions)
    base['assembly_recipe']={'schema':RECIPE_SCHEMA,'input_decisions_digest':digest(clean),
        'geometry_origin':'existing_modeling_engine_with_source_bound_job_decisions',
        'height_rule_origin':'canonical_recipe_replay_not_an_independent_user_height_claim'}
    return base,effective


def prepare_building_geometry(document, classification, decisions, *, _scope=None, _slab_groups=None):
    from dwg_semantic.geometry.geometry import prepare_model
    from dwg_semantic.geometry.slabs.roof_height import roof_height_seed
    from dwg_semantic.geometry.material_conditioning import prepare_review_geometry
    clean = deepcopy(_assembly_decisions(decisions))
    # Physical values come from existing job decisions / the existing RC seed.
    seed = roof_height_seed(document,clean,slab_groups=_slab_groups)
    kwargs={}if _scope is None else {'_source_scope':set(_scope['material_source_ids'])|set(_scope['opening_source_ids'])|set(_scope.get('reference_source_ids',[])),
                                    '_opening_scope':set(_scope['opening_ids'])}
    base = measured('building_recipe',prepare_model,document,classification,seed,_source_replay_decisions=clean,**kwargs)
    base = measured('geometry_canonicalization',prepare_review_geometry,base)
    if _scope is not None and base.get('opening_height_recipe') is None and not base['groups'] and not base.get('opening_audit'):
        base['opening_height_recipe'] = {'schema': 'dwg-opening-height-replay-v1', 'materials': [], 'openings': []}
    return base


def assemble_building_base(document, classification, decisions, *, _scope=None, _slab_groups=None):
    """Build and bind geometry for an independent review or diagnostic."""
    base = prepare_building_geometry(
        document, classification, decisions, _scope=_scope, _slab_groups=_slab_groups,
    )
    return (base, decisions) if _scope is not None else finalize_building_base(
        base, document, classification, decisions,
    )

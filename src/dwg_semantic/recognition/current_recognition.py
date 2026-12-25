"""Recognize current source geometry for plan replay."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.recognition.closed_profile_evidence import CLOSED_PROFILES


def _current_recognition(document,rules,decisions):
    from dwg_semantic.recognition.opening_binding_proposal import bind_native_endcap_throat_recipes
    from dwg_semantic.recognition.plan_recognition import recognize_plan
    recognition=deepcopy((decisions or{}).get('recognition')or{})
    overrides=recognition.get('source_network',{}).get('opening_host_alignment_overrides',{})
    recipes=[]
    for row in overrides.values():
        spec=row.get('native_endcap_throat')
        if spec is not None:
            recipes.append({k:deepcopy(v)for k,v in spec.items()if k not in
                ('footprint','canonical_contract_sha256','source_footprint_override_binding')}|
                {'tolerance_mm':row['tolerance_mm']})
    if recipes:recognition=bind_native_endcap_throat_recipes(document,rules,recognition,recipes)
    return recognize_plan(document,rules,decisions=recognition or None)


def _initial_scope_dependencies(document,rules,decisions,selected_ids,classification=None,*,closed_profiles=False):
    """Derive scope from approved source inputs, not mutable SKP declarations."""
    from dwg_semantic.recognition.plan_geometry import SourceIndex, active_plan_ids
    from dwg_semantic.recognition.network_config import source_network_config
    from dwg_semantic.recognition.network_scopes import source_domain_indices
    from dwg_semantic.recognition.recognition_settings import recognition_settings
    if closed_profiles:
        automatic=_current_recognition(document,rules,decisions)
        contracts=[r['source_planar_contract'] for r in automatic['wall_materials']+automatic['columns']
            if r.get('source_planar_contract',{}).get('method')==CLOSED_PROFILES
            and set(r['source_planar_contract']['source_entity_ids'])&set(selected_ids)]
        if not contracts:raise ValueError('Approved complete closed-profile source family cannot be rederived')
        return {k for c in contracts for k in c['source_entity_ids']}
    recognition=decisions.get('recognition')or{}
    settings=recognition_settings(rules,recognition)
    index=SourceIndex(document,precision=settings['precision_mm'])
    cfg=source_network_config(index,rules,settings,recognition.get('source_network'))
    layers=set().union(*(set(v)for k,v in cfg.items()if k.endswith('_layers')))
    required=set()
    for scope,_ in source_domain_indices(index,cfg,active_plan_ids(index,classification)):
        domain={k for k in scope.by_id if scope.layers[k]in layers and scope.lines_by_id[k]}
        if domain&set(selected_ids):required|=domain
    return required

"""Propose exact native opening bindings from source CAD."""
from __future__ import annotations

import copy
import math

from dwg_semantic.recognition.explicit_opening_binding import (
    BINDING_SCHEMA,
    _native_segment,
    _recipe_ids,
    _recipe_selectors,
    candidate_context,
    common_network,
    decision_context,
    native_evidence,
    source_geometry,
)
from dwg_semantic.recognition.plan_geometry import SourceIndex, active_plan_ids


def bind_native_endcap_throat_recipes(document, rules, decisions, recipes, *, classification=None,_material_decisions=None):
    """Source-only proposals, no supplied polygon/hash/candidate/approval."""
    from dwg_semantic.recognition.network_config import source_network_config
    from dwg_semantic.recognition.recognition_settings import DEFAULTS
    from dwg_semantic.recognition.network_scopes import source_domain_indices
    from dwg_semantic.recognition.source_network import wall_network, opening_network
    if isinstance(decisions,dict)and 'layer_mapping'in decisions:
        job=copy.deepcopy(decisions)
        recognition=copy.deepcopy(job.get('recognition')or{'source_sha256':job.get('source_sha256')})
        job['recognition']=bind_native_endcap_throat_recipes(document,rules,recognition,recipes,
            classification=classification,_material_decisions=decisions)
        return job
    if not isinstance(recipes, list) or not recipes:
        raise ValueError('Nonempty native source construction recipes required')
    if decisions.get('source_sha256') != document.get('intake', {}).get('source_sha256'):
        raise ValueError('Exact current source decisions required')
    result = copy.deepcopy(decisions)
    from dwg_semantic.recognition.recognition_settings import recognition_settings
    settings = recognition_settings(rules,result)
    index = SourceIndex(document, precision=settings['precision_mm'])
    cfg = source_network_config(index, rules, settings, result.get('source_network'))
    for r in cfg['opening_host_alignment_overrides'].values(): r.pop('native_endcap_throat', None)
    result['source_network'] = cfg
    resolved = []
    for recipe in recipes:
        finite = {'cap_source_entity_ids', 'host_side_source_entity_ids', 'tolerance_mm', 'reason'}
        tjamb = {'mode', 'anchor_cap_source_entity_id', 'opposed_face_source_entity_id',
                 'anchor_side_source_entity_ids', 'tolerance_mm', 'reason'}
        extension=tjamb|{'maximum_extension_mm'}
        if not isinstance(recipe, dict) or not (set(recipe) == finite or
                (set(recipe)in(tjamb,tjamb|{'wall_opening_extent'})and recipe['mode']=='native_t_jamb')or
                (set(recipe)==extension and recipe['mode']=='extended_t_jamb')):
            raise ValueError('Recipe must name only native constructors, measured bound and reason')
        source_geometry(document,_recipe_ids(recipe))
        if 'wall_opening_extent'in recipe:
            if not isinstance(recipe['wall_opening_extent'],dict):raise ValueError('Material-cap opening extent must be a source-bound intent object')
            source_geometry(document,recipe['wall_opening_extent'].get('inner_frame_source_entity_ids',[]))
        for selector in _recipe_selectors(recipe):
            _native_segment(index,selector)
        tol = recipe['tolerance_mm']
        if isinstance(tol, bool) or not isinstance(tol, (int, float)) or not math.isfinite(tol) or tol <= 0 or not str(recipe['reason']).strip():
            raise ValueError('Finite positive local bound and reason required')
        probe = copy.deepcopy(cfg); probe['host_face_alignment_tolerance_mm'] = tol
        probe['opening_host_alignment_overrides'] = {}
        matches = []; rejected = []
        for scope, _ in source_domain_indices(index, probe, active_plan_ids(index, classification)):
            walls, columns, _, segments = wall_network(scope, probe)
            candidates = []
            opening_network(scope, walls, columns, segments, probe, initial_candidates=candidates)
            for c in candidates:
                local = copy.deepcopy(probe)
                local['opening_host_alignment_overrides'][c['id']] = {'tolerance_mm': tol, 'reason': recipe['reason']}
                try: native_evidence(scope, c, recipe, walls+columns, local,decisions=_material_decisions or result)
                except (KeyError, TypeError, ValueError) as error:
                    rejected.append({'candidate_id':c['id'],'predicate':str(error)})
                    continue
                actual = []
                opening_network(scope, walls, columns, segments, local, initial_candidates=actual)
                c = next(r for r in actual if r['id'] == c['id'])
                matches.append((scope, c, walls+columns,actual))
        if len(matches) != 1:
            raise ValueError('Native recipe must identify exactly one current opening; matches='+str(len(matches))+'; predicates='+str(rejected))
        scope, c, hosts,all_openings = matches[0]
        if any(old[1]['id'] == c['id'] for old in resolved): raise ValueError('Duplicate recipe ownership')
        cfg['opening_host_alignment_overrides'][c['id']] = {
            'tolerance_mm': tol, 'reason': recipe['reason'],
            'native_endcap_throat': {k: copy.deepcopy(v) for k, v in recipe.items() if k != 'tolerance_mm'}}
        resolved.append((scope, c, hosts,all_openings))
    # Freeze every native constructor first; then build each complete domain
    # once so bindings cannot depend on recipe iteration order.
    domains = {}
    for scope, c, hosts,all_openings in resolved:
        key = tuple(sorted(scope.by_id))
        domain = domains.setdefault(key, {'scope': scope, 'hosts': hosts, 'candidates': {},'all_openings':all_openings})
        domain['candidates'][c['id']] = c
    for domain in domains.values():
        candidates = domain['candidates']
        specs = {k: cfg['opening_host_alignment_overrides'][k]['native_endcap_throat'] for k in candidates}
        _, proofs, _ = common_network(domain['scope'], domain['hosts'], candidates, specs, result,domain['all_openings'],material_decisions=_material_decisions)
        for identity, spec in specs.items():
            c = candidates[identity]
            material_sources=(proofs[identity]['proof'].get('unresolved_material_host_construction')or{}).get('source_entity_ids',[])
            frames=(spec.get('wall_opening_extent')or{}).get('inner_frame_source_entity_ids',[])
            ids = sorted(set(c['source_entity_ids']+c['host_audit'].get('host_source_entity_ids',[])+material_sources+_recipe_ids(spec)+frames))
            _, sha = source_geometry(document, ids)
            spec['footprint'] = proofs[identity]['footprint']
            spec['canonical_contract_sha256'] = proofs[identity]['proof']['canonical_arrangement_sha256']
            spec['source_footprint_override_binding'] = {
                'schema': BINDING_SCHEMA, 'source_sha256': document['intake']['source_sha256'],
                'source_geometry_entity_ids': ids, 'source_geometry_sha256': sha,
                'candidate_sha256': candidate_context(c), 'decision_context_sha256': decision_context(result)}
    return result

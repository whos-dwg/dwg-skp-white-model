"""Shared RC slab numeric and default rules."""
from __future__ import annotations

import re


HEIGHT_TOLERANCE_MM = 1e-6

DEFAULT_SLAB_THICKNESS_MM = 200.0

DEFAULT_SLAB_THICKNESS_RULE = "slab.nominal_thickness_200.v1"
SLAB_REGION_LAYER = re.compile(r'[頂顶底]板|[樓楼]板|降[板版]|slab|slab.?opening|rc.?opening|floor.?opening', re.I)


def _region_decision(frame_id, symbols, associated, overrides, *, excluded_context=False, gross_boundary=False):
    identities={frame_id}|{identity for symbol in symbols for identity in symbol['source_entity_ids']}
    supplied=[(key,overrides[key])for key in sorted(identities & overrides.keys())]
    # An explicit frame decision describes the complete boundary, including any
    # mark contained in it. Keep shadowed mark overrides in the review evidence.
    chosen=[(frame_id,overrides[frame_id])]if frame_id in overrides else supplied
    issues=[]
    for identity,value in chosen:
        if not isinstance(value,dict)or not isinstance(value.get('action'),str)or value['action']not in {'opening','level_change','retain','exclude'}or not isinstance(value.get('reason'),str)or not value['reason'].strip():
            issues.append({'code':'slab_region_override_invalid','source_entity_id':identity,
                           'detail':'Exact source-ID override requires opening/level_change/retain/exclude and a nonempty reason.'})
    actions={value['action']for _,value in chosen if isinstance(value,dict)and isinstance(value.get('action'),str)}
    if len(actions)>1:issues.append({'code':'slab_region_overrides_conflict','source_entity_ids':[key for key,_ in chosen]})
    base={'rule_id':_OPENING_DEFAULT_RULE,'source_entity_ids':sorted(identities),'accepted_for_modeling':False,
          'override_candidates':[{'source_entity_id':key,'decision':value}for key,value in supplied]}
    if issues:return {**base,'action':'unresolved','basis':'invalid_or_conflicting_explicit_override','issues':issues}
    if chosen:
        identity,value=chosen[0]
        return {**base,'action':value['action'],'basis':'explicit_source_entity_override',
                'override_source_entity_id':identity,'reason':value['reason'],'issues':[]}
    if gross_boundary:return {**base,'action':'retain','basis':'gross_slab_extent_is_not_an_opening_mark','issues':[]}
    if excluded_context:return {**base,'action':'unresolved','basis':'non_slab_component_context','issues':[]}
    roles={role for a in associated if not a['excluded_from_slab_parameters']for role in a['roles']}
    opening='opening_note'in roles;drop='level_change_note'in roles;negated='opening_note_negated'in roles
    if (opening and drop)or(opening and negated):
        return {**base,'action':'unresolved','basis':'explicit_annotation_conflict','issues':[{'code':'slab_opening_note_conflict'}]}
    if negated:return {**base,'action':'retain','basis':'explicit_no_opening_note','issues':[]}
    if drop:return {**base,'action':'level_change','basis':'explicit_lowered_slab_note','issues':[]}
    if opening:return {**base,'action':'opening','basis':'explicit_opening_note','issues':[]}
    if symbols:
        return {**base,'action':'opening','basis':'authorized_bounded_mark_default',
                'reason':'Bounded X or bent-diagonal opening mark defaults to an opening; explicit source notes and exact-ID exceptions take priority. A numeric H alone does not cancel this default.',
                'issues':[]}
    if 'level_change_candidate'in roles:
        return {**base,'action':'unresolved','basis':'numeric_H_without_opening_or_drop_note','issues':[]}
    return {**base,'action':'unresolved','basis':'bounded_outline_without_recognized_opening_mark','issues':[]}


_OPENING_DEFAULT_RULE = 'slab.bounded_opening_mark_default.v1'

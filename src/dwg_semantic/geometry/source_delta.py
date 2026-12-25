"""Read source changes without starting a revision."""
from __future__ import annotations

import ntpath

from dwg_semantic.core.primitives import json_sha256 as digest


def source_changes(old,new):
    from dwg_semantic.recognition.source_entities import entity_key
    before,after=source_rows(old),source_rows(new)
    delta=source_delta({str(k):_physical(v)for k,v in before.items()},{str(k):_physical(v)for k,v in after.items()})
    changed={k for k in before.keys()|after.keys()if str(k)in set(sum(delta.values(),[]))}
    old_ids={entity_key(before[k])for k in changed if k in before}
    new_ids={entity_key(after[k])for k in changed if k in after}
    if not changed:raise LocalUnavailable('no_normalized_geometry_delta_full_source_review')
    from dwg_semantic.core.primitives import source_plane
    for key in before.keys()&after.keys():
        if key not in changed:continue
        for field in ('type','layer','original_layer','effective_layer','block_layer','source_layers','normal','normal_world','transform','transform_world'):
            if before[key].get(field)!=after[key].get(field):raise LocalUnavailable('source_role_or_transform_changed:'+field)
        if source_plane(before[key])!=source_plane(after[key]):raise LocalUnavailable('source_plane_changed_requires_full_review')
    for key in ('units','input_units','scale_to_mm','source_path'):
        if old['intake'].get(key)!=new['intake'].get(key):raise LocalUnavailable('source_unit_scale_or_path_changed:'+key)
    for key in ('database','source_profile_binding'):
        if old.get(key)!=new.get(key):raise LocalUnavailable('source_database_or_profile_context_changed:'+key)
    for row in [*old.get('entities',[]),*old.get('resolved_instances',[])]:
        if row.get('type')in ('INSERT','BLOCK_REFERENCE'):
            matches=[r for r in [*new.get('entities',[]),*new.get('resolved_instances',[])]if stable_key(r)==stable_key(row)]
            if len(matches)!=1 or _physical(row)!=_physical(matches[0]):raise LocalUnavailable('container_transform_or_structure_changed_requires_full_review')
    return before,after,changed,delta,old_ids,new_ids


def source_delta(previous, current):
    return {'added': sorted(set(current) - set(previous)),
            'deleted': sorted(set(previous) - set(current)),
            'modified': sorted(k for k in set(previous) & set(current) if digest(previous[k]) != digest(current[k]))}


class LocalUnavailable(ValueError):pass


def stable_key(row):
    file=row.get('source_file')
    handle=row.get('source_handle')or row.get('handle')
    if not file or not handle:raise LocalUnavailable('source_file_full_instance_and_handle_required')
    return (ntpath.normcase(ntpath.normpath(file)),str(row.get('instance_path')or''),str(handle))


def source_rows(document):
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    rows={}
    for row in model_entities(document):
        key=stable_key(row)
        if key in rows:raise LocalUnavailable('ambiguous_source_instance_identity')
        rows[key]=row
    if len({entity_key(r)for r in rows.values()})!=len(rows):raise LocalUnavailable('duplicate_source_entity_ids')
    return rows


def _physical(row):
    return {k:v for k,v in row.items()if k not in ('entity_id','source_id')}

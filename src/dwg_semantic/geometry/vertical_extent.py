"""Explicit source-bound dimensions for bounded façade accessories.

A role label never grants an exception to full-height walls or curtains.
The ordinary job review/approval still owns these proposed dimensions.
"""
import math
from copy import deepcopy

FIELD='bounded_vertical_extent'
SCHEMA='dwg-bounded-source-accessory-extent-v1'


def bounded_extent(row):
    value=row.get(FIELD)
    if value is None:return None
    if not isinstance(value,dict)or value.get('schema')!=SCHEMA:
        raise ValueError('Invalid bounded source accessory extent schema')
    if row.get('category')!='curtain_accessory' or value.get('basis')!='explicit_job_dimensions':
        raise ValueError('Only an explicitly dimensioned source accessory can have a bounded extent')
    ids=value.get('source_entity_ids')
    physical=set(row.get('source_entity_ids',[]))-set(row.get('reference_source_entity_ids',[]))
    if (not isinstance(ids,list)or not ids or any(not isinstance(k,str)or not k for k in ids)
            or len(set(ids))!=len(ids)or set(ids)!=physical):
        raise ValueError('Bounded accessory dimensions must bind its exact physical source IDs')
    if not isinstance(value.get('reason'),str)or not value['reason'].strip():
        raise ValueError('Bounded accessory dimensions need their source/job reason')
    base,top=value.get('base_z_mm'),value.get('top_z_mm')
    actual_base,height=row.get('base_z_mm'),row.get('height_mm')
    if (any(isinstance(v,bool)or not isinstance(v,(int,float))or not math.isfinite(v)
            for v in (base,top,actual_base,height))or top<=base or height<=0
            or abs(actual_base-base)>1e-6 or abs(actual_base+height-top)>1e-6):
        raise ValueError('Actual accessory interval differs from its explicit source-bound dimensions')
    return deepcopy(value)


def attach_bounded_extent(row,config):
    if FIELD in config:
        row[FIELD]=deepcopy(config[FIELD])
        bounded_extent(row)
    return row


def fixed_vertical_scope(groups,opening_records=()):
    from dwg_semantic.geometry.fixed_rules import CATEGORIES
    from dwg_semantic.geometry.openings.opening_partitions import is_source_bound_opening_sill, is_supported_opening_partition
    verticals=[];bounded=[];issues=[]
    for row in groups:
        if row.get('category')not in CATEGORIES:continue
        try:extent=bounded_extent(row)
        except (TypeError,ValueError)as error:
            issues.append({'code':'fixed_standard_bounded_accessory_extent_invalid',
                           'component_id':row.get('id'),'detail':str(error)})
            extent=None
        if extent is not None:
            bounded.append({'component_id':row['id'],**extent})
        elif (not str(row.get('semantic_subrole','')).lower().startswith(('railing','欄杆','栏杆'))
                and not is_source_bound_opening_sill(row,opening_records)
                and not is_supported_opening_partition(row,groups,opening_records)):
            verticals.append(row)
    return verticals,bounded,issues

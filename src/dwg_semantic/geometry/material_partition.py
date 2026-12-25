"""Explicitly reviewed ownership of overlapping source-bound material.

Only ownership changes. The source material union, cavities and coordinates
are invariant; slabs and opening cutters never enter this operation.
"""
from __future__ import annotations

import copy
import math
from collections import Counter

from shapely.geometry import GeometryCollection
from shapely.ops import unary_union

from dwg_semantic.core.primitives import encode_polygon as footprint, polygon_parts as parts
from dwg_semantic.recognition.plan_geometry import shape_of


CATEGORIES={'column','structural_wall','architectural_wall','curtain','curtain_accessory'}


def preserves_owner_sources(proof):
    return bool(proof.get('partition_source_coverage') or any(p.get('preserve_owner_source_bindings')
        for p in (proof.get('material_partition_evidence')or{}).get('owners',[])))


def _binding_choices(rows,config):
    choices=config.get('preserve_owner_source_bindings',[])
    if not isinstance(choices,list):
        raise ValueError('preserve_owner_source_bindings must list explicit owner/candidate pairs')
    ids={row['id']for row in rows};result={}
    for choice in choices:
        if (not isinstance(choice,dict) or set(choice)!={'owner_component_id','candidate_id','reason'}
                or not isinstance(choice['reason'],str) or not choice['reason'].strip()):
            raise ValueError('Source-binding pairs require exact owner/candidate IDs and a nonempty reason')
        pair=(choice['owner_component_id'],choice['candidate_id'])
        if any(not isinstance(key,str) or key not in ids for key in pair) or pair[0]==pair[1] or pair in result:
            raise ValueError('Source-binding pairs must identify distinct, available candidates exactly once')
        result[pair]=choice['reason']
    return result


def _check_binding_coverage(rows,choices):
    applied={(p['owner_component_id'],p['source_candidate_id'])for row in rows
             for p in row.get('partition_source_coverage',[])}
    if not set(choices)<=applied:
        raise ValueError('Source-binding pair has no actual prior-owner intersection in the same Z interval')


def _partition_one_interval(rows, config):
    if config is None or (isinstance(config,dict) and config.get('enabled') is False):
        return rows, None, []
    original=copy.deepcopy(rows)
    try:
        order=config['priority_categories']
        if (config.get('enabled') is not True or not isinstance(order,list) or not order
                or len(set(order))!=len(order) or not set(order)<=CATEGORIES
                or not {row['category']for row in rows}<=set(order)
                or not isinstance(config.get('reason'),str) or not config['reason'].strip()):
            raise ValueError('Explicit category priority and a nonempty source/job reason are required')
        if len({row['source_id']for row in rows})>1:
            raise ValueError('Material partition cannot silently combine independent drawing sources')
        if len({(row['base_z_mm'],row['height_mm'])for row in rows})>1:
            raise ValueError('Different vertical material intervals need separate reviewed partitions')
        binding_pairs={(r['owner_component_id'],r['candidate_id']):r['reason']
                       for r in config.get('preserve_owner_source_bindings',[])}
        additive=config.get('additive_scope')
        protected=set(additive['protected_candidate_ids']) if additive else set()
        relations={(r['protected_candidate_id'],r['added_candidate_id']):r['reason']
                   for r in additive['relations']} if additive else {}
        occupied=GeometryCollection();result=[];ledger=[];additive_coverage=[]
        for row in sorted(original,key=lambda r:(r['id'] not in protected,order.index(r['category']),r['id'])):
            source_shape=shape_of(row)
            remaining=source_shape.difference(occupied)
            owners=[]
            for owner in result:
                intersection=shape_of(owner).intersection(source_shape)
                overlap=intersection.area
                if overlap<=0:
                    continue
                owners.append({'component_id':owner['id'],'overlap_area_mm2':overlap})
                pair=(owner['id'],row['id'])
                if additive and owner['id'] in protected:
                    if row['id'] in protected:
                        raise ValueError('Protected candidates already overlap; use a full intent revision')
                    if pair not in relations:
                        raise ValueError('Additive intersection requires an explicit protected/added material relation: '+str(pair))
                    # Coverage is an audit of the new candidate, never an edit
                    # to the original owner's provenance or primary sources.
                    additive_coverage.append({'owner_component_id':owner['id'],'source_candidate_id':row['id'],
                        'source_entity_ids':copy.deepcopy(row['source_entity_ids']),
                        'reference_source_entity_ids':copy.deepcopy(row.get('reference_source_entity_ids',[])),
                        'original_footprint':copy.deepcopy(row['footprint']),
                        'overlap_footprints':[footprint(p)for p in sorted(parts(intersection),key=lambda p:p.normalize().wkb_hex)],
                        'base_z_mm':row['base_z_mm'],'height_mm':row['height_mm'],'reason':relations[pair]})
                    owners[-1]['preserve_owner_source_bindings']=True
                    continue
                if pair in binding_pairs:
                    coverage={field:copy.deepcopy(row[field])for field in
                        ('source_id','source_entity_ids','source_handles','source_layers','source_provenance')if field in row}
                    coverage.update(owner_component_id=owner['id'],source_candidate_id=row['id'],
                        reference_source_entity_ids=copy.deepcopy(row.get('reference_source_entity_ids',[])),
                        original_footprint=copy.deepcopy(row['footprint']),base_z_mm=row['base_z_mm'],height_mm=row['height_mm'],
                        overlap_footprints=[footprint(p)for p in sorted(parts(intersection),key=lambda p:p.normalize().wkb_hex)],
                        reason=binding_pairs[pair])
                    owner.setdefault('partition_source_coverage',[]).append(coverage)
                    owner.setdefault('partition_covered_candidate_ids',[]).append(row['id'])
                    owners[-1]['preserve_owner_source_bindings']=True
                    continue
                physical_prior=set(owner['source_entity_ids'])-set(owner.get('reference_source_entity_ids',[]))
                # The other source supported the same physical material. Keep
                # that coverage relationship without changing the owner's Tag.
                for field in ('source_entity_ids','source_handles','source_layers'):
                    owner[field]=sorted(set(owner.get(field,[]))|set(row.get(field,[])))
                # Reference evidence stays evidence after ownership changes.
                refs=set(owner.get('reference_source_entity_ids',[]))|set(row.get('reference_source_entity_ids',[]))
                physical=physical_prior|(set(row['source_entity_ids'])-set(row.get('reference_source_entity_ids',[])))
                owner['reference_source_entity_ids']=sorted(refs-physical)
                provenance={p['entity_id']:p for p in owner.get('source_provenance',[])}
                for trace in row.get('source_provenance',[]):provenance.setdefault(trace['entity_id'],trace)
                owner['source_provenance']=[provenance[key]for key in sorted(provenance)]
                owner.setdefault('partition_covered_candidate_ids',[]).append(row['id'])
            pieces=sorted(parts(remaining),key=lambda p:p.normalize().wkb_hex)
            removed=source_shape.area-remaining.area
            changed=bool(owners) or len(pieces)!=1
            for number,piece in enumerate(pieces):
                item=copy.deepcopy(row)
                if changed:
                    item['id']=row['id']+'/partition/'+str(number)
                    item['host_lineage_ids']=sorted(set(row.get('host_lineage_ids',[]))|{row['id']})
                    item['footprint']=footprint(piece)
                    item['material_partition_evidence']={'source_candidate_id':row['id'],
                        'original_footprint':row['footprint'],'removed_overlap_area_mm2':removed,
                        'owners':copy.deepcopy(owners),'operation':'subtract_prior_source_material_only'}
                result.append(item)
            if owners:
                ledger.append({'candidate_id':row['id'],'original_footprint':row['footprint'],
                    'remaining_footprints':[footprint(p)for p in pieces],
                    'removed_overlap_area_mm2':removed,'retained_component_ids':[row['id']+'/partition/'+str(n)
                        if changed else row['id']for n in range(len(pieces))],
                    'owners':owners})
            occupied=unary_union([occupied,source_shape])
        actual=unary_union([shape_of(row)for row in result])
        difference=actual.symmetric_difference(occupied).area
        if difference>1e-4:
            raise ValueError('Material ownership changed the actual source union')
        audit={'enabled':True,'operation':'source_material_priority_partition',
            'priority_categories':list(order),'reason':config['reason'],
            'original_union_area_mm2':occupied.area,'final_union_area_mm2':actual.area,
            'union_symmetric_difference_mm2':difference,'changes':ledger,
            'input_count':len(rows),'output_count':len(result),
            'category_counts':dict(Counter(row['category']for row in result))}
        if additive:audit.update(additive_coverage=additive_coverage,protected_candidate_ids=sorted(protected))
        return result,audit,[]
    except (KeyError,TypeError,ValueError,AttributeError) as error:
        return rows,None,[{'code':'source_material_partition_invalid','detail':str(error)}]


def partition_materials(rows, config):
    """Partition only material that shares a physical vertical interval.

    Touching or disjoint Z ranges never subtract from each other. Different
    overlapping Z ranges may coexist when their XY interiors are disjoint;
    actual mixed-height volume overlaps still require reviewed Z partitions.
    """
    if config is None or isinstance(config,dict) and config.get('enabled') is False:
        return rows,None,[]
    try:
        if not isinstance(config,dict):
            raise ValueError('Material partition requires an explicit configuration')
        bindings=_binding_choices(rows,config)
        additive=config.get('additive_scope')
        if additive is not None:
            protected,added=additive['protected_candidate_ids'],additive['added_candidate_ids']
            if (any(not isinstance(v,list) or len(v)!=len(set(v)) or any(not isinstance(k,str) or not k for k in v)
                    for v in (protected,added)) or set(protected)&set(added)
                    or set(protected)|set(added)!={r['id']for r in rows}):
                raise ValueError('Additive candidates must be exact, disjoint and exhaustive')
            seen=set()
            for relation in additive['relations']:
                pair=(relation['protected_candidate_id'],relation['added_candidate_id'])
                if (pair[0] not in protected or pair[1] not in added or pair in seen
                        or not isinstance(relation['reason'],str) or not relation['reason'].strip()):
                    raise ValueError('Invalid additive material relation')
                seen.add(pair)
            if bindings:raise ValueError('Additive scope cannot also change old source-binding pair policy')
        sections={}
        for row in rows:
            base,height=row['base_z_mm'],row['height_mm']
            if (any(isinstance(v,bool)or not isinstance(v,(int,float))or not math.isfinite(v)
                    for v in (base,height))or height<=0 or not math.isfinite(base+height)):
                raise ValueError('Material intervals require finite base and positive height')
            sections.setdefault((base,base+height),[]).append(row)
        if len(sections)<=1:
            result,audit,issues=_partition_one_interval(rows,config)
            if not issues:_check_binding_coverage(result,bindings)
            return result,audit,issues
        if len({row['source_id']for row in rows})>1:
            raise ValueError('Material partition cannot silently combine independent drawing sources')
        keys=sorted(sections)
        shapes={key:unary_union([shape_of(r)for r in sections[key]])for key in keys}
        for i,first in enumerate(keys):
            for second in keys[i+1:]:
                if (min(first[1],second[1])>max(first[0],second[0])
                        and shapes[first].intersection(shapes[second]).area>0):
                    raise ValueError('Overlapping different vertical material intervals need separate reviewed Z partitions')
        result=[];audits=[]
        for key in keys:
            prepared,audit,issues=_partition_one_interval(sections[key],config)
            if issues:return rows,None,issues
            result.extend(prepared)
            audits.append({'base_z_mm':key[0],'top_z_mm':key[1],**audit})
        _check_binding_coverage(result,bindings)
        before=unary_union(list(shapes.values()))
        after=unary_union([shape_of(r)for r in result])
        original_volume=sum(shapes[k].area*(k[1]-k[0])for k in keys)
        final_volume=sum(a['final_union_area_mm2']*(a['top_z_mm']-a['base_z_mm'])for a in audits)
        audit={'enabled':True,'operation':'source_material_priority_partition',
            'priority_categories':list(config['priority_categories']),'reason':config['reason'],
            'vertical_policy':'separate_disjoint_volumes_no_cross_interval_subtraction',
            'vertical_sections':audits,'original_union_area_mm2':before.area,
            'final_union_area_mm2':after.area,'union_symmetric_difference_mm2':before.symmetric_difference(after).area,
            'original_union_volume_mm3':original_volume,'final_union_volume_mm3':final_volume,
            'changes':[dict(change,base_z_mm=a['base_z_mm'],top_z_mm=a['top_z_mm'])for a in audits for change in a['changes']],
            'input_count':len(rows),'output_count':len(result),
            'category_counts':dict(Counter(r['category']for r in result))}
        if additive:audit.update(additive_coverage=[r for a in audits for r in a.get('additive_coverage',[])],
                                 protected_candidate_ids=list(additive['protected_candidate_ids']))
        return result,audit,[]
    except (KeyError,TypeError,ValueError,AttributeError)as error:
        return rows,None,[{'code':'source_material_partition_invalid','detail':str(error)}]

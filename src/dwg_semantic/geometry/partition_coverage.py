"""Verify material coverage against the recognized constructors."""
from __future__ import annotations

from shapely.ops import unary_union

from dwg_semantic.core.primitives import encode_polygon as footprint, polygon_parts as parts
from dwg_semantic.recognition.plan_geometry import shape_of


def verified_source_coverage(document,payload,decisions,classification):
    """Replay selected constructors; only actual owner intersections cover sources."""
    from collections import defaultdict
    covered=defaultdict(list)
    try:
        observed=[(row,proof)for row in payload.get('groups',[])for proof in row.get('partition_source_coverage',[])]
        additive=(payload.get('source_material_partition_audit')or{}).get('additive_coverage',[])
        by_id={r['id']:r for r in payload.get('groups',[])}
        observed.extend((by_id[p['owner_component_id']],p)for p in additive)
        if not observed:return covered,[]
        from dwg_semantic.geometry.recognized_model import recognized_records
        scope={key for row,proof in observed for key in [*row['source_entity_ids'],*proof['source_entity_ids']]}
        tags={(r['source_id'],r['source_layer']):r['tag']for r in payload.get('tag_mapping',[])}
        audit={}
        replay_decisions=decisions
        if additive:
            # Independent source coverage replays the same actual-roof seed as
            # the producer; final derived heights do not define original input
            # candidates. This is validation, not another primary assembly.
            from dwg_semantic.geometry.slabs.roof_height import roof_height_seed
            replay_decisions=roof_height_seed(document,decisions)
        materials,_,_,issues=recognized_records(document,classification or {},replay_decisions,tags,
                                           source_scope=None if additive else scope,opening_scope=set(),partition_audit=audit)
        if additive and issues:raise ValueError('Partition source constructors are blocked: '+str(issues))
        expected={row['id']:row for row in materials}
        for row,proof in observed:
            owner=proof['owner_component_id']
            evidence=audit.get('additive_coverage',[]) if proof in additive else expected.get(owner,{}).get('partition_source_coverage',[])
            if row['id']!=owner or proof not in evidence:
                raise ValueError('Partition coverage differs from the current source constructors and explicit pair decision')
            overlap=unary_union([shape_of(p)for p in proof['overlap_footprints']])
            actual=shape_of(row).intersection(shape_of(proof['original_footprint']))
            if (not overlap.is_valid or overlap.area<=0 or actual.symmetric_difference(overlap).area>1e-4
                    or row['base_z_mm']>proof['base_z_mm']+1e-6
                    or row['base_z_mm']+row['height_mm']<proof['base_z_mm']+proof['height_mm']-1e-6):
                raise ValueError('Partition coverage is absent from the actual owner material or its vertical interval')
            for key in set(proof['source_entity_ids'])-set(proof['reference_source_entity_ids']):
                covered[key].extend({'component_id':owner,'footprint':footprint(p)}for p in parts(actual))
        return covered,[]
    except (KeyError,TypeError,ValueError,AttributeError)as error:
        return defaultdict(list),[{'code':'invalid_partition_source_coverage','detail':str(error)}]

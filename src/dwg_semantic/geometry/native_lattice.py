"""Review-time preparation on the native writer's existing world lattice.

Only post-boolean building material is conditioned. Slab/source opening
boundaries are never passed here. Every changed profile is recorded before
preview; the writer retains its original six-decimal serialization policy.
"""
from shapely import set_precision
from shapely.geometry import Polygon

from dwg_semantic.core.primitives import encode_polygon as footprint

GRID_MM=1e-6
METHOD='reviewed_native_six_decimal_lattice_remove_collapsed_boolean_edges'


def material_lattice_polygon(original):
    """The same explicit material-only preparation for initial and delta paths."""
    prepared=set_precision(original,GRID_MM)
    if (prepared.geom_type!='Polygon' or prepared.is_empty or not prepared.is_valid
            or original.symmetric_difference(prepared).area>max(.01,original.length*GRID_MM)
            or len(original.interiors)!=len(prepared.interiors)):
        raise ValueError('原生材料格點準備無法保持材料拓撲；不得吞孔或捨棄實材。')
    return prepared


def sync_material_lattice(old_shape,new_shape,proofs):
    """Honor reviewed material normalization before inferring preserved voids."""
    records=[p['native_lattice_preparation'] for p in proofs if p.get('native_lattice_preparation')]
    if not records:return old_shape,new_shape,None
    sources={key for p in proofs for key in p.get('source_entity_ids',[])}
    for record in records:
        if record.get('grid_mm')!=GRID_MM or record.get('method')!=METHOD:
            raise ValueError('不支援或衝突的既有材料格點契約。')
        if not record.get('source_entity_ids') or not set(record['source_entity_ids'])<=sources:
            raise ValueError('既有材料格點收據失去相同來源綁定。')
        before=Polygon(record['before_footprint']['outer'],record['before_footprint'].get('holes',[]))
        after=Polygon(record['after_footprint']['outer'],record['after_footprint'].get('holes',[]))
        if not material_lattice_polygon(before).equals(after):
            raise ValueError('既有材料格點收據不符合可重算的原始輪廓。')
    def prepare(shape):
        from shapely.ops import unary_union
        from dwg_semantic.core.primitives import polygon_parts as parts
        return unary_union([material_lattice_polygon(p)for p in parts(shape)])
    prior,current=prepare(old_shape),prepare(new_shape)
    return prior,current,{'grid_mm':GRID_MM,'method':METHOD,
        'previous_raw':footprint(old_shape) if old_shape.geom_type=='Polygon' else None,
        'current_raw':footprint(new_shape) if new_shape.geom_type=='Polygon' else None,
        'previous_difference_mm2':prior.symmetric_difference(old_shape).area,
        'current_difference_mm2':current.symmetric_difference(new_shape).area}


def prepare_material_lattice(payload):
    audit=[]
    for group in payload['groups']:
        if group.get('category')=='slab' or group.get('mode')!='solid_extrusion':
            continue
        original=Polygon(group['outer'],group.get('holes',[]))
        prepared=set_precision(original,GRID_MM)
        before_vertices=len(original.exterior.coords)+sum(len(r.coords)for r in original.interiors)
        after_vertices=(len(prepared.exterior.coords)+sum(len(r.coords)for r in prepared.interiors)
                        if prepared.geom_type=='Polygon' and not prepared.is_empty else 0)
        difference=original.symmetric_difference(prepared).area
        if not difference and before_vertices==after_vertices:
            continue
        try:material_lattice_polygon(original)
        except ValueError:
            payload['blockers'].append({'code':'native_lattice_material_topology_requires_review',
                'component_id':group['id'],'symmetric_difference_mm2':difference})
            continue
        record={'component_id':group['id'],'source_entity_ids':group['source_entity_ids'],
                'grid_mm':GRID_MM,'before_footprint':footprint(original),
                'after_footprint':footprint(prepared),'symmetric_difference_mm2':difference,
                'boundary_hausdorff_mm':original.hausdorff_distance(prepared),
                'before_vertex_count':before_vertices,'after_vertex_count':after_vertices,
                'method':METHOD}
        group.update(footprint(prepared),area_mm2=prepared.area,
                     native_lattice_preparation=record)
        audit.append(record)
    payload['native_lattice_preparation_audit']=audit

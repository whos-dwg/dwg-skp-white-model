"""Validate slab rows in the SketchUp write contract."""
from __future__ import annotations

from dwg_semantic.core.primitives import json_sha256 as _digest
from dwg_semantic.geometry.mesh_union import topology
from dwg_semantic.sync.slab_sync import fail, triangles


def validate_slab_rows(plan):
    """Revalidate complete material cells, shell and thickness before dispatch."""
    from dwg_semantic.geometry.mesh_union import boundaries
    from dwg_semantic.geometry.slabs.whole_slab_qa import verify_saved_whole
    for row in plan.get('create',[]):
        if row['category']!='slab':continue
        g=row['provenance']
        if plan.get('action')!='synchronize_model'or plan.get('slab_sync_version')!='1.0':fail('樓板只能透過整模來源差異計畫更新。')
        recipe = g["evidence"]["construction_recipe"]
        intervals, faces = boundaries(g["construction_cells"], shared_xy=recipe.get("boundary_control") == "top")
        volume=sum(r['geometry'].area*(r['top_z_mm']-r['base_z_mm'])for r in intervals)
        if _digest(faces)!=_digest(g['faces'])or abs(volume-row['mesh']['expected_volume_mm3'])>max(1,volume*1e-8):fail('樓板材料 recipe 與邊界／材積不一致。')
        topo=topology(g['faces'])
        if not topo['all_closed']or topo['shell_count']!=1:fail('樓板不是單一閉合材料殼。')
        if not verify_saved_whole(g,triangles(row))['all_pass']:fail('樓板網格的孔洞、降板或名義等厚驗證失敗。')

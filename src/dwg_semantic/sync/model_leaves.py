"""Recover and compare native model leaves."""
from __future__ import annotations

from shapely.geometry import GeometryCollection, Polygon
from shapely.ops import polygonize, polygonize_full, unary_union

from dwg_semantic.core.primitives import source_plane
from dwg_semantic.geometry.geometry_support import (
    area_tolerance,
    positive_material,
    volume_tolerance,
)
from dwg_semantic.native.live_coordinates import _payload_polygon
from dwg_semantic.native.live_snapshot import _actual_footprint, _provenance
from dwg_semantic.recognition.plan_geometry import hatch_profiles, shape_of
from dwg_semantic.sync.selection_regions import _entity_lines
from dwg_semantic.sync.sync_observation import SourceGeometrySyncError, _fail


def _profile(entries, *, require_complete_for=()):
    """Existing normalized curve topology; never a bounding-box footprint."""
    if not entries:return GeometryCollection(),None
    planes=[source_plane(e) for e in entries]
    if any(p['nonplanar'] or p['plane_z_mm'] is None for p in planes):_fail('整模來源有非共面構件，不能投影猜測。')
    zs={round(p['plane_z_mm'],6) for p in planes}
    if len(zs)!=1:_fail('同一來源構件跨不同 Z 平面；需要明確的構件分層。')
    lines=[];hatches=[];changed_lines={}
    for e in entries:
        if e.get('unsupported'):_fail('構件包含不支援的 CAD 幾何。')
        source_lines = _entity_lines(e)
        lines.extend(source_lines)
        if e.get('entity_id') in require_complete_for:
            changed_lines[e['entity_id']] = source_lines
        if e.get('type')=='HATCH':
            profiles,issues=hatch_profiles(e)
            if issues:_fail('HATCH 來源邊界不完整。')
            hatches.extend(shape_of(p) for p in profiles)
    if lines and changed_lines:
        polygons, cuts, dangles, invalid = polygonize_full(unary_union(lines))
        remaining = unary_union([cuts, dangles, invalid])
        if not remaining.is_empty:
            unused = [key for key, source_lines in changed_lines.items()
                      if any(line.intersection(remaining).length > 1e-6 for line in source_lines)]
            if unused:
                raise SourceGeometrySyncError('線段未完整形成封閉材料輪廓。', unused)
        faces = list(polygons.geoms)
    else:
        faces=list(polygonize(unary_union(lines))) if lines else []
    rings=[Polygon(p.exterior) for p in faces]
    material=[face for face,ring in zip(faces,rings)if sum(other.area>ring.area+area_tolerance(other,ring) and other.covers(ring)for other in rings)%2==0]
    result=unary_union(material+hatches)
    if not positive_material(result):_fail('來源構件未形成可靠的封閉材料輪廓；不能以外接框補建。')
    return result,next(iter(zs))


def _tag(layer,snapshot):
    choices={m['tag']for m in snapshot['root'].get('tag_mapping',[])or[]if m.get('source_layer')==layer}
    if len(choices)>1:_fail('來源圖層有多個 Tag 對照：'+layer)
    if choices:return next(iter(choices))
    if layer.casefold() in ('0','layer0','untagged'):_fail('保留圖層名稱缺少可逆 Tag 對照。')
    return layer


def _parent(category,snapshot,preferred=None):
    if preferred is not None:
        from dwg_semantic.geometry.component_assembly import saved_parent
        try:parent=saved_parent(preferred,snapshot)
        except (TypeError,ValueError)as error:_fail(str(error))
        if parent:
            if preferred['category']!=category:_fail('組織總成不能在同步時改變成員分類。')
            return parent
    found=[r['entity_id']for r in snapshot.get('containers',[])if r['name']==category]
    if len(found)>1:_fail('分類容器不唯一：'+category)
    return found[0] if found else 'new-category:'+category


def _equal(row,candidate,*,metadata=True):
    if metadata and (_provenance(row).get('source_material_family_id') or candidate.get('provenance',{}).get('source_material_family_id')):
        from dwg_semantic.geometry.material_catalog import semantic_equal
        if not semantic_equal(row,candidate):return False
    actual,desired=_actual_footprint(row),_payload_polygon(candidate['footprint'])
    return (row['category']==candidate['category'] and row['tag']==candidate['tag'] and
        abs(row['base_z_mm']-candidate['base_z_mm'])<.000001 and
        abs(row['height_mm']-candidate['height_mm'])<.000001 and
        actual.symmetric_difference(desired).area<=area_tolerance(actual,desired) and
        row.get('manifold') is True and row.get('volume_mm3') is not None and
        abs(row['volume_mm3']-candidate['mesh']['expected_volume_mm3'])<=volume_tolerance(candidate['mesh']['expected_volume_mm3'],desired.area,relative=1e-7))

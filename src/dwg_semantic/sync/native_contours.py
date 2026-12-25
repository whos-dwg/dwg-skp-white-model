"""Read native CAD coordinates and contours."""
from __future__ import annotations

import math

from shapely.geometry import LineString, Polygon

from dwg_semantic.intake.cad_selection import _fail, _finite


def _native_xy(obj, scale):
    """Validate one native linear object before using any of its XY data."""
    g=obj.get('geometry') or {}
    normal=g.get('Normal')
    if not isinstance(normal,list) or len(normal)!=3 or any(abs(_finite(v)-n)>1e-12 for v,n in zip(normal,(0,0,1))):
        _fail('牆系來源缺少正 Z 原生法向。')
    if _finite(g.get('Thickness'))!=0:_fail('牆系來源含未支援的實際厚度。')
    if obj.get('object_type')=='AcDbPolyline':
        if _finite(g.get('ConstantWidth'))!=0:_fail('牆系輪廓多段線不得帶寬度。')
        values=g.get('Coordinates')
        if not isinstance(values,list) or len(values)<4 or len(values)%2:_fail('牆系頂點不完整。')
        points=[[_finite(values[i])*scale,_finite(values[i+1])*scale]for i in range(0,len(values),2)]
        z=_finite(g.get('Elevation'))*scale
        measured=LineString(points).length
        if g.get('Closed') is True:measured+=math.dist(points[-1],points[0])
        if any(abs(_finite(v))>1e-12 for v in g.get('Bulges',[])):_fail('牆系含未支援弧段。')
    elif obj.get('object_type')=='AcDbLine':
        native=[g.get('StartPoint'),g.get('EndPoint')]
        if any(not isinstance(p,list) or len(p)!=3 for p in native):_fail('原生牆線端點不完整。')
        xyz=[[_finite(v)*scale for v in p]for p in native]
        if abs(xyz[0][2]-xyz[1][2])>1e-6:_fail('牆線非共面，不能投影成牆界。')
        points=[p[:2]for p in xyz];z=xyz[0][2];measured=math.dist(*xyz)
    else:_fail('牆界只接受可核對的原生直線或2D多段線。')
    if abs(measured-_finite(g.get('Length'))*scale)>max(1e-5,measured*1e-10):
        _fail('牆線原生周長與頂點不符，可能含曲線或截斷。')
    bounds=LineString(points).bounds
    box=obj.get('bounding_box') or {}
    lo,hi=box.get('minimum'),box.get('maximum')
    if box.get('coordinate_system')!='WCS' or not isinstance(lo,list) or not isinstance(hi,list) or len(lo)!=3 or len(hi)!=3:
        _fail('牆系缺少完整 WCS 範圍。')
    expected=[*bounds[:2],z,*bounds[2:],z]
    if max(abs(_finite(a)*scale-b)for a,b in zip([*lo,*hi],expected))>1e-5:_fail('牆系 OCS／WCS 範圍不一致。')
    return points,z


def _native_polygon(obj,scale):
    points,z=_native_xy(obj,scale)
    g=obj['geometry']
    if obj['object_type']!='AcDbPolyline' or (g.get('Closed')is not True and points[0]!=points[-1]):
        _fail('材料界必須原生閉合，或原生頂點首尾完全相同；不能補缺線。')
    p=Polygon(points)
    from dwg_semantic.geometry.geometry_support import positive_material
    if not positive_material(p):_fail('牆系材料輪廓空白或自交。')
    if abs(p.area-_finite(g.get('Area'))*scale**2)>max(1e-4,p.area*1e-10):_fail('原生面積與直線輪廓不符。')
    return p,z

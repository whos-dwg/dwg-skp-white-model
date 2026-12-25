"""Measure planar coverage of recognized CAD source boundaries."""


def _source_boundary_coverage(entity,override,approved,coverage,coverage_signatures=None):
    from dwg_semantic.recognition.source_footprints import _linework
    from dwg_semantic.recognition.plan_geometry import shape_of
    from dwg_semantic.core.pure_preparation import prepared
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    if isinstance(override,dict):
        adopted=shape_of(override)
        lines=[LineString(ring.coords)for ring in [adopted.exterior,*adopted.interiors]]
    elif override is None and approved:
        adopted=unary_union([shape_of(row)for row in approved])
        lines=[LineString(ring.coords)for polygon in getattr(adopted,'geoms',[adopted])
               for ring in [polygon.exterior,*polygon.interiors]]
    else:
        lines=_linework(entity)
    total=sum(line.length for line in lines)
    material=prepared('source_material_coverage_union',coverage if coverage_signatures is None else coverage_signatures,
        lambda:unary_union([shape_of(row)for row in coverage]).buffer(.01))
    unsupported=sum(line.difference(material).length for line in lines)if total>.00001 else 0
    return {'source_length_mm':total,'uncovered_length_mm':unsupported,'plan_boundary_tolerance_mm':.01}

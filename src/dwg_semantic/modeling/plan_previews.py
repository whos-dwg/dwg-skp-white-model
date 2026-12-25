"""Headless plan and depth-buffered white-model previews."""
from pathlib import Path

from shapely.geometry import Polygon
from shapely.geometry.polygon import orient
from shapely.ops import triangulate, unary_union

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256, polygon_parts
from dwg_semantic.core.workflow_io import _read, _write_bytes_if_changed
from dwg_semantic.geometry.mesh_audit import _extrusion
from dwg_semantic.geometry.mesh_union import shape
from dwg_semantic.geometry.slabs.slab_audit_geometry import _slab_role
from dwg_semantic.modeling.plan_plot import render_plan
from dwg_semantic.modeling.slab_proposal import prepare_proposal, read_preview_inputs
from dwg_semantic.recognition.plan_geometry import SourceIndex
from dwg_semantic.recognition.recognition_settings import DEFAULTS


def _face_triangles(outer, holes):
    """Triangulate in the face plane, retaining concavities, cuts and face winding."""
    import numpy as np

    origin = np.asarray(outer[0], dtype=float)
    ring = np.asarray(outer) - origin
    normal = np.cross(ring, np.roll(ring, -1, axis=0)).sum(axis=0)
    norm = np.linalg.norm(normal)
    if norm == 0:
        return
    u = next(edge for edge in ring[1:] if np.linalg.norm(edge) > 0)
    u = u / np.linalg.norm(u)
    v = np.cross(normal / norm, u)

    def project(points):
        return [((p - origin) @ u, (p - origin) @ v) for p in points]

    polygon = Polygon(project(outer), [project(hole) for hole in holes])
    for triangle in triangulate(polygon):
        for part in polygon_parts(triangle.intersection(polygon)):
            a, *rest = list(orient(part).exterior.coords)[:-1]
            for b, c in zip(rest, rest[1:]):
                yield [(origin + x * u + y * v).tolist() for x, y in (a, b, c)]


def _render_white(path, groups, hide_overhead):
    from dwg_semantic.modeling.modeling import _depth_raster, _isometric_triangles, _rgba_png

    mesh = []
    for group in groups:
        if group.get("category") == "slab" and hide_overhead and (
                _slab_role(group) == "overhead_slab" or group.get("host_slab_role") == "overhead_slab"):
            continue
        if group.get("mode") == "boundary_mesh":
            faces = [(face["outer"], face.get("holes", [])) for face in group["faces"]]
        elif group.get("mode") == "solid_extrusion":
            faces = _extrusion(group)
        else:
            continue
        mesh.append({"id": group["id"], "triangles": [triangle for outer, holes in faces
                                                       for triangle in _face_triangles(outer, holes)]})
    if not any(row["triangles"] for row in mesh):
        raise WorkflowError("目前的建模方案沒有可顯示的實體。請確認 review 的組裝結果和上方板顯示設定。")
    records, _ = _isometric_triangles(mesh)
    if not records:
        raise WorkflowError("目前的建模方案未產生可見的 3D 面。")
    width, height = 1600, 1150
    points = [point for row in records for point in row["points"]]
    x1, y1 = (min(point[i] for point in points) for i in (0, 1))
    x2, y2 = (max(point[i] for point in points) for i in (0, 1))
    scale = min((width - 120) / max(x2 - x1, 1), (height - 120) / max(y2 - y1, 1))
    for row in records:
        row["points"] = [(width / 2 + (x - (x1 + x2) / 2) * scale,
                          height / 2 + (y - (y1 + y2) / 2) * scale) for x, y in row["points"]]
    rgba = _depth_raster(records, width, height)
    rgba[rgba[:, :, 3] == 0] = [247, 248, 250, 255]
    _write_bytes_if_changed(path, _rgba_png(rgba))
    return len(mesh)


def current_preview_plan(job, document, classification, decisions):
    path = job / "model.plan.json"
    if not path.is_file():
        return {}
    plan = _read(path)
    if any(plan.get(key) != json_sha256(inputs) for key, inputs in (
            ("document_digest", document), ("classification_digest", classification), ("decisions_digest", decisions))):
        return {}
    return plan


def render_preview_job(job, output, *, white_3d=False, hide_overhead=False):
    job, output = Path(job).resolve(), Path(output).resolve()
    document, classification, decisions, rules = read_preview_inputs(job)
    plan = current_preview_plan(job, document, classification, decisions)
    if white_3d and not plan.get("groups"):
        raise WorkflowError("3D 預覽需要與來源及決策相符的 model.plan.json。請先執行 review。")
    automatic = classification.get("automatic_plan") or {}
    precision = automatic.get("settings", {}).get("precision_mm", DEFAULTS["precision_mm"])
    index = SourceIndex(document, precision=precision)
    proposal = prepare_proposal(document, classification, decisions, rules, index=index)
    slabs = proposal["slabs"]
    holes = {row["id"]: row for slab in slabs for row in slab["penetrations"]}
    drops = {row["id"]: row for slab in slabs for row in slab["drop_zones"]}
    configured_drops = [shape(zone["footprint"]) for system in (decisions.get("slabs") or {}).get("systems", [])
                        for zone in system.get("zones", []) if zone.get("footprint")]
    configured_holes = [shape(row["footprint"]) for system in (decisions.get("slabs") or {}).get("systems", [])
                        for row in system.get("openings", []) if row.get("footprint")]
    openings = [shape(row["clearance_footprint"]) for row in
                [*plan.get("opening_audit", []), *plan.get("selection_opening_audit", []), *automatic.get("door_assemblies", [])]
                if row.get("clearance_footprint")]
    from dwg_semantic.recognition.mixed_roles import CODE
    conflicts = [*automatic.get("layer_conflict_requests", []),
                 *(row for row in classification.get("audits", {}).get("source_profile_review_requests", [])
                   if row["code"] == CODE)]
    conflict_ids = {key for row in conflicts for key in row["source_entity_ids"]}
    slab_shapes = [shape(row["footprint"]) for row in slabs]
    hole_shapes = [(row, shape(row["footprint"])) for row in holes.values()]
    bounds = unary_union(slab_shapes).bounds
    label_margin = max(bounds[2] - bounds[0], bounds[3] - bounds[1]) * .012 if slabs else 0
    labels, inside_labels = [], []
    for row, polygon in hole_shapes:
        inset = polygon.buffer(-label_margin)
        if inset.is_empty:
            labels.append((row["id"], polygon.representative_point()))
        else:
            inside_labels.append((row["id"], inset.representative_point()))
    layers = [
        ("Proposed slab", [polygon for row, polygon in zip(slabs, slab_shapes) if row["origin"] == "traced"],
         "#2863a1", "none", "--"),
        ("Active slab", [polygon for row, polygon in zip(slabs, slab_shapes) if row["origin"] == "decision"],
         "#183e6b", "none", "-"),
        ("Penetration review", [polygon for row, polygon in hole_shapes if not row["locator_only"]],
         "#ad2e48", "#ad2e481f", "--"),
        ("Boundary to confirm", [polygon for row, polygon in hole_shapes if row["locator_only"]],
         "#ad2e48", "none", ":"),
        ("Declared slab cut", configured_holes, "#822239", "none", "-"),
        ("Drop zone", [shape(row["footprint"]) for row in drops.values() if row.get("footprint")] + configured_drops,
         "#b47113", "#da9c2730", "-"),
        ("Hosted opening", openings, "#18856b", "#18856b28", "-"),
        ("Mixed role", [line for key in sorted(conflict_ids) for line in index.lines_by_id.get(key, [])],
         "#7140a2", "none", "-"),
    ]
    plan_path = output / "preview-plan-overlay.png"
    render_plan(plan_path, index, layers, title="Slab and opening review | mm",
                labels=labels, inside_labels=inside_labels,
                markers=[(row["position_mm"], "#b47113") for row in drops.values() if row["locator_only"]])
    files = {"plan_overlay": str(plan_path)}
    result = {"schema": "dwg-job-preview-v1", "status": "rendered", "files": files,
              "candidate_counts": proposal["counts"], "source_sha256": proposal["source_sha256"],
              "approval_granted": False}
    if white_3d:
        white_path = output / "preview-3d-white.png"
        result["group_count"] = _render_white(white_path, plan["groups"], hide_overhead)
        files["white_model"] = str(white_path)
        result["overhead_hidden"] = hide_overhead
    return result

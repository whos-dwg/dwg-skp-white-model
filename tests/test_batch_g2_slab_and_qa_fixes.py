from copy import deepcopy
import os

import pytest
from shapely.geometry import Polygon
from shapely.ops import triangulate

from dwg_semantic.core.primitives import polygon_parts
from dwg_semantic.geometry.mesh_union import section_from_triangles, shape, topology
from dwg_semantic.modeling import prepare_model, write_model
from dwg_semantic.modeling.prepared import validate_prepared_building_base
from dwg_semantic.pipeline import (
    _read, _write, approve_job, digest_file, review_job,
)
from dwg_semantic.slab_modeling import prepare_slabs
from dwg_semantic.slab_workflow import attach_slab_job
from dwg_semantic.whole_slab_qa import verify_saved_whole
from test_slab_modeling import decisions, document, footprint, system, zone


def source_line(identity, start, end, layer="Plan"):
    return {"entity_id": identity, "handle": identity, "type": "LINE", "owner_block": "*Model_Space",
            "layer": layer, "start": dict(zip(("x", "y", "z"), start)),
            "end": dict(zip(("x", "y", "z"), end))}


def source_ring(identity, polygon):
    return {"entity_id": identity, "handle": identity, "type": "LWPOLYLINE", "owner_block": "*Model_Space",
            "layer": "Plan", "closed": True, "vertices": [dict(zip(("x", "y"), p)) for p in polygon["outer"]]}


def base_job(tmp_path, plan_entities=()):
    source = tmp_path / "source.dwg"
    source.write_bytes(b"synthetic source")
    doc = {"intake": {"source_path": str(source), "source_sha256": digest_file(source),
                      "units": "mm", "blockers": []},
           "entities": [source_ring("host", footprint(0, 0, 4000, 200)), *plan_entities]}
    doc["entities"][0]["layer"] = "Walls"
    config = {"source_sha256": digest_file(source), "default_height_mm": 3000,
              "opening_height_mm": 2100, "object_overrides": {},
              "layer_mapping": {"Walls": {"category": "architectural_wall", "footprint_confirmed": True},
                                "Plan": {"category": "reference"}}}
    job = tmp_path / "review"
    job.mkdir()
    for name, data in {"document": doc, "classification": {}, "decisions": config,
                       "rules": {}, "layers": [], "job": {}}.items():
        _write(job / f"{name}.json", data)
    return job, doc, config


def test_review_accounts_for_each_enclosed_void_and_bounded_x(tmp_path):
    void = footprint(2000, 2100, 800, 600)
    shaft = footprint(5000, 5500, 400, 300)
    a, b, c, d = shaft["outer"]
    # Edge-by-edge shaft and X linework. No closed polyline or named slab layer
    # is available to the older closed-polyline symbol classifier.
    shaft_entities = [source_line(f"shaft-side-{i}", p, q)
                      for i, (p, q) in enumerate(zip([a, b, c, d], [b, c, d, a]))]
    shaft_entities += [source_line("stroke-1", a, c), source_line("stroke-2", b, d)]
    job, _, _ = base_job(tmp_path, [source_ring("interior", void), *shaft_entities,
                                    source_ring("outside", footprint(12000, 1000, 300, 300))])
    reviewed_base = review_job(job)
    assert reviewed_base["status"] == "ready_for_confirmation", reviewed_base["blockers"]
    approve_job(job, confirmation="synthetic approval", expected_review=reviewed_base["review_sha256"])
    config = decisions(system("upper", role="overhead", default_top_z_mm=3200,
                              source_entity_ids=["host"], boundary_source_layers=["Walls"],
                              annotation_source_ids=[]))
    config_file = tmp_path / "slabs.json"
    _write(config_file, config)
    slab_job = tmp_path / "slab-review"
    blocked = attach_slab_job(job, slab_job, config_file)
    assert blocked["status"] == "blocked"
    inventory, = _read(slab_job / "model.plan.json")["slab_penetration_inventory"]
    candidates = {tuple(row["bounds_mm"]): row for row in inventory["candidates"]}
    expected_bounds = {(2000, 2100, 2800, 2700), (5000, 5500, 5400, 5800)}
    assert set(candidates) == expected_bounds
    atrium, pipe = (candidates[bounds] for bounds in sorted(expected_bounds))
    assert "enclosed_interior_void" in atrium["kinds"]
    assert "x_marked_penetration" in pipe["kinds"]
    assert {"stroke-1", "stroke-2"} <= set(pipe["source_entity_ids"])
    issue, = [row for row in blocked["blockers"] if row.get("code") == "slab_penetration_unaccounted"]
    assert set(issue["candidate_ids"]) == {atrium["id"], pipe["id"]}

    updated = _read(slab_job / "decisions.json")
    slab, = updated["slabs"]["systems"]
    slab["penetration_dispositions"] = {atrium["id"]: "keep_solid", pipe["id"]: "cut_opening"}
    _write(slab_job / "decisions.json", updated)
    assert review_job(slab_job)["status"] == "blocked"  # A label alone makes no hole.
    slab["openings"] = [{"id": "shaft-cut", "applies_to_system_id": "upper",
                         "source_entity_ids": pipe["source_entity_ids"], "footprint": shaft}]
    _write(slab_job / "decisions.json", updated)
    ready = review_job(slab_job)
    assert ready["status"] == "ready_for_confirmation", ready["blockers"]
    inventory, = _read(slab_job / "model.plan.json")["slab_penetration_inventory"]
    assert {row["id"]: row["disposition"] for row in inventory["candidates"]} == slab["penetration_dispositions"]


def deep_drop(control="top", *, oblique=False, hole_at_step=True):
    ring = [[0, 0], [2600, 0], [2600, 1800], [4300, 1800], [4300, 4400], [0, 4400]]
    if oblique:
        ring[2] = [2900, 1650]
        ring[3] = [4300, 1920]
    drop = {"outer": ring, "holes": []}
    hole = footprint(4150 if hole_at_step else 4650, 3100, 400, 450)
    config = decisions(system(assembly_mode="whole_uniform_thickness", boundary_control=control,
                              zones=[zone(footprint=drop, top_z_mm=-500)],
                              openings=[{"id": "shaft", "source_entity_ids": ["opening"],
                                         "footprint": hole, "applies_to_system_id": "floor"}],
                              step_risers={"enabled": True, "profile": "edge_aligned_full_depth", "thickness_mm": 200}))
    return config, drop, hole


def face_triangles(faces):
    triangles = []
    for face in faces:
        if face["plane_kind"] == "horizontal":
            project = lambda p: p[:2]
            restore = lambda p: [*p, face["outer"][0][2]]
        else:
            origin = face["outer"][0]
            u, v = -face["normal"][1], face["normal"][0]
            project = lambda p: (u*(p[0]-origin[0])+v*(p[1]-origin[1]), p[2])
            restore = lambda p: [origin[0]+u*p[0], origin[1]+v*p[0], p[1]]
        polygon = Polygon([project(p) for p in face["outer"]],
                          [[project(p) for p in ring] for ring in face["holes"]])
        for triangle in triangulate(polygon):
            # All outline vertices participated in triangulation, so each
            # clipped part of a triangle is convex.
            for part in polygon_parts(polygon.intersection(triangle)):
                vertex, *remaining = list(part.exterior.coords)[:-1]
                triangles.extend([restore(p) for p in (vertex, a, b)] for a, b in zip(remaining, remaining[1:]))
    return triangles


@pytest.mark.parametrize("oblique", [False, True])
def test_top_control_preserves_source_top_manifold_corners_and_midpoint_width(oblique):
    config, drop, hole = deep_drop(oblique=oblique)
    payload = prepare_slabs(document(), config)
    assert not payload["blockers"], payload["blockers"]
    whole, = payload["groups"]
    closure = topology(whole["faces"])
    assert closure["all_closed"] and closure["shell_count"] == 1
    assert set(closure["edge_incidence_counts"]) == {2}
    triangles = face_triangles(whole["faces"])
    report = verify_saved_whole(whole, triangles, whole["faces"])
    assert report["all_pass"], [row for row in report["checks"] if not row["pass"]]
    actual = section_from_triangles(triangles, -600).difference(section_from_triangles(triangles, -350))
    assert actual.symmetric_difference(shape(drop).difference(shape(hole))).area < .1
    probes = report["normal_thickness_probes"]
    assert probes
    for probe in probes:
        lo, hi = probe["source_station_interval_mm"]
        assert probe["station_mm"] == pytest.approx((lo + hi) / 2)
        assert probe["actual_transverse_material_mm"] >= probe["source_available_thickness_mm"] - .02
    assert any(probe["actual_transverse_material_mm"] == pytest.approx(200, abs=.02) for probe in probes)


def test_saved_section_uses_source_top_and_hole_even_when_mesh_matches_its_cells():
    top, _, _ = deep_drop(hole_at_step=False)
    bottom, _, _ = deep_drop("bottom", hole_at_step=False)
    correct, = prepare_slabs(document(), top)["groups"]
    intrusive, = prepare_slabs(document(), bottom)["groups"]
    intrusive["evidence"]["construction_recipe"] = correct["evidence"]["construction_recipe"]
    audit = verify_saved_whole(intrusive, face_triangles(intrusive["faces"]), intrusive["faces"])
    assert all(row["pass"] for row in audit["checks"] if "match source at every Z" in row["check"])
    assert any(not row["pass"] for row in audit["checks"] if "declared source top" in row["check"])

    no_hole = deepcopy(top)
    no_hole["systems"][0]["openings"] = []
    filled, = prepare_slabs(document(), no_hole)["groups"]
    filled["evidence"]["construction_recipe"] = correct["evidence"]["construction_recipe"]
    audit = verify_saved_whole(filled, face_triangles(filled["faces"]), filled["faces"])
    assert any(not row["pass"] for row in audit["checks"] if "through-opening" in row["check"])


@pytest.mark.parametrize(("points", "relief"), [
    ([[2800, 1600], [2700, 1500], [3150, 1700]], 0),
    ([[2800, 1600], [2700, 1580], [2820, 1650]], .1),
])
def test_four_face_hole_transitions_keep_top_and_through_cut(points, relief):
    config, _, _ = deep_drop()
    config["systems"][0]["openings"][0]["footprint"] = {"outer": points, "holes": []}
    payload = prepare_slabs(document(), config)
    assert not payload["blockers"], payload["blockers"]
    group, = payload["groups"]
    assert group["evidence"]["construction_recipe"].get("corner_relief_mm", 0) == relief
    assert set(topology(group["faces"])["edge_incidence_counts"]) == {2}
    qa = verify_saved_whole(group, face_triangles(group["faces"]), group["faces"])
    assert qa["all_pass"], [row for row in qa["checks"] if not row["pass"]]


@pytest.mark.skipif(os.environ.get("DWG_RUN_NATIVE_TESTS") != "1", reason="Opt in to SketchUp SDK integration")
@pytest.mark.parametrize("hole_points", [None, [[2800, 1600], [2700, 1580], [2820, 1650]]])
def test_reopen_native_deep_drop_at_hole_and_outer_edge(tmp_path, hole_points):
    config, _, _ = deep_drop(oblique=hole_points is None)
    if hole_points is not None:
        config["systems"][0]["openings"][0]["footprint"] = {"outer": hole_points, "holes": []}
    payload = {"schema": "dwg-skp-model-v2", "units": "mm", "references": [],
               "coordinate_policy": "Source XY in mm", "source_manifest": {"kind": "synthetic"},
               **prepare_slabs(document(), config)}
    audit = write_model(payload, tmp_path / "deep-drop.skp")
    whole, = audit["whole_slab_audit"]["systems"]
    assert whole["all_pass"]
    assert any(row["pass"] for row in whole["checks"] if "declared source top" in row["check"])


@pytest.mark.parametrize(("drift", "passes"), [(0.095, True), (0.2, True), (0.2001, False), (2.5, False)])
def test_micro_z_projection_is_audited_and_large_drift_blocks(tmp_path, drift, passes):
    job, doc, _ = base_job(tmp_path)
    for vertex, z in zip(doc["entities"][0]["vertices"], (0, drift, drift, 0)):
        vertex["z"] = z
    _write(job / "document.json", doc)
    result = review_job(job)
    if passes:
        assert result["status"] == "ready_for_confirmation", result["blockers"]
        audit, = [row for row in result["warnings"] if row.get("code") == "plan_micro_z_auto_projected"]
        assert audit["source_entity_ids"] == ["host"]
        assert audit["max_deviation_mm"] == drift
        assert audit["entities"][0]["original_z_range_mm"] == [0, drift]
        assert _read(job / "model.plan.json")["groups"][0]["source_plane_z_mm"] == 0
    else:
        assert result["status"] == "blocked"
        assert any(row.get("code") == "nonhorizontal_source_requires_projection_confirmation"
                   for row in result["blockers"] if isinstance(row, dict))


def test_projection_uses_placed_wall_and_opening_segments_without_mutating_source():
    from dwg_semantic.core.primitives import plan_projection_warning
    from dwg_semantic.recognition.plan_geometry import SourceIndex

    wall = source_line("wall-face", (0, 0, 1000), (4000, 0, 1000), "Walls")
    wall.update(start_world={"x": 0, "y": 0, "z": -.095}, end_world={"x": 4000, "y": 0, "z": 0})
    opening = source_line("opening-edge", (800, 0, .05), (1800, 0, 0))
    doc = {"entities": [wall, opening]}
    before = deepcopy(doc)
    index = SourceIndex(doc)
    assert all(not row["nonplanar"] and row["plane_z_mm"] == 0 for row in index.planes.values())
    assert doc == before
    warning = plan_projection_warning(doc["entities"])
    assert warning["source_entity_ids"] == ["opening-edge", "wall-face"]
    assert warning["max_deviation_mm"] == .095


@pytest.mark.parametrize(("key", "malformed"), [("name", None), ("name", " "), ("segments", None),
                                                 ("segments", []), ("segments", [{"start": [0, 0]}])])
def test_prepared_2d_reference_schema_blocks_before_approval(tmp_path, key, malformed):
    job, doc, config = base_job(tmp_path, [source_line("reference", (0, 500), (500, 500))])
    payload = prepare_model(doc, {}, config)
    reference, = payload["references"]
    if malformed is None:
        del reference[key]
    else:
        reference[key] = malformed
    base = validate_prepared_building_base(payload, doc, {}, config)
    assert any(issue["code"] == "invalid_2d_reference" for issue in base["blockers"])
    candidate = tmp_path / "prepared.json"
    _write(candidate, payload)
    review = review_job(job, prepared_plan=candidate)
    assert review["status"] == "blocked"
    assert any(row.get("code") == "invalid_2d_reference" and row["field"].startswith(f"references[0].{key}")
               for row in review["blockers"])

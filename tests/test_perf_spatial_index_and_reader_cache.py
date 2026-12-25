"""Regression and work-count checks for Batch A-3."""
from collections import Counter
from pathlib import Path
import os
import re
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from shapely.geometry import Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic import cad_reader, classifier, intake, live_repair, mesh_union, model_sync, modeling, workflow_io
from dwg_semantic.geometry import Segment
from test_route_preflight import case as route_case, evidence
from test_wall_under_roof import config, rectangle, roof, shape, wall


class FullScan:
    def __init__(self, geometries):
        self.indices = range(len(geometries))

    def query(self, geometry):
        return self.indices


def test_mesh_split_retains_start_and_only_strict_interior_vertices():
    faces = [
        {"outer": [(0., 0., 0.), (1e6, 0., 0.), (1e6, 50., 0.), (0., 50., 0.)], "holes": []},
        {"outer": [(-1e-6, 0., 0.), (1e-6, 0., 0.), (30., 0., 0.),
                   (1e6 - 1e-6, 0., 0.), (40., -50., 0.)], "holes": []},
    ]
    mesh_union._split_boundary_edges(faces)
    assert faces[0]["outer"] == [
        [0., 0., 0.], [30., 0., 0.], [1e6, 0., 0.], [1e6, 50., 0.], [0., 50., 0.],
    ]


def test_mesh_many_holes_matches_exhaustive_boundary_and_is_faster(monkeypatch):
    holes = [rectangle(x, y, 4, 4)["outer"] for x in range(10, 120, 10) for y in range(10, 90, 10)]
    slab = {"id": "slab", "footprint": rectangle(0, 0, 130, 100, holes),
            "base_z_mm": -200., "height_mm": 200.}
    start = perf_counter()
    _, indexed = mesh_union.boundaries([slab])
    indexed_time = perf_counter() - start
    monkeypatch.setattr(mesh_union, "STRtree", FullScan)
    start = perf_counter()
    _, exhaustive = mesh_union.boundaries([slab])
    exhaustive_time = perf_counter() - start
    assert indexed == exhaustive
    assert mesh_union.topology(indexed)["all_closed"]
    print(f"88-hole mesh: indexed {indexed_time:.3f}s, exhaustive {exhaustive_time:.3f}s")
    assert indexed_time < exhaustive_time / 2


def test_continuity_exact_distance_and_reporting_match_exhaustive(monkeypatch):
    segments = [Segment((i * 100., 0.), (i * 100. + 10, 0.)) for i in range(120)]
    segments += [Segment((10., 1.), (10., 3.)), Segment((112., 0.), (115., 0.)),
                 Segment((208., 2.), (208., 2.))]
    rules = {"wall_continuity": {
        "connection_tolerance_mm": 1., "opening_endpoint_tolerance_mm": 4.,
        "column_endpoint_tolerance_mm": 5., "plan_perimeter_tolerance_mm": 6.,
        "wall_interface_tolerance_mm": 2., "maximum_unresolved_examples": 12,
    }}
    with patch.object(classifier, "point_segment_distance", wraps=classifier.point_segment_distance) as distance:
        indexed = classifier._wall_continuity_audit(segments, [], [], [], [], rules)
        indexed_calls = distance.call_count
        distance.reset_mock()
        monkeypatch.setattr(classifier, "STRtree", FullScan)
        exhaustive = classifier._wall_continuity_audit(segments, [], [], [], [], rules)
        assert indexed_calls * 100 < distance.call_count
    assert indexed == exhaustive
    assert indexed["connected"] and indexed["wall_interface_terminated"] and indexed["unresolved"]


def test_rule_regexes_compile_once_and_keep_glob_and_word_semantics():
    terms = ["WALL", "glob:AUX-??", "結構"]
    classifier._layer_matchers.cache_clear()
    try:
        for _ in range(20):
            assert [classifier._matches(layer, terms) for layer in
                    ("2Wall1", "DRYWALL", "AUX-12", "AUX-123", "主要結構層", None)] == [
                True, False, True, False, True, False,
            ]
        stats = classifier._layer_matchers.cache_info()
        assert (stats.misses, stats.hits) == (1, 119)
    finally:
        classifier._layer_matchers.cache_clear()


def test_source_coverage_matches_prefix_rules_and_retains_input_order():
    def entity(handle, kind="INSERT", path=""):
        return {"handle": handle, "type": kind, "instance_path": path}

    represented = [f"X{i}/LEAF" for i in range(400)] + ["ROOT/BRANCH"]
    pending = ["REVIEW/SUB/LEAF"]
    model = [entity(f"X{i}") for i in range(400)] + [entity("X"), entity("REVIEW/SUB"), entity("ROOT/BRANCH")]
    resolved = [entity("RAW", "LINE", "ROOT/BRANCH/KID"), entity("RAW", "LINE", "ROOT/BRANCHES/KID")]
    report = classifier._source_coverage(
        model, resolved, {"components": {"source_handles": represented},
                          "audits": {"semantic_decision_requests": {"source_handles": pending}}},
        {"layer_semantics": {"excluded_from_wall_recovery": []}},
    )
    assert [r["raw_handle"] for r in report["records"]] == [r["handle"] for r in model + resolved]
    assert [r["disposition"] for r in report["records"]] == ["container_reference"] * 400 + [
        "unclassified", "container_reference", "classified", "container_reference", "unclassified",
    ]


def test_saved_roof_union_is_reused_and_readback_drift_is_detected(monkeypatch):
    from dwg_semantic.wall_under_roof import resolve_walls_under_roof

    holes = [rectangle(x, 300, 5, 5)["outer"] for x in range(20, 600, 10)]
    plate = roof(shape=rectangle(width=1000, depth=400, holes=holes))
    walls = [wall(f"W{i}", shape=rectangle(x, 0, 20, 50)) for i, x in enumerate(range(20, 200, 30))]
    recipe = resolve_walls_under_roof(walls, [plate], config())
    assert recipe["audit"]["all_pass"]
    groups = [plate, *recipe["groups"]]
    saved = [{**group, "footprint": shape(group), "top_z_mm": group["base_z_mm"] + group["height_mm"],
              "volume_mm3": shape(group).area * group["height_mm"]} for group in groups]
    payload = {"groups": groups, "wall_under_roof_audit": recipe["audit"]}
    calls = []
    line, polygon, polygonize, _, orient = modeling._geometry()

    def union(shapes):
        if any(item is saved[0]["footprint"] for item in shapes):
            calls.append(shapes)
        return unary_union(shapes)

    monkeypatch.setattr(modeling, "_geometry", lambda: (line, polygon, polygonize, union, orient))
    assert modeling._saved_wall_roof_fit_audit(payload, saved)["all_pass"]
    assert len(calls) == 1
    saved[1]["top_z_mm"] += 10
    assert not modeling._saved_wall_roof_fit_audit(payload, saved)["all_pass"]
    assert len(calls) == 2


def test_opening_queries_match_ordered_scan_after_host_replacement():
    houses = [{"id": str(i), **rectangle(i * 25, 0, 10, 10)} for i in range(200)]
    build = Counter()

    def polygon(outer, holes):
        build["polygons"] += 1
        return Polygon(outer, holes)

    footprints = modeling._OpeningFootprints(houses, polygon)
    child = {"id": "new", **rectangle(4, 1, 4, 7)}
    removed = houses.pop(0)
    footprints.remove(removed)
    footprints.add([child])
    houses.append(child)
    for i in range(100):
        opening = box(i * 25 + 9.5, -1, i * 25 + 10.5, 2)
        expected = [group["id"] for group in houses if Polygon(group["outer"]).distance(opening) <= .6]
        assert [group["id"] for group, material in footprints.query(opening, padding=.6)
                if material.distance(opening) <= .6] == expected
    opening = box(3, 1, 29, 5)
    assert [group["id"] for group, _ in footprints.query(opening)] == ["1", "new"]
    assert build["polygons"] == 201


def test_overlap_indexes_reuse_actual_footprints_and_raycast_only_nearby(monkeypatch):
    def body(x, name):
        return {"id": name, "footprint": rectangle(x, 0, 10, 10), "base_z_mm": 0., "height_mm": 10.,
                "group_id": name, "entity_id": name}

    def protected(x, name):
        _, faces = mesh_union.boundaries([body(x, name)])
        triangles = [triangle for f in faces for a, b, c, d in [f["outer"]]
                     for triangle in [(a, b, c), (a, c, d)]]
        return {"entity_id": name, "manifold": True, "triangles_mm": triangles}

    new = [body(1, "first"), body(2, "second")]
    existing = [body(0, "existing"), body(30, "distant"), body(0, "ignored")]
    snapshot = {"entities": existing, "protected_entities": [protected(0, "near"), protected(100, "far")]}
    with patch.object(live_repair, "_actual_footprint", wraps=live_repair._actual_footprint) as bottom, patch.object(
        mesh_union, "section_from_triangles", wraps=mesh_union.section_from_triangles
    ) as section:
        indexed = live_repair._overlap_blockers(new, snapshot, {"ignored"})
        assert bottom.call_count == 2
        assert section.call_count == 1
        monkeypatch.setattr(live_repair, "STRtree", FullScan)
        assert live_repair._overlap_blockers(new, snapshot, {"ignored"}) == indexed
    assert [b["code"] for b in indexed] == [
        "live_repair_new_solids_overlap",
        "live_repair_positive_solid_overlap", "live_repair_protected_material_overlap",
        "live_repair_positive_solid_overlap", "live_repair_protected_material_overlap",
    ]


def test_ring_grafts_match_exhaustive_with_layer_instance_and_plane_checks(monkeypatch):
    def row(x, y, size, **metadata):
        z = metadata.pop("z", 0)
        points = [[a, b, z] for a, b in rectangle(x, y, size, size)["outer"]]
        return {"closed": True, "vertices_world": points, "layer": "WALL", "source_file": "a.dwg", **metadata}

    current = {str(i): row(i * 20, 0, 10) for i in range(120)}
    families = [([{"category": "architectural_wall"}], {key}) for key in current]
    claimed = set(current)
    current.update(inner=row(1, 1, 2), touch=row(0, 1, 2), other_layer=row(1, 1, 2, layer="COLUMN"),
                   other_file=row(1, 1, 2, source_file="b.dwg"), other_instance=row(1, 1, 2, instance_path="I"),
                   other_plane=row(1, 1, 2, z=5), distant=row(5000, 5000, 2))
    query_sizes = []

    class CountedTree(STRtree):
        def query(self, geometry):
            matches = super().query(geometry)
            query_sizes.append(len(matches))
            return matches

    monkeypatch.setattr(model_sync, "STRtree", CountedTree)
    indexed = model_sync._graft_inner_rings(families, current, claimed)
    assert indexed[0][1] == {"0", "inner"}
    assert indexed[1:] == families[1:]
    assert query_sizes == [1] * 6 + [0]
    monkeypatch.setattr(model_sync, "STRtree", FullScan)
    assert model_sync._graft_inner_rings(families, current, claimed) == indexed
    with pytest.raises(live_repair.LiveRepairError, match="多個來源家族"):
        model_sync._graft_inner_rings([*families, families[0]], current, claimed)


def test_compiler_default_is_shared_and_both_overrides_are_supported(tmp_path, monkeypatch):
    core = tmp_path / "accoreconsole.exe"
    for name in ("accoremgd.dll", "acdbmgd.dll", "acmgd.dll"):
        (tmp_path / name).write_bytes(name.encode())
    monkeypatch.setattr(intake, "_find_autocad", lambda: core)
    monkeypatch.setattr(cad_reader.shutil, "which", lambda _: str(tmp_path / "dotnet"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("DWG_SKP_READER_CACHE", raising=False)
    monkeypatch.delenv("DWG_SKP_DOTNET_TFM", raising=False)

    def list_sdks(command, **_):
        assert command[1:] == ["--list-sdks"]
        return SimpleNamespace(returncode=0, stdout=b"10.0.100 [fixture SDK]\n")

    monkeypatch.setattr(cad_reader.subprocess, "run", list_sdks)
    compiled = []

    def compile_reader(command, *, directory, env, **kwargs):
        assert env["DOTNET_ADD_GLOBAL_TOOLS_TO_PATH"] == "0"
        project = Path(command[2])
        name = re.search(r"<AssemblyName>(.*?)</AssemblyName>", project.read_text()).group(1)
        assembly = directory / "bin/Release/net10.0-windows" / f"{name}.dll"
        assembly.parent.mkdir(parents=True)
        assembly.write_bytes(b"fixture-only compiled bytes")
        compiled.append(assembly)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(intake, "_run", compile_reader)
    default = (tmp_path / ("local" if os.name == "nt" else ".cache") / "dwg-skp/cad-reader-cache").resolve()
    assert default in cad_reader.build_reader().parents
    assert cad_reader.build_reader() == compiled[0]
    monkeypatch.setenv("DWG_SKP_READER_CACHE", str(tmp_path / "override"))
    assert (tmp_path / "override").resolve() in cad_reader.build_reader().parents
    assert (tmp_path / "explicit").resolve() in cad_reader.build_reader(tmp_path / "explicit").parents
    assert len(compiled) == 3


def test_source_and_xref_hashes_share_one_scope_and_invalidate_on_rewrite(tmp_path):
    dwg, xref = tmp_path / "main.dwg", tmp_path / "xref.dwg"
    for file in (dwg, xref):
        file.write_bytes(b"one")
    document = {"intake": {"source_path": str(dwg), "source_sha256": workflow_io.digest_file(dwg),
                           "dependencies": [{"path": str(xref), "sha256": workflow_io.digest_file(xref)}]}}
    with patch.object(workflow_io, "digest_file", wraps=workflow_io.digest_file) as digest:
        with workflow_io.source_digest_scope():
            assert not workflow_io._source_freshness(document)
            alias = xref.parent / "." / xref.name
            assert workflow_io.source_digest(alias) == document["intake"]["dependencies"][0]["sha256"]
            assert not workflow_io._source_freshness(document)
            assert digest.call_count == 2
            previous = xref.stat()
            xref.write_bytes(b"two")
            os.utime(xref, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))
            assert len(workflow_io._source_freshness(document)) == 1
            assert digest.call_count == 3
        assert len(workflow_io._source_freshness(document)) == 1
        assert digest.call_count == 5


def test_sync_plan_reads_edit_and_selected_owner_context_once(route_case, capsys):
    from dwg_semantic.sync import main

    case = route_case
    args = evidence(case)[2:]  # Use a live substitute for CAD context only.
    output = case["source"].with_name("indexed-plan.json")
    with patch("dwg_semantic.route_preflight.capture_cad_context", return_value=case["cad_context"]) as cad, patch(
        "dwg_semantic.sketchup_live.inspect_active_white_model", return_value=case["state"]
    ), patch.object(workflow_io, "digest_file", wraps=workflow_io.digest_file) as digest:
        assert main(["plan", str(case["job"]), *args, "--full-model", "--selection-json", str(case["selection"]),
                     "--live-cad-geometry", "--auto-match-position", "--output", str(output)]) == 0
    assert output.is_file(), capsys.readouterr().err
    capsys.readouterr()
    cad.assert_called_once_with(str(case["source"]), ["NEW20"])
    assert sum(Path(call.args[0]) == case["source"] for call in digest.call_args_list) == 1


def test_sync_plan_rejects_cad_context_before_requesting_sketchup(route_case, capsys):
    from dwg_semantic.sync import main

    case = route_case
    output = case["source"].with_name("blocked-plan.json")
    bad_context = {**case["cad_context"], "context": {**case["cad_context"]["context"], "block_editor": True}}
    with patch("dwg_semantic.route_preflight.capture_cad_context", return_value=bad_context) as cad, patch(
        "dwg_semantic.sketchup_live.live_status"
    ) as sketchup:
        assert main(["plan", str(case["job"]), "--selection-json", str(case["selection"]),
                     "--output", str(output)]) == 2
    cad.assert_called_once_with(str(case["source"]), ["NEW20"])
    sketchup.assert_not_called()
    assert "BEDIT" in capsys.readouterr().err
    assert not output.exists()

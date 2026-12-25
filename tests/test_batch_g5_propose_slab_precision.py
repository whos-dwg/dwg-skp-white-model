from math import atan2, cos, pi, sin, tan

from shapely.geometry import box

from dwg_semantic.geometry.mesh_union import shape
from dwg_semantic.modeling.slab_proposal import prepare_proposal

from test_batch_g2_slab_and_qa_fixes import base_job, source_line, source_ring
from test_batch_g3_cli_proposals_and_overlays import ring_edges
from test_slab_modeling import footprint


def proposal(tmp_path, entities, automatic=None, *, boundary_layers=("Outline",), rules=None):
    _, document, decisions = base_job(tmp_path, entities)
    document["entities"] = entities
    plan = {"slab_openings": {}, **(automatic or {})}
    return prepare_proposal(document, {"automatic_plan": plan}, decisions, rules or {},
                            boundary_layers=boundary_layers)


def outline():
    return {**source_ring("floor", footprint()), "layer": "Outline"}


def source_candidate(key, polygon, **fields):
    return {"id": key, "source_entity_ids": [key], "source_plane_z_mm": 0,
            "footprint": polygon, **fields}


def test_repetitive_bulge_cloud_is_ignored_but_tangent_arcs_survive(tmp_path):
    cloud_vertices = [(0, 0), (450, 0), (900, 0), (900, 450),
                      (900, 900), (450, 900), (0, 900), (0, 450)]
    inside = source_ring("inside-cloud", {"outer": [(x + 2200, y + 2700) for x, y in cloud_vertices]})
    outside = source_ring("outside-cloud", {"outer": [(x + 12000, y) for x, y in cloud_vertices]})
    for entity in (inside, outside):
        entity.update(layer="Outline", bulges=[.52] * len(cloud_vertices))
    circle_vertices = [(5500 + 450 * cos(i * pi / 3), 4000 + 450 * sin(i * pi / 3)) for i in range(6)]
    smooth = source_ring("tangent-ring", {"outer": circle_vertices})
    smooth["bulges"] = [tan(pi / 12)] * len(circle_vertices)
    result = proposal(tmp_path, [outline(), inside, outside, smooth])

    assert result["revision_cloud_source_entity_ids"] == ["inside-cloud", "outside-cloud"]
    slab, = result["slabs"]
    assert shape(slab["footprint"]).equals(shape(footprint()))
    hole, = slab["penetrations"]
    assert hole["source_entity_ids"] == ["tangent-ring"]
    assert hole["kind"] == "void"


def test_exploded_same_radius_scallops_are_reported_as_annotations(tmp_path):
    arcs = []
    for i in range(6):
        x = 2000 + i * 600
        center = {"x": x + 300, "y": 2680, "z": 0}
        angle = atan2(180, 300)
        arcs.append({"type": "ARC", "entity_id": f"arc-{i}", "layer": "Outline",
                     "center": center, "radius": (300**2 + 180**2)**.5,
                     "start_angle": pi + angle, "end_angle": 2 * pi - angle})
    result = proposal(tmp_path, [outline(), *arcs])
    assert result["revision_cloud_source_entity_ids"] == [f"arc-{i}" for i in range(6)]
    assert result["slabs"][0]["penetrations"] == []


def test_attributed_circle_symbol_is_not_an_unmarked_void(tmp_path):
    tag = {"type": "CIRCLE", "entity_id": "tag-circle", "instance_path": "tag",
           "center": {"x": 1500, "y": 1800, "z": 0}, "radius": 500, "layer": "Plan"}
    attribute = {"type": "ATTRIB", "entity_id": "tag-value", "instance_path": "tag", "layer": "Plan",
                 "position": {"x": 1500, "y": 1800, "z": 0}, "text": "A2"}
    hole = {**tag, "entity_id": "standalone-circle", "instance_path": "",
            "center": {"x": 4200, "y": 1800, "z": 0}}
    slab, = proposal(tmp_path, [outline(), tag, attribute, hole])["slabs"]
    candidate, = slab["penetrations"]
    assert candidate["source_entity_ids"] == ["standalone-circle"]
    assert candidate["kind"] == "void"


def test_measured_glazing_and_a_mixed_role_line_close_one_envelope(tmp_path):
    west = source_line("west", (0, 0), (0, 6000), "Outline")
    east = source_line("east", (10000, 0), (10000, 6000), "Outline")
    north = source_line("north", (0, 6000), (10000, 6000), "Unresolved graphics")
    start = source_line("south-start", (0, 0), (3900, 0), "Outline")
    glass = source_line("glazing", (3970, 0), (6030, 0), "Window span")
    end = source_line("south-end", (6100, 0), (10000, 0), "Outline")
    room = {**source_ring("interior-room", footprint(1000, 1200, 2000, 2400)), "layer": "Outline"}
    result = proposal(tmp_path, [west, east, north, start, glass, end, room], {
        "layer_conflict_requests": [{"suggested_role": "slab_boundary", "source_entity_ids": ["north"]}],
    })

    slab, = result["slabs"]
    assert shape(slab["footprint"]).equals(box(0, 0, 10000, 6000))
    assert {"north", "glazing"} <= set(slab["source_entity_ids"])
    assert "interior-room" not in slab["source_entity_ids"]
    assert len(slab["perimeter_gap_bridges_mm"]) == 2
    assert result["unclosed_boundary_sources"] == []


def test_open_exterior_reports_native_evidence(tmp_path):
    edges = ring_edges("exterior", footprint(), "Outline")
    result = proposal(tmp_path, edges[:-1])
    assert result["status"] == "no_closed_perimeter"
    assert result["unclosed_boundary_sources"] == [{
        "source_plane_z_mm": 0, "source_entity_ids": ["exterior-0", "exterior-1", "exterior-2"],
    }]


def test_a_wider_break_needs_two_aligned_edge_spans(tmp_path):
    edges = ring_edges("exterior", footprint(), "Outline")
    partial = [source_line("first-face-start", (0, 0), (0, 3500), "Outline"),
               source_line("first-face-end", (0, 4160), (0, 8000), "Outline")]
    parallel = [source_line("second-face-start", (100, 0), (100, 3500), "Outline"),
                source_line("second-face-end", (100, 4160), (100, 8000), "Outline")]
    single = tmp_path / "single"
    single.mkdir()
    result = proposal(single, [*edges[:-1], *partial])
    assert result["status"] == "no_closed_perimeter"
    double = tmp_path / "double"
    double.mkdir()
    result = proposal(double, [*edges[:-1], *partial, *parallel])
    slab, = result["slabs"]
    assert shape(slab["footprint"]).equals(shape(footprint()))
    assert slab["perimeter_gap_bridges_mm"] == [[(0, 3500), (0, 4160)]]


def test_recognized_and_solid_column_profiles_do_not_become_penetrations(tmp_path):
    recognized = footprint(1400, 1500, 700, 700)
    trim = footprint(1470, 1570, 560, 560)
    solid = footprint(3300, 1400, 450, 550)
    a, b, c, d = solid["outer"]
    hatch = {
        "entity_id": "solid-fill", "owner_block": "*Model_Space", "type": "HATCH",
        "layer": "Generic fill", "solid_fill": True, "boundary_loops": [
            {"supported": True, "loop_type": 1, "vertices": [dict(zip(("x", "y"), p)) for p in solid["outer"]]},
        ],
    }
    result = proposal(tmp_path, [outline(), source_ring("column", recognized), source_ring("trim", trim),
                                 source_ring("solid-box", solid), hatch,
                                 source_line("solid-x1", a, c), source_line("solid-x2", b, d)], {
        "columns": [source_candidate("column", recognized)],
    })
    slab, = result["slabs"]
    assert slab["penetrations"] == []


def test_column_at_a_different_elevation_does_not_hide_a_void(tmp_path):
    cut = footprint(1600, 2800, 700, 750)
    column = source_ring("other-plane", cut)
    for point in column["vertices"]:
        point["z"] = 3600
    result = proposal(tmp_path, [outline(), column, source_ring("void", cut)], {
        "columns": [{**source_candidate("other-plane", cut), "source_plane_z_mm": 3600}],
    })
    slab, = result["slabs"]
    hole, = slab["penetrations"]
    assert hole["source_entity_ids"] == ["void"]
    assert hole["kind"] == "void"


def test_numbered_penetrations_merge_lift_car_and_duplicate_shaft_outlines(tmp_path):
    lift = footprint(1100, 1200, 1700, 2050)
    car = footprint(1240, 1360, 1370, 1650)
    lift_wall_trace = footprint(1070, 1170, 1755, 2100)
    stair = footprint(3500, 4200, 1800, 2600)
    shaft = footprint(6000, 3100, 420, 550)
    atrium = footprint(7400, 3400, 1400, 1950)
    a, b, c, d = shaft["outer"]
    entities = [outline(), source_ring("lift", lift), source_ring("lift-wall-trace", lift_wall_trace),
                source_ring("car", car), source_ring("stairs", stair), *ring_edges("shaft", shaft),
                source_line("mark-1", a, c), source_line("mark-2", b, d), source_ring("atrium", atrium)]
    result = proposal(tmp_path, entities, {"slab_openings": {
        "elevator_shafts": [source_candidate("lift", lift, kind="elevator_shaft"),
                            source_candidate("car", car, kind="elevator_shaft")],
        "staircase_openings": [source_candidate("stairs", stair, kind="whole_stair_enclosure")],
    }})

    slab, = result["slabs"]
    holes = slab["penetrations"]
    assert [(row["id"], row["kind"]) for row in holes] == [
        ("H01", "elevator"), ("H02", "stair"), ("H03", "shaft"), ("H04", "void"),
    ]
    assert set(holes[0]["source_entity_ids"]) == {"lift", "lift-wall-trace", "car"}
    assert {"mark-1", "mark-2"} <= set(holes[2]["source_entity_ids"])
    for row, expected in zip(holes, (lift, stair, shaft, atrium)):
        assert shape(row["footprint"]).equals(shape(expected))

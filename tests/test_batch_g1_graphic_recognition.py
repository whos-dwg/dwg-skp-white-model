import math

import pytest
from shapely.geometry import Polygon, box

from dwg_semantic import default_rules_path
from dwg_semantic.classifier import classify_document, load_rules
from dwg_semantic.modeling import prepare_model
from dwg_semantic.plan_geometry import shape_of
from dwg_semantic.plan_recognition import recognize_plan
from dwg_semantic.recognition.annotation_bindings import opening_height_targets
from dwg_semantic.recognition.source_profiles import profile_review_blockers, profile_review_requests
from test_automatic_plan_recognition import line, point, poly, rect


RULES = load_rules(default_rules_path())


def drawing(rows):
    return {"intake": {"units": "mm", "source_sha256": "synthetic-graphic-study"}, "entities": rows}


def gap(prefix, width, y=0, short=False):
    left = rect(prefix + "-left", "wall", -80 if short else -2000, y - 100, 0, y + 100)
    right = rect(prefix + "-right", "wall", width, y - 100, width + 2400, y + 100)
    if short:
        right = poly(prefix + "-right", "wall", [
            (width, y - 100), (width + 90, y - 100), (width + 90, y - 400),
            (width + 2400, y - 400), (width + 2400, y - 280),
            (width + 210, y - 280), (width + 210, y + 100), (width, y + 100)])
    return [left, right]


def arc(prefix, x, y, radius, direction=1, degrees=90, layer="unclassified graphics"):
    samples = [point(x + direction * radius * math.cos(math.radians(degrees * i / 12)),
                     y + radius * math.sin(math.radians(degrees * i / 12))) for i in range(13)]
    return {"entity_id": prefix, "handle": prefix, "owner_block": "*Model_Space", "source_file": "synthetic.dwg",
            "type": "ARC", "layer": layer, "center": point(x, y), "radius": radius,
            "start": samples[0], "end": samples[-1], "curve_points": samples}


def door_symbol(prefix, width, y=0, double=False, leaf=True):
    radius = width / 2 if double else width
    rows = [line(prefix + "-jamb-a", "frames", (0, y - 100), (0, y + 100)),
            line(prefix + "-jamb-b", "frames", (width, y - 100), (width, y + 100)),
            arc(prefix + "-arc-a", 0, y, radius)]
    if leaf:
        rows.append(line(prefix + "-leaf-a", "leaf graphics", (0, y), (0, y + radius)))
    if double:
        rows += [arc(prefix + "-arc-b", width, y, radius, direction=-1),
                 line(prefix + "-leaf-b", "leaf graphics", (width, y), (width, y + radius))]
    return rows


def window_symbol(prefix, width, y=0, *, casement=False, tag=None, division=.333333333333):
    rows = [line(prefix + "-track-a", "door graphics", (0, y - 60), (width, y - 60)),
            line(prefix + "-track-b", "unclassified graphics", (0, y + 60), (width, y + 60))]
    for i, x in enumerate((0, round(width * division), round(width * (1 - division)), width)):
        rows.append(line(f"{prefix}-cross-{i}", "neutral", (x, y - 60), (x, y + 60)))
    if casement:
        rows += [arc(prefix + "-vent", 0, y, 230, layer="door graphics"),
                 line(prefix + "-vent-edge", "door graphics", (0, y), (0, y + 230))]
    if tag:
        rows.append({"entity_id": prefix + "-tag", "type": "TEXT", "owner_block": "*Model_Space",
                     "source_file": "synthetic.dwg", "layer": "notes", "position": point(width / 2, y + 250),
                     "text": tag})
    return rows


def test_open_perimeter_vs_parallel_wall_and_exact_concave_column_binding():
    outline = [poly("south-east", "wall", [(0, 0), (9000, 0), (9000, 6000)], closed=False),
               poly("north-west", "wall", [(9000, 6000), (0, 6000), (0, 0)], closed=False)]
    paired = [line("wall-side-a", "wall", (1500, 2300), (4500, 2300)),
              line("wall-side-b", "wall", (1500, 2450), (4500, 2450))]
    contour = [(500, 500), (950, 500), (950, 950), (825, 950),
               (825, 650), (625, 650), (625, 950), (500, 950)]
    post = poly("notched-post", "window symbols", contour)
    other_post = poly("other-placement", "window symbols", [(x + 1000, y) for x, y in contour])
    other_post.update(handle=post["handle"], source_handle=post["source_handle"], instance_path="another-placement")
    doc = drawing([*outline, *paired, post, other_post,
                   rect("thin-window", "window symbols", 3500, 900, 4500, 950)])
    requests = profile_review_requests(doc, RULES)
    assert {row["source_entity_ids"][0] for row in requests} == {
        "south-east", "north-west", "notched-post", "other-placement"}
    column_request = next(row for row in requests if row["source_entity_ids"] == ["notched-post"])
    assert shape_of(column_request["geometry_evidence"]["source_footprint_mm"]).equals(Polygon(contour))
    config = {"category": "column", "reason": "original profile reviewed", "height_mm": 2800,
              "footprint_confirmed": True}
    assert profile_review_blockers([column_request], {"layer_mapping": {"window symbols": config}})
    decisions = {"object_overrides": {"notched-post": config}}
    assert profile_review_blockers([column_request], decisions) == []
    assert any(row["source_entity_ids"] == ["other-placement"] for row in profile_review_blockers(requests, decisions))
    cls = classify_document(doc, RULES)
    result = prepare_model(doc, cls, decisions)
    column, = [row for row in result["groups"] if row["category"] == "column"]
    assert column["source_entity_ids"] == ["notched-post"]
    assert shape_of(column).equals(Polygon(contour))
    assert shape_of(column).area < box(*shape_of(column).bounds).area


@pytest.mark.parametrize("coupled", [False, True])
def test_single_double_and_casement_use_graphics_across_layers(coupled):
    doc = drawing([*gap("single", 900), *door_symbol("single", 900),
                   *gap("double", 1500, 4000), *door_symbol("double", 1500, 4000, double=True),
                   *gap("facade", 1800, 8000), *window_symbol("facade", 1800, 8000, casement=True)])
    decisions = {"source_sha256": doc["intake"]["source_sha256"],
                 "settings": {"coupled_wall_network_mode": "coupled" if coupled else "off"}}
    result = recognize_plan(doc, RULES, decisions=decisions)
    doors = [row for row in result["door_assemblies"] if row["opening_type"] == "door"]
    assert sorted(row["leaf_count"] for row in doors) == [1, 2]
    assert all(row["graphic_evidence"]["wall_gap_confirmed"] for row in doors)
    assert all("facade-vent" not in row["source_entity_ids"] for row in doors)
    vent, = [row for row in result["door_assemblies"] if "facade-vent" in row["source_entity_ids"]]
    assert vent["opening_type"] == "window"
    assert vent["graphic_evidence"]["panel_count"] == 3
    assert vent["graphic_evidence"]["casement_arc_source_entity_ids"] == ["facade-vent"]


def test_jamb_bound_quarter_arc_is_sufficient_but_reflex_arc_is_not():
    valid = door_symbol("valid", 900, leaf=False)
    reflex = door_symbol("reflex", 900, 4000, leaf=False)
    reflex[-1] = arc("reflex-arc-a", 0, 4000, 900, degrees=270)
    rows = recognize_plan(drawing([*gap("valid", 900), *valid, *gap("reflex", 900, 4000), *reflex]), RULES)
    door, = [row for row in rows["door_assemblies"] if row["opening_type"] == "door"]
    assert door["leaf_count"] == 1
    assert "valid-arc-a" in door["source_entity_ids"]
    assert "reflex-arc-a" not in door["source_entity_ids"]


def test_two_parallel_tracks_can_use_wall_jambs_without_drawn_crosspieces():
    doc = drawing([*gap("glazed", 2200), line("inner", "neutral", (0, 30), (2200, 30)),
                   line("outer", "neutral", (0, -30), (2200, -30))])
    glazing, = recognize_plan(doc, RULES)["door_assemblies"]
    assert glazing["opening_type"] == "window"
    assert glazing["geometry_method"] == "parallel_glazing_tracks"
    assert glazing["host_audit"]["host_source_entity_ids"] == ["glazed-left", "glazed-right"]


def test_open_wall_hint_chain_can_be_reviewed_without_a_closed_perimeter():
    chain = poly("outline", "wall", [(0, 0), (0, 3500), (6000, 3500), (6000, 0)], closed=False)
    request, = profile_review_requests(drawing([chain]), RULES)
    assert request["source_entity_ids"] == ["outline"]
    assert request["geometry_evidence"]["basis"] == "unpaired_open_chain_with_building_scale_turns"


def test_closed_slab_opening_cannot_supply_its_own_facade_edge():
    opening = rect("slab-void", "slab opening", 4000, 4000, 4940, 5180)
    assert not profile_review_requests(drawing([opening]), RULES)


def test_tagged_door_frame_proposes_identical_untagged_frame():
    def frame(prefix, y):
        return [line(prefix + "-jamb-a", "neutral", (0, y - 90), (0, y + 90)),
                line(prefix + "-jamb-b", "neutral", (900, y - 90), (900, y + 90)),
                line(prefix + "-track", "neutral", (0, y), (900, y))]

    text = {"entity_id": "door-tag", "source_file": "synthetic.dwg", "type": "TEXT",
            "position": point(450, 300), "text": "SD-122"}
    result = recognize_plan(drawing([*gap("marked", 900), *frame("marked", 0), text,
                                     *gap("repeated", 900, 3900), *frame("repeated", 3900)]), RULES)
    assert [row["opening_type"] for row in result["door_assemblies"]] == ["door", "door"]
    repeated = next(row for row in result["door_assemblies"] if "repeated-track" in row["source_entity_ids"])
    assert repeated["graphic_evidence"]["matched_tagged_template"]["tag_source_entity_ids"] == ["door-tag"]


@pytest.mark.parametrize("tag, kind", [("W-126", "window"), ("Full-height glazing", "full_height_glazing")])
def test_tagged_three_panel_geometry_propagates_to_matching_frame(tag, kind):
    doc = drawing([*gap("tagged", 1800), *window_symbol("tagged", 1800, tag=tag),
                   *gap("matching", 1800, 3900), *window_symbol("matching", 1800, 3900),
                   *gap("distinct", 1800, 7800), *window_symbol("distinct", 1800, 7800, division=.25)])
    rows = recognize_plan(doc, RULES)["door_assemblies"]
    assert len(rows) == 3
    candidates = {row["source_entity_ids"][0].split("-")[0]: row for row in rows}
    tagged, match, other = (candidates[key] for key in ("tagged", "matching", "distinct"))
    assert tagged["opening_type"] == match["opening_type"] == kind
    assert match["graphic_evidence"]["panel_count"] == 3
    assert match["graphic_evidence"]["matched_tagged_template"] == {
        "opening_ids": [tagged["id"]], "tag_source_entity_ids": ["tagged-tag"]}
    assert "matched_tagged_template" not in other["graphic_evidence"]


def test_tag_from_another_source_plane_does_not_change_window_type():
    frame = window_symbol("glazing", 1800, tag="Full-height glazing")
    frame[-1]["position"]["z"] = 3000
    result = recognize_plan(drawing([*gap("glazing", 1800), *frame]), RULES)
    window, = result["door_assemblies"]
    assert window["opening_type"] == "window"
    assert "explicit_tags" not in window["graphic_evidence"]


def test_exterior_rectangles_are_source_reference_candidates():
    doc = drawing([rect("perimeter", "floor slab", 0, 0, 8200, 6200),
                   rect("trim-a", "door graphics", 600, -340, 760, -220),
                   rect("trim-b", "door graphics", 1800, -340, 1960, -220),
                   rect("inside", "door graphics", 1800, 220, 1960, 340),
                   rect("material", "wall", 500, 1500, 4500, 1700)])
    cls = classify_document(doc, RULES)
    result = cls["automatic_plan"]
    assert {tuple(row["source_entity_ids"]) for row in result["facade_reference_candidates"]} == {
        ("trim-a",), ("trim-b",)}
    assert all(not {"trim-a", "trim-b"} & set(row["source_entity_ids"]) for row in result["door_assemblies"])
    decisions = {"layer_mapping": {
        "door graphics": {"category": "opening", "height_mm": 2100, "footprint_confirmed": True},
        "wall": {"category": "architectural_wall", "height_mm": 3000, "footprint_confirmed": True},
        "floor slab": {"category": "reference"}},
        "object_overrides": {"inside": {"category": "reference", "reason": "Review only"}}}
    assert not {"trim-a", "trim-b"} & {row["id"] for row in opening_height_targets(doc, cls, decisions)}
    payload = prepare_model(doc, cls, decisions)
    assert not payload["blockers"], payload["blockers"]
    assert {row["source_entity_id"] for row in payload["final_source_accounting"]["records"]
            if row["status"] == "facade_reference_candidate"} == {"trim-a", "trim-b"}


def _prepared_door():
    doc = drawing([*gap("short", 950, short=True), *door_symbol("short", 950)])
    cls = classify_document(doc, RULES)
    door, = [row for row in cls["automatic_plan"]["door_assemblies"] if row["opening_type"] == "door"]
    decisions = {"layer_mapping": {
        "wall": {"category": "architectural_wall", "height_mm": 3000, "footprint_confirmed": True}},
        "object_overrides": {door["id"]: {
            "category": "opening", "reason": "Audited swing assembly", "height_mm": 2100,
            "footprint_confirmed": True, "primary_source_layer": door["source_layer"]}}}
    return doc, cls, door, decisions


def test_short_jamb_and_return_wall_remain_with_lintel():
    doc, cls, door, decisions = _prepared_door()
    payload = prepare_model(doc, cls, decisions)
    assert not payload["blockers"], payload["blockers"]
    unit = payload["opening_audit"][0]["wall_unit"]
    assert unit["status"] == "preserved"
    assert unit["opening_id"] == door["id"]
    assert set(unit["adjacent_wall_source_entity_ids"]) == {"short-left", "short-right"}
    lintel, = [row for row in payload["groups"] if row.get("opening_part_role") == "lintel"]
    assert lintel["base_z_mm"] == 2100 and lintel["height_mm"] == 900
    assert shape_of(lintel).equals(box(0, -100, 950, 100))
    right, = [row for row in payload["groups"] if row["source_entity_ids"] == ["short-right"]]
    assert shape_of(right).covers(box(1050, -400, 1250, -280))


def test_overtrim_blocks_before_removing_short_jamb():
    doc, cls, door, decisions = _prepared_door()
    from dwg_semantic.core.primitives import encode_polygon

    decisions["object_overrides"][door["id"]]["footprint"] = encode_polygon(box(-100, -100, 950, 100))
    payload = prepare_model(doc, cls, decisions)
    issue, = [row for row in payload["blockers"] if row["code"] == "opening_wall_unit_incomplete"]
    assert issue["opening_id"] == door["id"]
    assert set(issue["adjacent_wall_source_entity_ids"]) == {"short-left", "short-right"}
    assert any(row["reason"] == "clearance_extends_past_measured_throat" for row in issue["failures"])
    assert any(shape_of(row).equals(box(-80, -100, 0, 100)) for row in payload["groups"])


def test_late_clipping_and_missing_lintel_are_reported_together(monkeypatch):
    from dwg_semantic.geometry import source_gap_material
    real = source_gap_material.reconcile_derived_opening_material

    def clip(groups, openings):
        groups, audit = real(groups, openings)
        return [group for group in groups if group.get("opening_part_role") != "lintel"
                and group["source_entity_ids"] != ["short-right"]], audit

    monkeypatch.setattr(source_gap_material, "reconcile_derived_opening_material", clip)
    doc, cls, door, decisions = _prepared_door()
    payload = prepare_model(doc, cls, decisions)
    issue, = [row for row in payload["blockers"] if row["code"] == "opening_wall_unit_incomplete"]
    assert issue["opening_id"] == door["id"]
    assert {row["role"] for row in issue["failures"]} == {"jamb_or_return", "lintel"}
    assert set(issue["adjacent_wall_source_entity_ids"]) == {"short-left", "short-right"}

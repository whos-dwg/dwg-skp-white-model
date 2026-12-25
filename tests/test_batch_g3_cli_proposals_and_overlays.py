import json
import os

import pytest
from PIL import Image
from shapely.geometry import box

from dwg_semantic.core.primitives import json_sha256
from dwg_semantic.geometry.mesh_union import shape
from dwg_semantic.modeling.delivery_overlay import render_delivery_overlay
from dwg_semantic.workflow.pipeline import _read, _write, approve_job, build_job, main, review_job

from test_batch_g2_slab_and_qa_fixes import base_job, source_line, source_ring
from test_slab_modeling import decisions, footprint, system, zone


def ring_edges(prefix, encoded, layer="Plan", z=0):
    ring = encoded["outer"]
    return [source_line(f"{prefix}-{i}", [*a, z], [*b, z], layer)
            for i, (a, b) in enumerate(zip(ring, ring[1:] + ring[:1]))]


def fixture_job(tmp_path):
    outline = footprint()
    void = footprint(1500, 1500, 700, 650)
    shaft = footprint(3500, 2500, 450, 400)
    drop = footprint(6100, 1300, 1400, 1400)
    lift = footprint(5200, 4100, 1450, 1450)
    stairs = footprint(7400, 4100, 1600, 2600)
    a, b, c, d = shaft["outer"]
    outer = ring_edges("outer", outline, "Envelope")
    column = source_ring("column", footprint(9550, 7550, 450, 450))
    loose_outline = {**source_ring("loose-outline", footprint(12800, 500, 3200, 4200)), "layer": "Loose geometry"}
    balcony = footprint(10000, 1000, 1700, 2300)
    entities = [*outer, column, *ring_edges("balcony", balcony, "Balcony edge")[:3],
                source_ring("void", void), *ring_edges("shaft", shaft),
                source_line("x1", a, c), source_line("x2", b, d),
                *ring_edges("drop", drop),
                {"entity_id": "drop-note", "type": "TEXT", "layer": "Notes", "text": "降板 H-0.200",
                 "position": {"x": 6700, "y": 1700, "z": 0}},
                source_ring("lift", lift), source_ring("stairs", stairs), loose_outline]
    job, document, config = base_job(tmp_path, entities)
    config["layer_mapping"]["Loose geometry"] = {"category": "column", "footprint_confirmed": False}
    _write(job / "decisions.json", config)
    automatic = {
        "columns": [{"id": "recognized-column", "source_entity_ids": ["column"], "footprint": footprint(9550, 7550, 450, 450)}],
        "door_assemblies": [{"id": "door", "source_entity_ids": ["outer-0"],
                             "clearance_footprint": footprint(600, 0, 900, 200)}],
        "layer_conflict_requests": [{"id": "mixed", "source_entity_ids": ["outer-2"]}],
        "slab_openings": {
            "elevator_shafts": [{"id": "lift", "source_entity_ids": ["lift"], "footprint": lift,
                                 "kind": "elevator_shaft", "source_plane_z_mm": 0}],
            "staircase_openings": [{"id": "stair", "source_entity_ids": ["stairs"], "footprint": stairs,
                                    "kind": "whole_stair_enclosure", "source_plane_z_mm": 0}],
        },
    }
    classification = {"automatic_plan": automatic, "components": {"curtain_envelopes": [
        {"id": "envelope", "source_entity_ids": [row["entity_id"] for row in outer]}]}}
    _write(job / "classification.json", classification)
    return job, document, classification, config


def test_proposal_traces_balcony_and_lists_all_holes_and_drop(tmp_path, capsys):
    job, _, _, _ = fixture_job(tmp_path)
    output = tmp_path / "提案"
    assert main(["propose-slab", str(job), "--output", str(output), "--summary"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["counts"] == {"perimeters": 1, "penetrations": 4, "drop_zones": 1}
    proposal = _read(output / "slab-proposal.json")
    slab, = proposal["slabs"]
    expected = box(0, 0, 10000, 8000).union(box(10000, 1000, 11700, 3300))
    assert shape(slab["footprint"]).equals(expected)
    assert "balcony-0" in slab["source_entity_ids"]
    assert [row["id"] for row in slab["penetrations"]] == ["H01", "H02", "H03", "H04"]
    assert all(row["candidate_id"].startswith("SLAB-PENETRATION:") for row in slab["penetrations"])
    atrium, shaft, lift, stair = slab["penetrations"]
    assert "enclosed_interior_void" in atrium["kinds"]
    assert "x_marked_penetration" in shaft["kinds"] and {"x1", "x2"} <= set(shaft["source_entity_ids"])
    assert shaft["area_mm2"] == 450 * 400
    assert "elevator_shaft" in lift["kinds"] and "whole_stair_enclosure" in stair["kinds"]
    drop, = slab["drop_zones"]
    assert drop["annotation_source_ids"] == ["drop-note"]
    assert set(drop["source_entity_ids"]) == {f"drop-{i}" for i in range(4)}
    checklist = (output / "slab-proposal.md").read_text(encoding="utf-8")
    assert all(f"H{i:02d}" in checklist for i in range(1, 5))
    assert not (job / "approval.json").exists()

    alias = tmp_path / "alias"
    assert main(["slab-review", str(job), "--propose", "--output", str(alias), "--summary"]) == 0
    assert _read(alias / "slab-proposal.json") == proposal
    assert json.loads(capsys.readouterr().out)["counts"] == result["counts"]
    patch = output / "slab-proposal.decisions.json"
    assert _read(patch) == proposal["decisions"]
    assert main(["edit-decisions", str(job), "--patch-json", str(patch), "--summary"]) == 0
    draft = _read(job / "decisions.json")["slabs"]
    assert draft["confirmed_scope"] is False and not (job / "approval.json").exists()
    assert [row["id"] for row in draft["systems"][0]["openings"]] == ["H01", "H02", "H03", "H04"]


@pytest.mark.parametrize("curtain_z", [0, 120])
def test_perimeter_uses_wall_and_column_faces_without_bridging_source_planes(tmp_path, curtain_z):
    from dwg_semantic.modeling.slab_proposal import prepare_proposal

    material = {
        "west": footprint(0, 0, 200, 4000),
        "south": footprint(200, 0, 4800, 200),
        "north": footprint(200, 3800, 4550, 200),
        "corner": footprint(4750, 3700, 250, 300),
        "isolated": footprint(7200, 6200, 500, 500),
    }
    facade = source_line("glass", (5000, 200, curtain_z), (5000, 3700, curtain_z))
    _, document, config = base_job(tmp_path, [facade, *(source_ring(key, area) for key, area in material.items())])
    rows = {key: {"id": key, "source_entity_ids": [key], "footprint": area} for key, area in material.items()}
    classification = {"automatic_plan": {
        "wall_materials": [rows[key] for key in ("west", "south", "north")],
        "columns": [rows[key] for key in ("corner", "isolated")],
        "slab_openings": {},
    }, "components": {"curtain_envelopes": [{"source_entity_ids": ["glass"]}]}}
    proposal = prepare_proposal(document, classification, config, {})
    if curtain_z:
        assert proposal["status"] == "no_closed_perimeter" and not proposal["slabs"]
    else:
        slab, = proposal["slabs"]
        assert shape(slab["footprint"]).equals(box(0, 0, 5000, 4000))
        assert {"west", "south", "north", "corner", "glass"} <= set(slab["source_entity_ids"])
        assert "isolated" not in slab["source_entity_ids"]


def test_penetration_with_pinched_precision_keeps_all_parts(tmp_path):
    from dwg_semantic.core.primitives import encode_polygon
    from dwg_semantic.modeling.slab_proposal import prepare_proposal

    narrow = box(2000, 2000, 2500, 2600).union(box(2550, 2000, 3000, 2600))
    narrow = narrow.union(box(2500, 2300, 2550, 2300.003))
    perimeter = source_ring("perimeter", footprint())
    _, document, config = base_job(tmp_path, [perimeter])
    classification = {"components": {"curtain_envelopes": [{"source_entity_ids": ["perimeter"]}]},
                      "automatic_plan": {"slab_openings": {"staircase_openings": [
                          {"id": "stairs", "source_entity_ids": ["stairs"], "source_plane_z_mm": 0,
                           "footprint": encode_polygon(narrow)}]}}}
    proposal = prepare_proposal(document, classification, config, {})
    candidate, = proposal["slabs"][0]["penetrations"]
    assert candidate["id"] == "H01"
    assert len(candidate["footprint"]["parts"]) == 2


def test_dense_labels_index_all_candidate_ids_without_repeating(tmp_path):
    from shapely.geometry import Point

    from dwg_semantic.modeling.plan_plot import _label_grid

    labels = [(f"H{i:03d}", Point(i % 16, i // 16)) for i in range(1, 145)]
    grid_labels, index_rows, *_ = _label_grid(labels)
    assert len(grid_labels) <= 64
    assert sorted(word for row in index_rows for word in row.split() if len(word) >= 4) == [key for key, _ in labels]


def assert_png(path, minimum_colors=12):
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        assert image.format == "PNG" and image.width > 1000 and image.height > 500
        assert len(image.getcolors(maxcolors=1_000_000)) > minimum_colors


def test_render_preview_headless_from_current_plan(tmp_path, capsys):
    job, document, classification, config = fixture_job(tmp_path)
    from dwg_semantic.geometry.slabs.slab_modeling import prepare_slabs
    from test_slab_modeling import document as slab_source

    config_slabs = decisions(system(assembly_mode="whole_uniform_thickness", zones=[zone(top_z_mm=-300)],
                                    openings=[{"id": "cut", "source_entity_ids": ["opening"],
                                               "footprint": footprint(4500, 4500, 800, 800),
                                               "applies_to_system_id": "floor"}]),
                             system("upper", role="overhead", default_top_z_mm=3000))
    slab_result = prepare_slabs(slab_source(), config_slabs)
    assert not slab_result["blockers"], slab_result["blockers"]
    groups = slab_result["groups"] + [
        {"id": "lintel", "mode": "solid_extrusion", "category": "architectural_wall",
         "base_z_mm": 2100, "height_mm": 800, **footprint(1500, 0, 1500, 200)},
        {"id": "column", "mode": "solid_extrusion", "category": "column",
         "base_z_mm": 0, "height_mm": 2800, **footprint(0, 0, 450, 450)},
    ]
    _write(job / "model.plan.json", {
        "document_digest": json_sha256(document), "classification_digest": json_sha256(classification),
        "decisions_digest": json_sha256(config), "groups": groups,
    })
    output = tmp_path / "preview"
    assert main(["render-preview", str(job), "--output", str(output), "--3d", "--hide-overhead", "--summary"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["group_count"] == len(groups) - 1
    assert result["candidate_counts"]["penetrations"] == 4
    assert_png(output / "preview-plan-overlay.png")
    assert_png(output / "preview-3d-white.png", minimum_colors=3)
    import matplotlib
    assert matplotlib.get_backend().lower() == "agg"
    assert not (job / "approval.json").is_file()

    _write(job / "decisions.json", {**config, "default_height_mm": 3100})
    assert main(["render-preview", str(job), "--output", str(output), "--3d", "--summary"]) == 2
    assert json.loads(capsys.readouterr().err)["status"] == "error"


def native_job(tmp_path):
    shaft = footprint(4600, 4100, 500, 500)
    drop = footprint(2000, 1400, 2500, 2000)
    entities = [source_ring("edge", footprint()), source_ring("shaft", shaft), source_ring("drop", drop)]
    job, document, config = base_job(tmp_path, entities)
    config["slabs"] = decisions(system(assembly_mode="whole_uniform_thickness", source_entity_ids=["edge"],
                                        boundary_source_layers=["Plan"], annotation_source_ids=[],
                                        zones=[zone(footprint=drop, source_entity_ids=["drop"], annotation_source_ids=[],
                                                    top_z_mm=-200)],
                                        openings=[{"id": "H01", "applies_to_system_id": "floor",
                                                   "source_entity_ids": ["shaft"], "footprint": shaft}]))
    _write(job / "decisions.json", config)
    return job, document, config, shaft, drop


def test_overlay_reports_filled_cut_shrunk_drop_and_missing_wall(tmp_path):
    _, document, config, shaft, drop = native_job(tmp_path)
    from copy import deepcopy
    from dwg_semantic.geometry.slabs.slab_modeling import prepare_slabs
    from dwg_semantic.modeling.plan_previews import _face_triangles
    mutated = deepcopy(config["slabs"])
    mutated["systems"][0]["openings"] = []
    mutated["systems"][0]["zones"][0]["footprint"] = footprint(2000, 1400, 2000, 2000)
    modeled = prepare_slabs(document, mutated)
    assert not modeled["blockers"], modeled["blockers"]
    saved, = modeled["groups"]
    triangles = [triangle for face in saved["faces"] for triangle in _face_triangles(face["outer"], face["holes"])]
    overlay = render_delivery_overlay((document, {}, config, {}), {},
                                      [{"id": saved["id"], "triangles": triangles}],
                                      [(saved, shape(saved))], tmp_path / "damaged.skp")
    assert overlay["source_counts"]["holes"] == 1 and overlay["reopened_counts"]["holes"] == 0
    assert overlay["coverage"]["holes"][0]["filled_area_mm2"] == pytest.approx(shape(shaft).area)
    assert overlay["coverage"]["drop_zones"][0]["uncovered_area_mm2"] == pytest.approx(shape(drop).area - 4e6)
    wall, = overlay["coverage"]["walls"]
    assert wall["uncovered_area_mm2"] == wall["source_area_mm2"]
    assert overlay["reopened_counts"]["walls"] == 0
    assert_png(tmp_path / "damaged.delivery_overlay.png")


def test_hosted_clearance_requires_readback_host_and_correct_height(tmp_path):
    _, document, config = base_job(tmp_path)
    opening = footprint(900, 0, 900, 200)
    audited = [{"id": "clear", "clearance_footprint": opening, "base_z_mm": 0, "height_mm": 2100},
               {"id": "partially_filled", "clearance_footprint": opening, "base_z_mm": 0, "height_mm": 2350},
               {"id": "missing_host", "clearance_footprint": footprint(4800, 0, 900, 200),
                "base_z_mm": 0, "height_mm": 2100}]
    lintel = {"id": "lintel", "category": "architectural_wall", "mode": "solid_extrusion",
              "base_z_mm": 2100, "height_mm": 900, **opening}
    overlay = render_delivery_overlay((document, {}, config, {}), {"opening_audit": audited}, [],
                                      [(lintel, shape(lintel))], tmp_path / "clearance.skp")
    clear, filled, missing = overlay["coverage"]["hosted_openings"]
    assert clear["host_present"] and clear["clear_through_design_height"]
    assert filled["host_present"] and filled["uncovered_area_mm2"] == shape(opening).area
    assert not missing["host_present"] and not missing["clear_through_design_height"]
    assert overlay["reopened_counts"]["hosted_openings"] == 1


@pytest.mark.skipif(os.environ.get("DWG_RUN_NATIVE_TESTS") != "1", reason="Opt in to SketchUp SDK integration")
def test_build_registers_native_reopened_overlay(tmp_path):
    from dwg_semantic.workflow.pipeline import attach_slab_job
    base, _, config, _, _ = native_job(tmp_path)
    slab_config = config.pop("slabs")
    slab_config["systems"].append(system("upper", role="overhead", default_top_z_mm=3200,
                                         assembly_mode="whole_uniform_thickness", source_entity_ids=["edge"],
                                         boundary_source_layers=["Plan"], annotation_source_ids=[]))
    _write(base / "decisions.json", config)
    base_review = review_job(base)
    assert base_review["status"] == "ready_for_confirmation", base_review["blockers"]
    approve_job(base, confirmation="Synthetic base approval", expected_review=base_review["review_sha256"])
    slab_file = tmp_path / "slabs.json"
    _write(slab_file, slab_config)
    job = tmp_path / "slab-job"
    review = attach_slab_job(base, job, slab_file)
    assert review["status"] == "ready_for_confirmation", review["blockers"]
    from dwg_semantic.modeling.plan_previews import render_preview_job
    preapproval = render_preview_job(job, tmp_path / "draft-preview", white_3d=True, hide_overhead=True)
    assert preapproval["group_count"] >= 2
    approve_job(job, confirmation="Synthetic test fixture approval", expected_review=review["review_sha256"])
    destination = tmp_path / "native.skp"
    qa = build_job(job, destination)
    assert destination.is_file() and qa["all_pass"]
    assert any(row["stage"] == "reopened" for row in qa["native_lifecycle"])
    overlay = qa["delivery_overlay"]
    report = _read(job / "delivery_qa.json")
    assert report["delivery_overlay"] == overlay["path"]
    assert report["qa"]["delivery_overlay"] == overlay
    assert any(row["view"] == "delivery_overlay" and row["path"] == overlay["path"] for row in qa["previews"])
    assert overlay["source_counts"]["holes"] == overlay["reopened_counts"]["holes"] == 1
    assert overlay["reopened_counts"]["drop_zones"] == 1
    assert overlay["reopened_counts"]["walls"] == 1
    assert overlay["coverage"]["holes"][0]["filled_area_mm2"] == pytest.approx(0)
    assert overlay["coverage"]["drop_zones"][0]["uncovered_area_mm2"] == pytest.approx(0)
    assert set(row["top_z_mm"] for row in overlay["reopened_slab_top_sections"]) == {0, -200, 3200}
    assert_png(tmp_path / "native.delivery_overlay.png")

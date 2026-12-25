"""Standalone sync plans through production Ruby in an isolated adapter.

The embedded Ruby process has synthetic SketchUp entities and forbids starting
the bridge listener. It never connects to either live application.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from test_sync_cli import bind_case, make_plan, read_json, write_json
from test_route_preflight import approve, bind_intent, evidence, health, now


def make_bridge_plan(tmp_path, capsys, compound):
    case = bind_case(tmp_path, compound=compound)
    job = case["job"]
    picked = read_json(case["selection"])
    if compound:
        # The CLI requires native INSERT placement evidence. Exercise the
        # compound planner with its explicit synthetic wall-system scope here.
        from dwg_semantic.live_repair import build_live_repair_plan, pack_live_repair_plan, seal_live_repair_plan
        from dwg_semantic.live_cad_geometry import selection_geometry_signature
        plan = build_live_repair_plan(read_json(job / "document.json"), picked, case["state"],
            action="replace_from_cad", live_cad_geometry=True, wall_system_scope=read_json(case["scope"]))
        plan["source"]["sync_selection"] = {
            "selection_snapshot": picked, "geometry_signature": selection_geometry_signature(picked),
        }
        path = write_json(tmp_path / "plan.json", pack_live_repair_plan(seal_live_repair_plan(plan)))
        return case, path, plan
    sha = read_json(job / "document.json")["intake"]["source_sha256"]
    write_json(job / "decisions.json", {"source_sha256": sha, "layer_mapping": {}})
    write_json(job / "model.plan.json", {"groups": []})
    approve(job)
    bind_intent(job, case["state"])
    case["bridge_health"] = health()
    case["cad_context"] = {
        "observed_at_utc": now(), "document": {"path": str(case["source"])},
        "context": {"active_space_code": 1, "block_editor": False, "refedit_name": "", "command_active": 0},
        "placement_read": True,
        "placements": [{"handle": row["handle"], "owner_block": "*Model_Space"} for row in picked["objects"]],
    }
    path, plan = make_plan(case, tmp_path, capsys, evidence_args=evidence(case))
    return case, path, plan


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/native_safety"))
from test_native_safety_contract import run_ruby


@pytest.mark.parametrize("compound", [False, True], ids=["single-live-wall", "compound-wall-system"])
def test_sync_observation_hash_is_accepted_by_production_ruby_and_commits_once(tmp_path, capsys, compound):
    case, path, plan = make_bridge_plan(tmp_path, capsys, compound)
    observation = plan["source"]["sync_selection"]
    assert observation["selection_snapshot"] == read_json(case["selection"])
    envelope = read_json(path)
    assert set(envelope) == {"schema", "plan_sha256", "body_json"}
    canonical = json.loads(envelope["body_json"])
    assert canonical["source"]["sync_selection"] == observation

    result = run_ruby({"snapshot": case["state"], "plan": envelope, "production_create": True})
    assert result["accepted"] is True, result
    assert result["operations"] == ["start", "commit"], result
    receipt = result["receipt"]
    assert receipt["status"] == "applied" and receipt["verified"] is True
    assert receipt["plan_sha256"] == plan["plan_sha256"]
    assert receipt["model_saved"] is False and receipt["new_skp_created"] is False
    assert len(receipt["removed"]) == len(plan["targets"])
    assert len(receipt["created"]) == len(plan["create"])
    assert all(row["manifold"] and row["volume_mm3"] > 0 for row in receipt["created"])
    assert result["selection_entity_ids"] == [row["entity_id"] for row in receipt["created"]]
    assert not (tmp_path / "current.skp").exists()


@pytest.mark.parametrize("compound", [False, True], ids=["single-live-wall", "compound-wall-system"])
def test_production_ruby_rejects_changed_full_observation_before_starting_operation(tmp_path, capsys, compound):
    case, path, _ = make_bridge_plan(tmp_path, capsys, compound)
    changed = read_json(path)
    body = json.loads(changed["body_json"])
    # This field is inside the new full observation, rather than the older
    # live_cad_revision overlay. Ruby must enforce the complete canonical body.
    body["source"]["sync_selection"]["selection_snapshot"]["objects"][0]["handle"] = "TAMPERED"
    changed["body_json"] = json.dumps(body, ensure_ascii=False)
    result = run_ruby({"snapshot": case["state"], "plan": changed, "production_create": True})
    assert result["accepted"] is False, result
    assert result["code"] == "PLAN_DIGEST_MISMATCH", result
    assert result["operations"] == [], result
    assert not (tmp_path / "current.skp").exists()

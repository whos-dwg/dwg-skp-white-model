"""Exercise single-step CLI through real planners, transport and apply guards."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from dwg_semantic.core.live_plan_contract import unwrap_live_repair_plan
from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.intake import cad_model, cad_selection
from dwg_semantic.native import sketchup_live
from dwg_semantic.sync import route_preflight, single_step
from dwg_semantic.workflow import sync_cli
from test_live_cad_geometry import cad
from test_model_sync import case, native, poly
from test_multi_window_session_auth import ResponseSocket, _registration
from test_route_preflight import approve, bind_intent, health
from test_saved_source_incremental_sync import saved_case


@pytest.fixture
def native_workspace(tmp_path, monkeypatch):
    """Use synthetic CAD/SKP state with real job approval and on-disk artifacts."""
    token = "ab" * 32
    port = 53997
    session_dir = tmp_path / "sessions"
    session_dir.mkdir()
    _registration(session_dir, os.getpid(), port, token)
    monkeypatch.setenv("DWG_SKP_SESSION_DIR", str(session_dir))

    class Clock(datetime):
        delay = timedelta()

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + cls.delay

    for module in (single_step, cad_selection, cad_model, route_preflight):
        monkeypatch.setattr(module, "datetime", Clock)

    def setup(kind):
        if kind == "saved":
            state, cad_database = saved_case(tmp_path)
        else:
            state = case(tmp_path)
            cad_database = native(state, [poly("W1", 0, 2500), *state["raw"]["entities"][1:]])
        count = 0 if kind == "empty" else 1
        cad_database["selection_count"] = count
        job = tmp_path / "job"
        job.mkdir()
        _write(job / "document.json", state["doc"])
        _write(job / "rules.json", {})
        _write(job / "decisions.json", {"source_sha256": state["doc"]["intake"]["source_sha256"],
                                        "layer_mapping": {}})
        _write(job / "model.plan.json", {"groups": []})
        approve(job)
        live = bind_intent(job, state["live"])
        live["model"]["path"] = str(tmp_path / "open.skp")
        live["geometry_read"] = False
        captures, applies = [], []
        fixture = SimpleNamespace(job=job, port=port, token=token, clock=Clock, captures=captures,
                                  applies=applies, changed=False, cad_database=cad_database)

        def timestamp():
            return Clock.now(timezone.utc).isoformat()

        def context(path, handles=()):
            assert Path(path) == state["source"]
            return {"document": {"path": str(path)}, "selection_count": count,
                    "observed_at_utc": timestamp(), "placements": [
                        {"handle": handle, "owner_block": "*Model_Space"} for handle in handles],
                    "context": {"active_space_code": 1, "block_editor": False,
                                "refedit_name": "", "command_active": 0}}

        def capture_model(document, path, *, allow_pickfirst):
            assert document["intake"] == state["doc"]["intake"]
            captures.append(("model", allow_pickfirst))
            value = deepcopy(cad_database)
            if fixture.changed:
                value["native_extract"]["entities"][0] = poly("W1", 0, 2200)
            value["observed_at_utc"] = timestamp()
            _write(path, value)
            return value

        def run_selection(command, **_):
            assert Path(command[3]).name == "ReadActiveSelection2026.ps1"
            assert Path(command[5]) == state["source"]
            captures.append(("selection", False))
            size = 2200 if fixture.changed else 2500
            value = cad([[0, 0], [size, 0], [size, 200], [0, 200]])
            value["document"]["path"] = str(state["source"])
            value["observed_at_utc"] = timestamp()
            _write(Path(command[7]), value)
            return SimpleNamespace(returncode=0)

        def respond(request):
            method = request["method"]
            params = request["params"]
            if method == "health":
                assert "auth_token" not in request
                data = {"pid": os.getpid(), "port": port, "auth_required": True,
                        "supported_operations": ["capabilities"]}
            else:
                assert request["auth_token"] == token
                if method == "capabilities":
                    data = {**health(), "observed_at_utc": timestamp(), "saved_source_advance_version": "1.0",
                            "component_index_version": "1.0"}
                elif method.startswith("inspect_white_model"):
                    data = {**live, "observed_at_utc": timestamp(), "auth_token": token}
                    if method == "inspect_white_model_local":
                        data["local_read"] = {
                            "schema": "dwg-skp-local-read-v1", "query": params["query"],
                            "bounds_xy_mm": [0, 0, 40000, 4000], "inventory_sha256": "c" * 64,
                            "entity_ids": [row["entity_id"] for row in live["entities"]],
                            "protected_entity_ids": []}
                elif method == "apply_live_repair":
                    plan = unwrap_live_repair_plan(params["plan"])
                    applies.append(params)
                    current = params.get("current_cad_model")
                    if current:
                        current_time = datetime.fromisoformat(current["observed_at_utc"])
                        assert (Clock.now(timezone.utc) - current_time).total_seconds() < 30
                    data = {"schema": "dwg-skp-live-repair-receipt-v1", "status": "applied", "verified": True,
                            "plan_sha256": plan["plan_sha256"], "action": plan["action"], "model_saved": False,
                            "new_skp_created": False, "token": token, "note": f"echo {token}"}
                    if advance := plan["source"].get("saved_source_advance"):
                        data.update(active_source_sha256=advance["current_sha256"],
                                    active_source_version_guid=advance["version_guid"])
                else:
                    raise AssertionError(method)
            return {"ok": True, "request_id": request["request_id"], "data": data}

        def connect(address, timeout):
            assert address == (sketchup_live.DEFAULT_HOST, port)
            return ResponseSocket(respond)

        monkeypatch.setattr(sketchup_live.socket, "create_connection", connect)
        monkeypatch.setattr(cad_selection, "os", SimpleNamespace(name="nt"))
        monkeypatch.setattr(cad_selection, "shutil", SimpleNamespace(which=lambda program: program))
        monkeypatch.setattr(cad_selection, "subprocess",
                            SimpleNamespace(run=run_selection, CREATE_NO_WINDOW=0, TimeoutExpired=TimeoutError))
        monkeypatch.setattr(single_step, "capture_model", capture_model)
        monkeypatch.setattr(single_step, "capture_cad_context", context)
        monkeypatch.setattr(route_preflight, "capture_cad_context", context)
        return fixture

    return setup


def _run(fixture, *args):
    return sync_cli.main(["sync", str(fixture.job), *args])


def _artifacts(fixture, suffix):
    return list((fixture.job / ".sync-runs").glob(f"*-{suffix}.json"))


@pytest.mark.parametrize("confirmation,expected", [
    ("--dry-run", "dry_run"), ("--yes", "applied"), ("y", "applied"), ("n", "cancelled"), ("pipe", "cancelled"),
])
def test_live_pickfirst_routes_to_selection_and_confirms_once(native_workspace, monkeypatch, capsys, confirmation, expected):
    fixture = native_workspace("picked")
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return confirmation

    monkeypatch.setattr(sync_cli.sys, "stdin", SimpleNamespace(isatty=lambda: confirmation != "pipe"))
    monkeypatch.setattr("builtins.input", answer)
    flag = [confirmation] if confirmation.startswith("--") else []
    assert _run(fixture, "--live-cad-geometry", "--auto-match-position", *flag) == 0
    console = capsys.readouterr()
    assert expected in console.out and "模式 局部" in console.out and "修改 1" in console.out
    assert ("[y/N]" in "".join(prompts)) is (confirmation in {"y", "n"})
    assert fixture.captures == [("selection", False)] * (2 if expected == "applied" else 1)
    assert len(fixture.applies) == (1 if expected == "applied" else 0)
    plan_path, = _artifacts(fixture, "plan")
    assert set(_read(plan_path)) == {"schema", "body_json", "plan_sha256"}
    receipt_paths = _artifacts(fixture, "receipt")
    if expected == "applied":
        receipt_path, = receipt_paths
        assert _read(receipt_path)["plan_sha256"] == _read(plan_path)["plan_sha256"]
        assert _read(receipt_path)["model_saved"] is False
    else:
        assert not receipt_paths
    for artifact in [plan_path, *receipt_paths]:
        assert fixture.token not in artifact.read_text(encoding="utf-8")
        assert '"auth_token"' not in artifact.read_text(encoding="utf-8")
        assert '"token"' not in artifact.read_text(encoding="utf-8")
    assert fixture.token not in console.out + console.err


@pytest.mark.parametrize("kind,args,allow_pickfirst,upgrades", [
    ("empty", (), False, False), ("picked", ("--mode", "model"), True, False),
    ("saved", (), True, True), ("saved", ("--mode", "selection"), True, True),
])
def test_full_routes_cover_empty_explicit_mode_and_saved_source(native_workspace, capsys, kind, args, allow_pickfirst, upgrades):
    fixture = native_workspace(kind)
    assert _run(fixture, "--yes", "--port", str(fixture.port), *args) == 0
    assert fixture.captures == [("model", allow_pickfirst)] * 2
    assert len(fixture.applies) == 1
    plan = unwrap_live_repair_plan(_read(_artifacts(fixture, "plan")[0]))
    assert bool(plan["source"].get("saved_source_advance")) is upgrades
    assert len(_artifacts(fixture, "receipt")) == 1
    output = capsys.readouterr().out
    assert "模式 整模" in output
    assert ("Ctrl+S 升級整模 是" in output) is upgrades


@pytest.mark.parametrize("kind", ["picked", "empty"])
@pytest.mark.parametrize("changed", [False, True])
def test_slow_confirmation_rechecks_exact_reviewed_plan(native_workspace, monkeypatch, capsys, kind, changed):
    fixture = native_workspace(kind)

    def confirm(prompt):
        assert "[y/N]" in prompt
        fixture.clock.delay = timedelta(seconds=45)
        fixture.changed = changed
        return "y"

    monkeypatch.setattr(sync_cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", confirm)
    flags = ["--live-cad-geometry", "--auto-match-position"] if kind == "picked" else []
    assert _run(fixture, *flags) == (2 if changed else 0)
    console = capsys.readouterr()
    assert "確認已超過快照更新門檻" in console.out
    assert len(fixture.captures) == 2
    plan_path, = _artifacts(fixture, "plan")
    if changed:
        assert "已改變" in console.err
        assert not fixture.applies and not _artifacts(fixture, "receipt")
    else:
        applied, = fixture.applies
        assert applied["plan"] == _read(plan_path)
        assert applied["confirmation_sha256"] == _read(plan_path)["plan_sha256"]
        assert len(_artifacts(fixture, "receipt")) == 1

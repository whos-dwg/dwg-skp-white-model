import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from shapely.geometry import LineString, box

from dwg_semantic import cad_model, cad_reader, intake, live_repair, model_sync, modeling
from dwg_semantic import native_preflight, sketchup_live, skp_native, workflow_io
from dwg_semantic.classifier import _segment_distance
from dwg_semantic.geometry import Segment, segment_parallel_distance
from test_intake import line
from test_live_repair import document, live_entity, selection, snapshot
from test_live_transport_deadlines import receipt


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("points, expected", [
    (((0, 0), (10, 10), (0, 2), (8, 10)), 2**0.5),
    (((0, 0), (10, 10), (0, 10), (10, 0)), 0),
    (((0, 0), (10, 10), (4, 4), (12, 12)), 0),
    (((0, 0), (10, 10), (10, 10), (11, 1)), 0),
    (((0, 0), (0, 0), (1, -1), (1, 1)), 1),
])
def test_segment_distance_uses_real_intersection(points, expected):
    a, b, c, d = points
    assert _segment_distance(Segment(a, b), Segment(c, d)) == pytest.approx(expected)


def test_parallel_distance_handles_degenerate_projection():
    a, b = Segment((0, 0), (10, 0)), Segment((3, 0), (3, 4))
    assert segment_parallel_distance(a, b) == (2, 0)
    assert segment_parallel_distance(a, Segment((0, 0), (0, 0))) == (float("inf"), 0)


def test_paired_wall_sides_skip_degenerate_lines(monkeypatch):
    base = {"type": "LINE", "layer": "Walls"}
    rows = [{**base, "entity_id": name, "handle": name, "start": start, "end": end}
            for name, start, end in [("a", [0, 0], [3000, 0]),
                                     ("zero", [0, 0], [0, 0]),
                                     ("b", [0, 200], [3000, 200])]]
    monkeypatch.setattr(modeling, "_linework", lambda row: [LineString([row["start"], row["end"]])])
    plan = modeling.prepare_model({"entities": rows}, {}, {"layer_mapping": {
        "Walls": {"category": "architectural_wall", "height_mm": 3200, "thickness_mm": 200},
    }})
    assert len(plan["groups"]) == 1
    assert plan["groups"][0]["area_mm2"] == 600000
    assert plan["groups"][0]["source_handles"] == ["a", "b"]


@pytest.mark.parametrize("parse", [modeling._number, live_repair._number])
def test_boolean_is_not_a_number(parse):
    assert parse("20", "height", positive=True) == 20
    with pytest.raises(ValueError):
        parse(True, "height", positive=True)
    with pytest.raises(ValueError):
        parse(False, "height")


def test_intake_rejects_boolean_geometry_and_retains_native_identity(tmp_path):
    assert intake._unit(True) is None
    source = tmp_path / "圖面.json"
    entity = line()
    entity.update(start=[True, 2, 0], length=True, closed=False)
    source.write_text(json.dumps({
        "units": "cm", "entities": [entity],
        "database": {"fingerprint_guid": "fingerprint", "version_guid": "revision"},
    }), encoding="utf-8")
    result = intake.extract_document(source, output_dir=tmp_path / "out")
    assert "boolean_geometry_value" in result["intake"]["blockers"]
    assert result["entities"][0]["start"][0] is True
    assert result["entities"][0]["length"] is True
    assert result["intake"]["fingerprint_guid"] == "fingerprint"
    assert result["intake"]["version_guid"] == "revision"
    lisp = intake._trusted_netload(tmp_path / "讀取器.dll", tmp_path)
    assert "讀取器.dll" in lisp and "\\u" not in lisp


def test_live_axes_tolerate_noise_but_reject_scale():
    state = snapshot()
    axes = state["root"]["world_transform"]
    axes["xaxis"] = [1 + 1e-10, 2e-10, 0]
    live_repair._validate_snapshot(state)
    axes["xaxis"][0] = 1 + 1e-8
    with pytest.raises(live_repair.LiveRepairError, match="根群組"):
        live_repair._validate_snapshot(state)


def test_live_footprint_skips_numerical_seam_triangles():
    polygon = live_repair._actual_footprint({"bottom_triangles_mm": [
        [[0, 0], [10, 0], [10, 10]], [[0, 0], [10, 10], [0, 10]],
        [[10, 10], [10.01, 10], [10, 10 + 1e-11]],
    ]})
    assert polygon.equals(box(0, 0, 10, 10))


def test_add_missing_accessory_needs_explicit_height_even_under_fixed_standard(monkeypatch):
    state = snapshot(entities=[])
    state["containers"][0]["name"] = "curtain_accessory"
    monkeypatch.setattr(live_repair, "_fixed_live_standard", lambda _: {"version": "fixture"})
    with pytest.raises(live_repair.LiveRepairError, match="明確高度"):
        live_repair.build_live_repair_plan(document(exact_door=True), selection(), state,
                                           action="add_missing", category="curtain_accessory")


@pytest.mark.parametrize("role", ["lintel", "door_lintel"])
def test_live_cad_replace_preserves_lintel_without_other_opening_metadata(monkeypatch, role):
    from dwg_semantic import live_cad_geometry

    entity = live_entity()
    entity["provenance"]["semantic_role"] = role
    monkeypatch.setattr(live_cad_geometry, "live_regions", lambda *_: [{
        "source_entity_ids": ["source::W1"], "source_handles": ["W1"],
        "polygon": box(0, 0, 200, 200), "live_cad_revision": {},
    }])
    with pytest.raises(live_repair.LiveRepairError, match="門窗分段"):
        live_repair.build_live_repair_plan(document(), selection(), snapshot([entity]),
                                           action="replace_from_cad", live_cad_geometry=True)


def test_source_handles_resolve_legacy_and_empty_sources():
    assert model_sync._source_handles({}.values()) == []
    assert model_sync._source_handles([
        {"handle": "B"}, {"handle": "legacy", "source_handle": "A"}, {}, {"source_handle": "A"},
    ]) == ["A", "B"]


def test_changed_document_does_not_leak_index_snapshot(tmp_path, monkeypatch):
    from dwg_semantic import live_workflow, sync_decisions
    from test_fixed_live_standard import add_plan

    plan = add_plan()
    plan["decision_resolution"] = {"job": str(tmp_path)}
    plan["component_index_update"] = {"document_sha256": "original"}
    plan = live_repair.seal_live_repair_plan(plan)
    path = tmp_path / "plan.json"
    workflow_io._write(path, live_repair.pack_live_repair_plan(plan))
    workflow_io._write(tmp_path / "document.json", {"edited": True})
    index = tmp_path / "index.json"
    index.write_bytes(b"previous generation")
    output = tmp_path / "receipt.json"
    monkeypatch.setattr(sync_decisions, "validate_plan_context", lambda _: None)
    monkeypatch.setattr(live_workflow, "_source_freshness", lambda _: [])
    monkeypatch.setattr(sketchup_live, "apply_live_repair_plan", lambda *_args, **_kw: receipt(plan, snapshot()))
    result = live_workflow.live_repair_apply_job(
        path, confirmation_sha256=plan["plan_sha256"], receipt_path=output)
    assert result["verified"] and result["component_index"]["status"] == "not_published"
    assert "component_index_snapshot" not in result
    assert json.loads(output.read_bytes()) == result
    assert index.read_bytes() == b"previous generation"


def test_native_initializes_once_and_terminates_at_exit(monkeypatch, tmp_path):
    api = SimpleNamespace(SUInitialize=Mock(), SUTerminate=Mock())
    atexit = Mock()
    monkeypatch.setattr(skp_native.Native, "_api", None)
    monkeypatch.setattr(skp_native.Native, "_library_path", None)
    monkeypatch.setattr(skp_native.Native, "_dll_dir", None, raising=False)
    monkeypatch.setattr(skp_native.Native, "_bind_api", lambda _: None)
    monkeypatch.setattr(skp_native.C, "CDLL", lambda _: api)
    monkeypatch.setattr(skp_native.atexit, "register", atexit)
    library = tmp_path / "SketchUpAPI.dll"
    library.touch()
    for _ in range(2):
        with skp_native.Native(library) as native:
            assert native.api is api
    api.SUInitialize.assert_called_once_with()
    api.SUTerminate.assert_not_called()
    atexit.assert_called_once_with(api.SUTerminate)


def test_native_uses_numeric_install_versions(tmp_path, monkeypatch):
    monkeypatch.delenv("SKETCHUP_API_DLL", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    for version in (9, 2021, 2026):
        library = tmp_path / "SketchUp" / f"SketchUp {version}" / "SketchUpAPI.dll"
        library.parent.mkdir(parents=True)
        library.touch()
    if os.name == "nt":
        assert skp_native.discover_library() == library
    else:
        assert skp_native.discover_library(library) == library


def test_native_transform_and_preview_use_homogeneous_scale(monkeypatch):
    transform = skp_native.Transform((ctypes.c_double * 16)(
        4, 0, 0, 0, 1, 6, 0, 0, 0, 0, 8, 0, 2, 0, 0, 2))
    api = object.__new__(skp_native.Native)
    assert api.transformed_point([1, 2, 3], transform) == pytest.approx([28.4, 6, 12])
    monkeypatch.setattr(api, "call", Mock())
    monkeypatch.setattr(api, "count", lambda *_: 1)
    mesh = Mock(return_value=[[[1, 2, 3], [2, 2, 3], [2, 3, 3]]])
    monkeypatch.setattr(api, "triangle_mesh", mesh)
    face = object()
    assert api.preview_polygons(face, transform)[0]["points"] == mesh.return_value[0]
    mesh.assert_called_once_with(face, transform)


@pytest.mark.parametrize("invoke, fail_at, releases", [
    (lambda api: api.string("SUGroupGetName", None),
     "SUGroupGetName", ["SUStringRelease"]),
    (lambda api: api.geometry(None, [([(0, 0, 0), (0, 1, 0), (1, 0, 0)], [])]),
     "SUGeometryInputAddFace", ["SULoopInputRelease", "SUGeometryInputRelease"]),
    (lambda api: api.triangle_mesh(None),
     "SUMeshHelperGetNumVertices", ["SUMeshHelperRelease"]),
])
def test_native_handles_released_on_errors(monkeypatch, invoke, fail_at, releases):
    api = object.__new__(skp_native.Native)
    calls = []

    def call(name, *_):
        calls.append(name)
        if name == fail_at:
            raise RuntimeError("native test error")

    monkeypatch.setattr(api, "call", call)
    with pytest.raises(RuntimeError, match="native test error"):
        invoke(api)
    assert [name for name in calls if name.endswith("Release")] == releases


def test_native_validates_int32_and_empty_rings_before_native_calls():
    api = object.__new__(skp_native.Native)
    with pytest.raises(OverflowError, match="Int32"):
        api.value(2**31)
    with pytest.raises(OverflowError, match="Int32"):
        api.value(-(2**31) - 1)
    with pytest.raises(ValueError, match="loops"):
        api.solid_geometry(None, None, [([], [])], minimum_clearance_mm=0.01)


def test_negative_volume_does_not_pass_native_probe(tmp_path, monkeypatch):
    from dwg_semantic.review_cache import ReviewCache

    api = SimpleNamespace(create=lambda *_: skp_native.Ref(), get=Mock(), group=lambda *_: (None, None),
                          solid_geometry=Mock(return_value={"scale": 1}),
                          edges=lambda *_: [None], refs=lambda *_: [None],
                          count=lambda *_: 2, group_transform=Mock(),
                          triangle_mesh=lambda *_: [], call=Mock())
    native = Mock()
    native.__enter__ = Mock(return_value=api)
    native.__exit__ = Mock(return_value=False)
    library = tmp_path / "SketchUpAPI.dll"
    library.touch()
    monkeypatch.setattr(skp_native, "discover_library", lambda: library)
    monkeypatch.setattr(skp_native, "Native", lambda **_: native)
    monkeypatch.setattr(modeling, "_volume", lambda _: -1.0)
    group = {"id": "negative", "mode": "solid_extrusion", "base_z_mm": 0,
             "height_mm": 1, "outer": [[0, 0], [1, 0], [1, 1], [0, 1]], "holes": []}
    payload = {"groups": [group], "blockers": []}
    report = native_preflight.probe_native_geometry(
        payload, ReviewCache(tmp_path / "cache", runtime="test"))
    assert report["checks"][0]["volume_mm3"] == -1.0
    assert report["checks"][0]["pass"] is False
    assert payload["blockers"][0]["code"] == "native_geometry_preflight_failed"


@pytest.mark.parametrize("legacy", [True, False])
def test_reader_reclaims_dead_compile_owner_and_preserves_live_owner(tmp_path, monkeypatch, legacy):
    lock = tmp_path / "build.lock"
    pid = 123
    lock.write_text(str(pid) if legacy else json.dumps({"pid": pid, "created_at": 1}))
    monkeypatch.setattr(cad_reader, "_pid_is_alive", lambda owner: owner == os.getpid())
    assert cad_reader._try_compile_lock(lock)
    owner = json.loads(lock.read_text())
    assert owner["pid"] == os.getpid() and owner["created_at"] > 1
    assert not cad_reader._try_compile_lock(lock)
    assert json.loads(lock.read_text()) == owner


def test_reader_sdk_tracks_installed_references_and_manual_override(tmp_path, monkeypatch):
    core = tmp_path / "accoreconsole.exe"
    monkeypatch.delenv("DWG_SKP_DOTNET_TFM", raising=False)
    probe = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"8.0.9 [sdk]\n8.0.100 [sdk]\n10.0.402 [sdk]\n"))
    monkeypatch.setattr(cad_reader.subprocess, "run", probe)
    config = core.with_name("acdbmgd.runtimeconfig.json")
    config.write_text('{"runtimeOptions":{"tfm":"net8.0"}}')
    assert cad_reader._reader_sdk(core, "dotnet", tmp_path, {}) == ("net8.0-windows", "8.0.100")
    probe.assert_called_once()
    assert probe.call_args.args[0] == ["dotnet", "--list-sdks"]
    monkeypatch.setenv("DWG_SKP_DOTNET_TFM", "net10.0-windows")
    assert cad_reader._reader_sdk(core, "dotnet", tmp_path, {}) == ("net10.0-windows", "10.0.402")
    assert cad_reader.reader_command("WholeCadReader_a1b2c3d4" + "0"*12 + ".dll", "DWGLAYEREDSNAPSHOT") == "DWGLAYEREDSNAPSHOT_A1B2C3D4"


def test_cad_native_error_precedes_identity_check(tmp_path):
    output = tmp_path / "response.json"
    output.write_text(json.dumps({"success": False, "request_id": None, "error": "CAD changed"}))
    with pytest.raises(workflow_io.WorkflowError, match="CAD changed"):
        cad_model._capture_response(output, "planned-request", {})


def test_cad_extractor_contract_preserves_output_identity_and_parameter_bounds():
    source = (ROOT / "src/dwg_semantic/intake/adapters/AutoCadExtract.cs").read_text(encoding="utf-8")
    assert "db.FingerprintGuid != fingerprint || db.VersionGuid != version" in source
    assert "fingerprint_guid = db.FingerprintGuid.ToString(), version_guid = db.VersionGuid.ToString()" in source
    assert "success = false, request_id = requestId, error = ex.Message" in source
    assert "Path.GetDirectoryName(requestPath), StringComparison.OrdinalIgnoreCase" in source
    assert "!double.IsFinite(factor) || factor <= 0" in source
    assert "parameter > end2" in source and "Math.Min(start2+edges2, end2)" in source
    assert "File.Move(temporary, destination, overwrite)" in source


def test_cad_helper_generates_one_multiline_snapshot_expression_for_long_paths(tmp_path):
    shell = shutil.which("pwsh")
    if not shell:
        pytest.skip("PowerShell 7 unavailable")
    directory = tmp_path / ("d" * 80)
    directory.mkdir()
    request = directory / "request.json"
    request.write_text(json.dumps({"request_id": "fixture-id", "output": str(directory / "output.json")}))
    adapters = ROOT / "src/dwg_semantic/intake/adapters"
    script = r'''
    $ErrorActionPreference='Stop'
    $errors=$null
    foreach($name in @('CadReadIdentity2026.ps1','ReadCadContext2026.ps1','ReadActiveCad2026.ps1')) {
      $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $env:A4_TEST_ADAPTERS $name),[ref]$null,[ref]$errors)
      if($errors){throw ($errors -join [Environment]::NewLine)}
    }
    $definitions=$ast.FindAll({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst]},$false)
    . ([scriptblock]::Create(($definitions.Extent.Text -join [Environment]::NewLine)))
    New-CadSnapshotExpression $env:A4_TEST_DLL $env:A4_TEST_REQUEST 'DWGLAYEREDSNAPSHOT_1234ABCD'
    '''
    process = subprocess.run([shell, "-NoProfile", "-Command", script], capture_output=True, encoding="utf-8",
                             env={**os.environ, "A4_TEST_ADAPTERS": str(adapters),
                                  "A4_TEST_DLL": str(directory / "reader.dll"), "A4_TEST_REQUEST": str(request)},
                             timeout=20)
    assert process.returncode == 0, process.stderr
    expression = process.stdout.strip()
    assert expression.startswith("((lambda ") and expression.endswith('"DWGLAYEREDSNAPSHOT_1234ABCD")')
    assert "\n" in expression and max(map(len, expression.splitlines())) < 2048
    assert expression.index('"_.NETLOAD" dll') < expression.index('"TRUSTEDPATHS" old') < expression.index("snapshot request")
    assert "SECURELOAD=2" in expression and "TRUSTEDPATHS is read-only" in expression
    common = (adapters / "CadReadIdentity2026.ps1").read_text(encoding="utf-8")
    assert common.index("AutoCAD.Application.25.1") < common.index("AutoCAD.Application.25.0")


def test_workflow_atomic_write_preserves_old_file_if_replace_fails(tmp_path, monkeypatch):
    path = tmp_path / "document.json"
    workflow_io._write(path, {"revision": 1})
    original = path.read_bytes()
    before = path.stat().st_mtime_ns
    workflow_io._write(path, {"revision": 1})
    assert path.stat().st_mtime_ns == before

    def reject(source, target):
        assert Path(source).parent == target.parent
        assert json.loads(Path(source).read_bytes()) == {"revision": 2}
        assert target.read_bytes() == original
        raise OSError("injected replace failure")

    monkeypatch.setattr(workflow_io.os, "replace", reject)
    with pytest.raises(OSError, match="injected"):
        workflow_io._write(path, {"revision": 2})
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_classifier_cli_reads_bom_and_uses_default_rules_outside_repo(tmp_path):
    input_file = tmp_path / "圖面.json"
    input_file.write_text(json.dumps({"entities": [], "resolved_instances": []}), encoding="utf-8-sig")
    finished = subprocess.run([sys.executable, "-m", "dwg_semantic.cli", str(input_file),
                               "--output", "result.json"], cwd=tmp_path, capture_output=True,
                               encoding="utf-8", timeout=20)
    assert finished.returncode == 0, finished.stderr
    assert "counts" in json.loads(finished.stdout)
    assert (tmp_path / "result.json").is_file()
    assert sketchup_live.MAX_RESPONSE_BYTES == sketchup_live.MAX_REQUEST_BYTES == 128 * 1024 * 1024


def test_sync_launcher_normalizes_crlf_and_bypasses_hashing_only_for_help(tmp_path, packaged_skills):
    for skill in ("dwg-layered-skp", "dwg-skp-sync"):
        shutil.copytree(packaged_skills / skill / "scripts", tmp_path / skill / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__", ".deps"))
    launcher = tmp_path / "dwg-skp-sync/scripts/dwg_skp_sync.py"
    core = tmp_path / "dwg-layered-skp/scripts"
    member = core / "runtime/dwg_semantic/workflow/sync_cli.py"
    for path in (member, core / "runtime-manifest.json"):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))

    def run(*args):
        return subprocess.run([sys.executable, "-B", str(launcher), *args], cwd=tmp_path,
                              capture_output=True, encoding="utf-8", timeout=20)

    assert run("doctor").returncode == 0
    with member.open("ab") as stream:
        stream.write(b"# altered bytes\n")
    assert run("--help").returncode == 0
    assert run("status", "-h").returncode == 0
    blocked = run("doctor")
    assert blocked.returncode == 2 and "共用核心檔案已變動" in blocked.stderr


def test_dotnet_sdk_skips_runtime_only_host_and_injects_process_env(tmp_path, monkeypatch):
    from dwg_semantic.intake import cad_environment

    core = tmp_path / "autocad" / "accoreconsole.exe"
    core.parent.mkdir(parents=True)
    core.write_bytes(b"core")
    (core.parent / "acdbmgd.runtimeconfig.json").write_text('{"runtimeOptions":{"tfm":"net10.0"}}', encoding="utf-8")
    for dll in ("accoremgd.dll", "acdbmgd.dll", "acmgd.dll"):
        (core.parent / dll).write_bytes(dll.encode())

    binary = cad_reader._dotnet_binary_name()
    runtime_dir = tmp_path / "runtime-only"
    sdk_dir = tmp_path / "sdk-host"
    for directory in (runtime_dir, sdk_dir):
        directory.mkdir()
        (directory / binary).write_bytes(b"dotnet")

    monkeypatch.setenv("PATH", os.pathsep.join((str(runtime_dir), str(sdk_dir))))
    monkeypatch.setenv("DOTNET_CLI_HOME", str(tmp_path / "caller-dotnet-home"))
    for key in ("DWG_SKP_DOTNET", "DOTNET_ROOT", "DOTNET_ROOT(x64)", "DWG_SKP_DOTNET_TFM", "DWG_SKP_READER_CACHE",
                "DOTNET_ADD_GLOBAL_TOOLS_TO_PATH"):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(cad_environment, "_find_autocad", lambda: core)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "empty-pf"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty-local"))

    probed_envs = []

    def fake_run(command, *, env, **_):
        probed_envs.append((command[0], dict(env)))
        if Path(command[0]).parent == runtime_dir:
            return SimpleNamespace(returncode=0, stdout=b"")
        return SimpleNamespace(returncode=0, stdout=b"10.0.403 [sdk]\n")

    monkeypatch.setattr(cad_reader.subprocess, "run", fake_run)

    built_envs = []

    def fake_build(command, *, directory, env, **_):
        built_envs.append((command[0], dict(env)))
        assert env["DOTNET_ADD_GLOBAL_TOOLS_TO_PATH"] == "0"
        assert env["DOTNET_ROOT"] == str(sdk_dir)
        assert env["PATH"].split(os.pathsep)[0] == str(sdk_dir)
        assembly = directory / "bin/Release/net10.0-windows" / (f"WholeCadReader_{directory.name.removeprefix('cad-reader-')}.dll")
        assembly.parent.mkdir(parents=True, exist_ok=True)
        assembly.write_bytes(b"compiled")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cad_environment, "_run", fake_build)

    parent_path_before = os.environ["PATH"]
    assembly = cad_reader.build_reader(tmp_path / "reader-cache")
    assert assembly.is_file()
    assert len(probed_envs) == 2
    assert Path(probed_envs[0][0]).parent == runtime_dir
    assert Path(probed_envs[1][0]).parent == sdk_dir
    assert all(env["DOTNET_ADD_GLOBAL_TOOLS_TO_PATH"] == "0" for _, env in probed_envs)
    assert built_envs and Path(built_envs[0][0]).parent == sdk_dir
    assert os.environ["PATH"] == parent_path_before
    assert "DOTNET_ROOT" not in os.environ

    # When PATH holds only the runtime-only host, DOTNET_ROOT supplies the SDK.
    monkeypatch.setenv("PATH", str(runtime_dir))
    monkeypatch.setenv("DOTNET_ROOT", str(sdk_dir))
    probe = cad_reader.probe_dotnet_sdk(core)
    assert probe["available"] is True
    assert Path(probe["dotnet"]).parent == sdk_dir
    assert (probe["target"], probe["sdk"]) == ("net10.0-windows", "10.0.403")

    # Explicit DWG_SKP_DOTNET fails closed instead of silently falling back to DOTNET_ROOT.
    monkeypatch.setenv("DWG_SKP_DOTNET", str(runtime_dir / binary))
    with pytest.raises(workflow_io.WorkflowError, match="缺少可離線編譯"):
        cad_reader.resolve_dotnet_sdk(core)

    monkeypatch.setenv("DWG_SKP_DOTNET", str(tmp_path / "missing" / binary))
    with pytest.raises(workflow_io.WorkflowError, match="DWG_SKP_DOTNET"):
        cad_reader.resolve_dotnet_sdk(core)


def test_doctor_and_intake_report_runtime_only_dotnet_diagnostics(tmp_path, monkeypatch):
    from unittest.mock import patch
    from dwg_semantic.intake import cad_environment
    from dwg_semantic.workflow.pipeline import doctor

    core = tmp_path / "autocad" / "accoreconsole.exe"
    core.parent.mkdir(parents=True)
    core.write_bytes(b"core")
    (core.parent / "acdbmgd.runtimeconfig.json").write_text('{"runtimeOptions":{"tfm":"net10.0"}}', encoding="utf-8")

    binary = cad_reader._dotnet_binary_name()
    runtime_dir = tmp_path / "runtime-only"
    runtime_dir.mkdir()
    (runtime_dir / binary).write_bytes(b"runtime only")

    monkeypatch.setenv("PATH", str(runtime_dir))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "empty-pf"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty-local"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for key in ("DWG_SKP_DOTNET", "DOTNET_ROOT", "DOTNET_ROOT(x64)", "DWG_SKP_DOTNET_TFM"):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(cad_environment, "_find_autocad", lambda: core)
    monkeypatch.setattr("dwg_semantic.intake.intake._find_autocad", lambda: core)
    monkeypatch.setattr(cad_reader.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=b""))

    with patch("dwg_semantic.skp_native.Native") as native, \
         patch("dwg_semantic.core.validation_receipts.authority_status", return_value={"status": "ready"}):
        native.return_value.__enter__.return_value.library_path = "synthetic-sdk.dll"
        report = doctor()

    assert report["dotnet"] is None
    sdk_readiness = report["readiness"]["dotnet_sdk"]
    assert sdk_readiness["available"] is False
    assert sdk_readiness["candidates_checked"] and str(runtime_dir) in sdk_readiness["candidates_checked"][0]["path"]
    assert "DWG_SKP_DOTNET" in sdk_readiness["error"] and "User PATH" in sdk_readiness["error"]

    with pytest.raises(RuntimeError, match=r"\.NET SDK unavailable"):
        intake._autocad_extract(tmp_path / "dummy.dwg", tmp_path / "run", "mm")


def test_native_fixture_generator_disables_global_tools_path_and_matches_runtime_tfm(tmp_path, monkeypatch):
    import importlib.util

    script = ROOT / "tests/native_fixture/generate.py"
    spec = importlib.util.spec_from_file_location("native_fixture_generate_test", script)
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)

    core = tmp_path / "autocad" / "accoreconsole.exe"
    (core.parent / "Support").mkdir(parents=True)
    (core.parent / "Support/chroma.dwg").write_bytes(b"bootstrap")
    core.write_bytes(b"core")
    for dll in ("accoremgd.dll", "acdbmgd.dll", "acmgd.dll"):
        (core.parent / dll).write_bytes(dll.encode())
    (core.parent / "acdbmgd.runtimeconfig.json").write_text('{"runtimeOptions":{"tfm":"net10.0"}}', encoding="utf-8")

    sdk_dir = tmp_path / "sdk10"
    sdk_dir.mkdir()
    dotnet = str(sdk_dir / cad_reader._dotnet_binary_name())

    monkeypatch.setattr(generator, "_find_autocad", lambda: core)
    monkeypatch.setattr(generator, "resolve_dotnet_sdk", lambda *_: (dotnet, "net10.0-windows", "10.0.403"))

    output = tmp_path / "out"
    seen = []

    def fake_run(command, *, directory, env, timeout, log):
        seen.append((list(command), directory, dict(env)))
        if Path(command[0]).name.startswith("dotnet"):
            assert env["DOTNET_ADD_GLOBAL_TOOLS_TO_PATH"] == "0"
            assert env["DOTNET_ROOT"] == str(sdk_dir)
            assert env["PATH"].split(os.pathsep)[0] == str(sdk_dir)
            assert "<TargetFramework>net10.0-windows</TargetFramework>" in (directory / "Fixture.csproj").read_text(encoding="utf-8")
            assert json.loads((directory / "global.json").read_text(encoding="utf-8")) == {"sdk": {"version": "10.0.403", "rollForward": "disable"}}
            dll = directory / "bin/Release/net10.0-windows/Fixture.dll"
            dll.parent.mkdir(parents=True, exist_ok=True)
            dll.write_bytes(b"fixture")
        else:
            assert "bin/Release/net10.0-windows/Fixture.dll" in (directory / "create.scr").read_text(encoding="utf-8")
            (output / "vendor-plan.dwg").write_bytes(b"dwg")
            (output / "vendor-plan.dxf").write_bytes(b"dxf")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(generator, "_run", fake_run)
    monkeypatch.setattr(sys, "argv", [str(script), str(output)])
    generator.main()
    assert len(seen) == 2


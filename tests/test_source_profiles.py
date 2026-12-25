"""Synthetic/isolated profile contracts. Never connect to native CAD or SKP."""
from __future__ import annotations

import copy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.classifier import _is_layer, classify_document, load_rules
from dwg_semantic.modeling_standard import FIXED
from dwg_semantic.pipeline import default_rules_path, inspect_source, review_job, revise_job
from dwg_semantic.source_profiles import (
    BINDING_SCHEMA, FROZEN_FILES, PROFILE_SCHEMA, _digest, freeze_job_rules,
    job_profile_binding, list_profiles, load_job_rules, main, profile_overrides,
    profile_review_blockers, profile_review_requests, register_profile, select_profile,
    validate_profile,
)
from dwg_semantic.workflow_io import WorkflowError, _read, _write


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples/source-profiles"


def profile(organization="studio-a", version="1.0.0"):
    return {"schema": PROFILE_SCHEMA, "profile_id": "plan",
            "organization": {"id": organization, "name": organization, "kind": "studio"},
            "version": version, "layer_semantics": {"architectural_wall_add": ["ZZW"],
                                                      "reference_add": ["ZZR"]},
            "symbol_conventions": [{"id": "door", "meaning": "door_opening",
                                    "layer_patterns": ["ZZD"], "entity_types": ["LINE", "ARC"]}]}


def line(identity="a", layer="ZZW", **extra):
    return {"entity_id": identity, "handle": identity, "layer": layer,
            "owner_block": "*Model_Space", "type": "LINE",
            "start": {"x": 0, "y": 0}, "end": {"x": 1200, "y": 0}, **extra}


def bound_job(tmp_path, selected=None, mode=None):
    job = tmp_path / "job"
    job.mkdir()
    _write(job / "document.json", {"intake": {"source_sha256": "a" * 64}})
    base = load_rules(default_rules_path())
    rules, pin = freeze_job_rules(job, base, selected,
                                  mode=mode or ("library" if selected is not None else "unprofiled"),
                                  source_sha256="a" * 64)
    _write(job / "job.json", {"rules_binding": pin})
    return job, rules


def register(tmp_path, value, library):
    path = tmp_path / (value["organization"]["id"] + "-" + value["version"] + ".json")
    _write(path, value)
    return register_profile(path, library)


def test_explicit_company_and_version_selection_and_query(tmp_path):
    library = tmp_path / "library"
    for org, version in (("studio-a", "1.0.0"), ("studio-a", "2.0.0"), ("studio-b", "1.0.0")):
        register(tmp_path, profile(org, version), library)
    entries = list_profiles(library)
    assert [row["selector"] for row in entries] == ["studio-a/plan@1.0.0", "studio-a/plan@2.0.0", "studio-b/plan@1.0.0"]
    assert len(list_profiles(library, organization="studio-a")) == 2
    assert select_profile("studio-b/plan@1.0.0", library) == profile("studio-b")
    assert len({row["profile_sha256"] for row in entries}) == 3
    for selector in ("studio-a/plan", "plan", "studio-a/plan@latest", "../plan@1", "studio-a/plan@../escape", "studio-a/../plan@1"):
        with pytest.raises(WorkflowError):
            select_profile(selector, library)


def test_register_is_idempotent_but_version_is_immutable(tmp_path):
    library = tmp_path / "library"
    initial = register(tmp_path, profile(), library)
    assert register(tmp_path, profile(), library) == initial
    changed = profile()
    changed["layer_semantics"]["architectural_wall_add"] = ["ZZNEW"]
    with pytest.raises(WorkflowError, match="新的明確版本"):
        register(tmp_path, changed, library)
    assert select_profile("studio-a/plan@1.0.0", library) == profile()


def test_corrupt_library_hash_or_identity_blocks_selection(tmp_path):
    library = tmp_path / "library"
    entry = register(tmp_path, profile(), library)
    path = Path(entry["path"])
    record = _read(path)
    record["profile"]["version"] = "2.0.0"
    _write(path, record)
    with pytest.raises(WorkflowError, match="雜湊"):
        select_profile(entry["selector"], library)
    record["profile_sha256"] = _digest(record["profile"])
    _write(path, record)
    with pytest.raises(WorkflowError, match="身分"):
        select_profile(entry["selector"], library)
    with pytest.raises(WorkflowError, match="身分"):
        list_profiles(library)


@pytest.mark.parametrize("field,value", [
    ("object_overrides", {"ABCD": {"category": "column"}}),
    ("source_handles", ["ABCD"]), ("handle", "ABCD"), ("coordinates", [100, 200]),
    ("outer", [[0, 0], [10, 0], [0, 10]]), ("floor_datum_m", 10),
    ("default_height_mm", 3000), ("model_defaults", {"wall_height_mm": 3000}),
    ("modeling", {"base_z_mm": 100}), ("slabs", {"systems": [{"id": "upper"}]}),
    ("opening_host", "wall1"), ("stair_opening_bindings", {"hole": "upper"}),
    ("region_overrides", {"h": {"action": "level_change"}}),
    ("approval", {"confirmation": "approved"}), ("confirmation", "approved"),
    ("source_sha256", "a" * 64), ("policy", {"allow_coordinate_overrides": True}),
    ("modeling_standard", {"verticals_to_slab_underside": False}),
])
def test_library_rejects_cross_project_state_and_fixed_standard_overrides(field, value):
    candidate = profile()
    candidate[field] = value
    with pytest.raises(WorkflowError, match=field):
        validate_profile(candidate)


@pytest.mark.parametrize("mutate", [
    lambda p: p["organization"].update(approval="approved"),
    lambda p: p["layer_semantics"].update(architectural_wall_add=[{"handle": "A"}]),
    lambda p: p["symbol_conventions"][0].update(host_id="upper"),
    lambda p: p["symbol_conventions"][0].update(height_mm=2200),
    lambda p: p["symbol_conventions"][0].update(meaning="slab_hole_in_all_floors"),
    lambda p: p["symbol_conventions"][0].update(entity_types=["PROXY"]),
    lambda p: p["symbol_conventions"].append(copy.deepcopy(p["symbol_conventions"][0])),
    lambda p: p.update(version="latest"),
    lambda p: p.update(profile_id="../plan"),
])
def test_nested_schema_is_allowlisted(mutate):
    candidate = profile()
    mutate(candidate)
    with pytest.raises(WorkflowError):
        validate_profile(candidate)


def test_legacy_case_profile_must_not_be_registered_as_reusable(tmp_path):
    candidate = tmp_path / "case.json"
    _write(candidate, {"profile_id": "case", "layer_semantics": {"structural_add": ["ZZRC"]},
                       "model_defaults": {"floor_datum_m": 30}})
    with pytest.raises(WorkflowError, match="舊 --profile"):
        register_profile(candidate, tmp_path / "library")


def test_profile_patterns_and_symbols_compile_without_mutating_base():
    selected = profile()
    selected["layer_semantics"] = {"architectural_wall_add": ["glob:AX-*"], "opening_add": ["CUSTOMPORTAL"]}
    before = copy.deepcopy(selected)
    base = load_rules(default_rules_path())
    rules = load_rules(base, profile=selected)
    assert _is_layer("AX-01", "architectural_wall", rules)
    assert not _is_layer("B-AX-01", "architectural_wall", rules)
    assert _is_layer("ZZD", "opening", rules)
    assert _is_layer("CUSTOMPORTAL", "opening", rules)
    assert _is_layer("A-WALL", "architectural_wall", rules)
    assert selected == before
    assert "source_profile_conventions" not in base
    assert not any(key in profile_overrides(selected) for key in ("model_defaults", "slabs", "geometry"))


def test_canonical_profile_hash_has_order_independent_rule_interpretation():
    selected = profile()
    selected["layer_semantics"] = {"opening_add": ["EXTRA"], "opening": ["PORTAL"],
                                    "architectural_wall_add": ["SECOND"], "architectural_wall": ["FIRST"]}
    reordered = copy.deepcopy(selected)
    reordered["layer_semantics"] = dict(reversed(list(selected["layer_semantics"].items())))
    assert _digest(selected) == _digest(reordered)
    rules = load_rules(default_rules_path(), selected)
    assert rules == load_rules(default_rules_path(), reordered)
    for value in ("PORTAL", "EXTRA", "ZZD"):
        assert _is_layer(value, "opening", rules)
    assert not _is_layer("A-WINDOW", "opening", rules)
    assert rules["layer_semantics"]["architectural_wall"] == ["FIRST", "SECOND"]


def test_frozen_job_is_reproducible_after_registry_updates_or_unavailability(tmp_path):
    library = tmp_path / "library"
    register(tmp_path, profile(), library)
    selected = select_profile("studio-a/plan@1.0.0", library)
    job, original = bound_job(tmp_path, selected)
    first = job_profile_binding(job)
    register(tmp_path, profile(version="2.0.0"), library)
    library.rename(tmp_path / "library-unavailable")
    assert load_job_rules(job) == original
    assert job_profile_binding(job) == first
    assert first["selector"] == "studio-a/plan@1.0.0"
    assert first["version"] == "1.0.0"
    assert first["profile_sha256"] == _digest(selected)
    assert first["effective_rules_sha256"] == _digest(original)


@pytest.mark.parametrize("name", ["rules.json", "rules.base.json", "source-profile.json", "rules-binding.json", "job.json"])
@pytest.mark.parametrize("change", ["tamper", "missing"])
def test_each_bound_artifact_is_required_and_tamper_evident(tmp_path, name, change):
    job, _ = bound_job(tmp_path, profile())
    path = job / name
    if change == "missing":
        path.unlink()
    else:
        value = _read(path)
        value["unexpected_change"] = True
        if name == "job.json":
            value["rules_binding"]["sha256"] = "0" * 64
        _write(path, value)
    # Unrelated job.json fields are intentionally not part of the binding.
    for reader in (load_job_rules, job_profile_binding):
        with pytest.raises(WorkflowError):
            reader(job)


def test_binding_cannot_be_downgraded_by_removing_only_pin(tmp_path):
    job, _ = bound_job(tmp_path, profile())
    _write(job / "job.json", {})
    with pytest.raises(WorkflowError, match="固定資料遺失"):
        load_job_rules(job)


def test_bound_source_identity_must_match_job_document(tmp_path):
    job, _ = bound_job(tmp_path, profile())
    _write(job / "document.json", {"intake": {"source_sha256": "another-project"}})
    with pytest.raises(WorkflowError, match="DWG"):
        load_job_rules(job)


def test_frozen_rules_are_recomputed_from_frozen_inputs(tmp_path):
    job, _ = bound_job(tmp_path, profile())
    rules = _read(job / "rules.json")
    rules["geometry"]["endpoint_snap_mm"] = 1000
    _write(job / "rules.json", rules)
    binding = _read(job / "rules-binding.json")
    binding["effective_rules_sha256"] = _digest(rules)
    _write(job / "rules-binding.json", binding)
    _write(job / "job.json", {"rules_binding": {"schema": BINDING_SCHEMA, "sha256": _digest(binding)}})
    with pytest.raises(WorkflowError, match="無法重現"):
        load_job_rules(job)


def test_frozen_profile_identity_cannot_disagree_with_snapshot(tmp_path):
    job, _ = bound_job(tmp_path, profile())
    binding = _read(job / "rules-binding.json")
    binding["profile"]["version"] = "2.0.0"
    _write(job / "rules-binding.json", binding)
    _write(job / "job.json", {"rules_binding": {"schema": BINDING_SCHEMA, "sha256": _digest(binding)}})
    with pytest.raises(WorkflowError, match="身分／版本"):
        job_profile_binding(job)


def test_new_unprofiled_job_is_still_frozen_and_returns_no_identity(tmp_path):
    job, rules = bound_job(tmp_path)
    assert load_job_rules(job) == rules
    assert job_profile_binding(job) is None
    rules["new"] = True
    _write(job / "rules.json", rules)
    with pytest.raises(WorkflowError, match="雜湊"):
        job_profile_binding(job)


def test_old_job_reads_its_rules_only_without_default_or_profile_fallback(tmp_path):
    _write(tmp_path / "rules.json", {"schema": "old", "layer_semantics": {"structural": ["old-only"]}})
    _write(tmp_path / "job.json", {"profile": "Z:/missing-old-case.json", "profile_sha256": "old"})
    with patch("dwg_semantic.source_profiles.select_profile", side_effect=AssertionError("must not consult registry")):
        assert load_job_rules(tmp_path) == _read(tmp_path / "rules.json")
        assert job_profile_binding(tmp_path) is None
    (tmp_path / "rules.json").unlink()
    with pytest.raises(WorkflowError):
        load_job_rules(tmp_path)


def test_old_empty_rules_fixture_is_not_reinterpreted(tmp_path):
    _write(tmp_path / "rules.json", {})
    assert load_job_rules(tmp_path) == {}
    assert job_profile_binding(tmp_path) is None


def test_legacy_explicit_profile_is_frozen_without_reinterpreting_lists(tmp_path):
    legacy = _read(ROOT / "tests/fixtures/synthetic-profile.json")
    job, rules = bound_job(tmp_path, legacy, "explicit_file")
    assert job_profile_binding(job)["kind"] == "legacy_file"
    assert job_profile_binding(job)["version"] == "unversioned-file"
    assert rules["layer_semantics"]["fire_protection_ignored"] == ["TEST-FIRE-DOOR"]
    assert "CUSTOM-SOLID" in rules["layer_semantics"]["structural"]
    assert "source_profile_conventions" not in rules
    assert profile_review_requests({"entities": [line(layer="NEW")]}, rules) == []


def test_duplicate_or_nonfinite_json_is_rejected(tmp_path):
    (tmp_path / "rules.json").write_text('{"x": 1, "x": 2}', encoding="utf-8")
    with pytest.raises(WorkflowError, match="duplicate"):
        load_job_rules(tmp_path)
    (tmp_path / "rules.json").write_text('{"x": NaN}', encoding="utf-8")
    with pytest.raises(WorkflowError):
        load_job_rules(tmp_path)


def test_unknown_layers_conflicts_and_symbol_mismatch_have_exact_evidence():
    selected = profile()
    selected["layer_semantics"]["structural_add"] = ["ZZW"]
    rules = load_rules(default_rules_path(), selected)
    document = {"entities": [line("unknown", "NEW-LAYER"), line("ambiguous", "ZZW"),
                             line("wrong-symbol", "ZZD", type="HATCH")]}
    requests = profile_review_requests(document, rules)
    by_code = {request["code"]: request for request in requests}
    assert by_code["layer_not_in_selected_profile"]["source_entity_ids"] == ["unknown"]
    assert by_code["ambiguous_layer_semantics"]["role_candidates"] == ["structural", "wall"]
    mismatch = by_code["symbol_evidence_mismatch"]
    assert mismatch["source_entity_ids"] == ["wrong-symbol"]
    assert mismatch["expected_entity_types"] == ["LINE", "ARC"]
    assert mismatch["actual_entity_type"] == "HATCH"
    assert profile_review_blockers(requests, {"layer_mapping": {"NEW-LAYER": {"category": "reference"}}})
    decisions = {"layer_mapping": {"NEW-LAYER": {"category": "reference", "reason": "Reviewed annotation"},
                                    "ZZW": {"category": "architectural_wall", "reason": "Reviewed this source"},
                                    "ZZD": {"category": "reference", "reason": "Unsupported hatch symbol"}}}
    assert profile_review_blockers(requests, decisions) == []


def test_nested_original_layer_conflicts_and_layer_zero_inheritance_stay_separate():
    selected = profile()
    selected["layer_semantics"]["structural_add"] = ["ZZRC"]
    rules = load_rules(default_rules_path(), selected)
    parent = {"type": "INSERT", "handle": "parent", "layer": "ZZRC", "owner_block": "*Model_Space"}
    explicit = line("child-1", "ZZW", original_layer="ZZW", effective_layer="ZZW",
                    instance_path="parent/nested", block_layer="ZZRC", root_space="*Model_Space")
    inherited = line("child-2", "ZZRC", original_layer="0", effective_layer="ZZRC",
                     instance_path="parent/other", block_layer="ZZRC", root_space="*Model_Space")
    requests = profile_review_requests({"entities": [parent], "resolved_instances": [explicit, inherited]}, rules)
    conflict = next(row for row in requests if row["code"] == "parent_child_layer_conflict")
    assert conflict["source_entity_ids"] == ["child-1"]
    assert conflict["parent_layer"] == "ZZRC"
    assert conflict["source_instances"][0]["original_layer"] == "ZZW"
    assert not any("child-2" in row["source_entity_ids"] for row in requests)
    # A blanket layer decision cannot authorize all conflicting nested instances.
    assert profile_review_blockers([conflict], {"layer_mapping": {"ZZW": {"category": "architectural_wall", "reason": "layer default"}}})
    assert not profile_review_blockers([conflict], {"object_overrides": {"child-1": {"category": "architectural_wall", "reason": "Reviewed placed child"}}})


def test_classifier_attaches_profile_review_requests_and_preserves_old_behavior():
    document = {"entities": [line("one", "UNKNOWN")], "resolved_instances": []}
    unprofiled = classify_document(document, load_rules(default_rules_path()))
    assert "source_profile_review_requests" not in unprofiled["audits"]
    classified = classify_document(document, load_rules(default_rules_path(), profile()))
    assert classified["audits"]["source_profile_review_requests"][0]["source_entity_ids"] == ["one"]
    assert any(row["rule"] == "source_profile_evidence_review" for row in classified["validation"]["warnings"])


def test_first_inspect_pins_selected_version_and_never_seeds_case_decisions(tmp_path):
    library = tmp_path / "library"
    register(tmp_path, profile(), library)
    source = tmp_path / "source.json"
    _write(source, {"units": "mm", "entities": [line("one", "ZZW"), line("two", "NEW-LAYER")]})
    job = tmp_path / "inspected"
    review = inspect_source(source, job, source_profile="studio-a/plan@1.0.0", profile_library=library)
    identity = job_profile_binding(job)
    assert identity["selector"] == "studio-a/plan@1.0.0"
    assert identity["selection_mode"] == "library"
    assert review["source_profile"] == identity
    assert _read(job / "document.json")["source_profile_binding"] == identity
    assert set(FROZEN_FILES) <= set(review["input_hashes"])
    assert "來源規則" in (job / "review.md").read_text(encoding="utf-8")
    assert review['status'] == 'blocked' and review['preflight_only']
    assert any(row['code'] == 'height_requires_decision' for row in review['blockers'])
    profile_requests = _read(job / 'classification.json')['audits']['source_profile_review_requests']
    assert any(row['code'] == 'layer_not_in_selected_profile' for row in profile_requests)
    decisions = _read(job / "decisions.json")
    assert decisions["modeling_standard"] == FIXED
    assert decisions["default_height_mm"] is None
    assert decisions["opening_height_mm"] is None
    assert "floor_datum_m" not in decisions
    assert "systems" not in decisions["slabs"]
    assert "region_overrides" not in decisions["slabs"]
    assert "stair_opening_bindings" not in decisions["slabs"]
    assert not (job / "approval.json").exists()
    rules = load_job_rules(job)
    changed = profile(version="2.0.0")
    changed["layer_semantics"]["architectural_wall_add"] = ["DIFFERENT"]
    register(tmp_path, changed, library)
    assert load_job_rules(job) == rules
    # Re-review uses the frozen artifacts and carries their identity forward.
    assert review_job(job)["source_profile"] == identity
    revised = tmp_path / "revised"
    revise_job(job, revised)
    assert job_profile_binding(revised) == identity
    assert load_job_rules(revised) == rules
    assert not (revised / "approval.json").exists()


def test_inspect_legacy_profile_path_keeps_explicit_case_defaults_compatible(tmp_path):
    source = tmp_path / "source.json"
    _write(source, {"units": "mm", "entities": [line()]})
    candidate = tmp_path / "legacy.json"
    _write(candidate, {"profile_id": "explicit-case", "model_defaults": {"wall_height_mm": 2800, "opening_height_mm": 2100},
                       "layer_semantics": {"architectural_wall_add": ["ZZW"]}})
    job = tmp_path / "inspected"
    inspect_source(source, job, profile=candidate)
    decisions = _read(job / "decisions.json")
    assert decisions["default_height_mm"] == 2800
    assert decisions["opening_height_mm"] == 2100
    assert decisions["modeling_standard"] == FIXED
    candidate.write_text("{}", encoding="utf-8")
    assert "ZZW" in load_job_rules(job)["layer_semantics"]["architectural_wall"]
    assert job_profile_binding(job)["kind"] == "legacy_file"


def test_reusable_profile_file_works_via_old_profile_option(tmp_path):
    source = tmp_path / "source.json"
    _write(source, {"units": "mm", "entities": [line()]})
    candidate = tmp_path / "profile.json"
    _write(candidate, profile())
    job = tmp_path / "inspected"
    inspect_source(source, job, profile=candidate)
    assert job_profile_binding(job)["selection_mode"] == "explicit_file"
    assert job_profile_binding(job)["version"] == "1.0.0"


def test_selection_must_be_unambiguous_before_extracting_cad(tmp_path):
    with patch("dwg_semantic.intake.extract_document") as extract:
        for kwargs in ({"source_profile": "studio-a/plan@1.0.0", "profile": Path("legacy.json")},
                       {"profile_library": tmp_path / "library"}):
            with pytest.raises(WorkflowError):
                inspect_source("input.dwg", tmp_path / "job", **kwargs)
        extract.assert_not_called()
    assert not (tmp_path / "job").exists()


def test_management_cli_and_pipeline_dispatch(tmp_path, capsys):
    library = tmp_path / "library"
    for example in EXAMPLES.glob("*.json"):
        assert main(["add", str(example), "--library", str(library)]) == 0
    assert main(["list", "--library", str(library), "--organization", "demo-studio"]) == 0
    assert main(["show", "demo-studio/plan@1.0.0", "--library", str(library)]) == 0
    assert main(["show", "demo-studio/plan@latest", "--library", str(library)]) == 2
    from dwg_semantic.pipeline import main as pipeline_main
    assert pipeline_main(["profiles", "list", "--library", str(library)]) == 0
    job, _ = bound_job(tmp_path, profile())
    assert pipeline_main(["profiles", "verify-job", str(job)]) == 0
    assert '"compatibility": "frozen"' in capsys.readouterr().out


def test_glob_profile_matches_both_classifier_and_automatic_material_recognition():
    selected = profile()
    selected["layer_semantics"]["architectural_wall_add"] = ["glob:ZZ-*"]
    rules = load_rules(default_rules_path(), selected)
    from dwg_semantic.plan_geometry import matches
    for layer, expected in (("ZZ-001", True), ("zz-ABC", True), ("PREFIX-ZZ-001", False)):
        assert _is_layer(layer, "architectural_wall", rules) is expected
        assert bool(matches(layer, rules["layer_semantics"]["architectural_wall"])) is expected
    entity = {"entity_id": "wall", "handle": "wall", "owner_block": "*Model_Space",
              "type": "LWPOLYLINE", "layer": "ZZ-001", "closed": True,
              "vertices": [{"x": x, "y": y} for x, y in ((0, 0), (1200, 0), (1200, 200), (0, 200))]}
    result = classify_document({"entities": [entity]}, rules)
    walls = result["automatic_plan"]["wall_materials"]
    assert len(walls) == 1
    assert walls[0]["category"] == "architectural_wall"
    assert walls[0]["source_entity_ids"] == ["wall"]
    assert walls[0]["source_layers"] == ["ZZ-001"]
    assert not result["audits"]["source_profile_review_requests"]


@pytest.mark.parametrize("matched", [False, True])
def test_legacy_case_coordinates_levels_and_hosts_require_matching_source(tmp_path, matched):
    source = tmp_path / "source.json"
    _write(source, {"units": "mm", "entities": [line("wall", "A-WALL")]})
    from dwg_semantic.workflow_io import digest_file
    candidate = tmp_path / "case.json"
    case_hash = digest_file(source) if matched else "another-project"
    case = {"source_sha256": case_hash, "model_defaults": {
        "floor_datum_m": 42,
        "layer_mapping": {"A-WALL": {"category": "architectural_wall", "base_z_mm": 123,
                                         "footprint_confirmed": True, "outer": [[0, 0], [1000, 0], [0, 1000]]}},
        "slabs": {"source_sha256": case_hash, "systems": [{"id": "project-only", "base_z_mm": 5000}],
                  "stair_opening_bindings": {"project-hole": {"applies_to_system_id": "project-only"}}}}}
    _write(candidate, case)
    # Isolate geometry composition; this test checks which source-bound proposal
    # can be seeded, not whether the deliberately incomplete slab is buildable.
    with patch("dwg_semantic.pipeline.review_job", return_value={"status": "blocked"}):
        inspect_source(source, tmp_path / "inspected", profile=candidate)
    decisions = _read(tmp_path / "inspected/decisions.json")
    if matched:
        assert decisions["floor_datum_m"] == 42
        assert decisions["layer_mapping"]["A-WALL"]["base_z_mm"] == 123
        assert decisions["slabs"]["systems"][0]["id"] == "project-only"
    else:
        assert "floor_datum_m" not in decisions
        assert decisions["layer_mapping"]["A-WALL"]["base_z_mm"] == 0
        assert not decisions["layer_mapping"]["A-WALL"]["footprint_confirmed"]
        assert "systems" not in decisions["slabs"]
        assert "stair_opening_bindings" not in decisions["slabs"]
        assert not decisions["profile_case_defaults_status"]["applied"]
        assert not decisions["profile_slab_defaults_status"]["applied"]
    assert not (tmp_path / "inspected/approval.json").exists()


def test_legacy_unbound_slab_systems_do_not_cross_into_new_source(tmp_path):
    source = tmp_path / "source.json"
    _write(source, {"units": "mm", "entities": [line()]})
    candidate = tmp_path / "case.json"
    _write(candidate, {"model_defaults": {"slabs": {"systems": [{"id": "another-job"}],
        "stair_opening_bindings": {"hole": {"applies_to_system_id": "another-job"}}}}})
    with patch("dwg_semantic.pipeline.review_job", return_value={"status": "blocked"}):
        inspect_source(source, tmp_path / "inspected", profile=candidate)
    decisions = _read(tmp_path / "inspected/decisions.json")
    assert not decisions["profile_slab_defaults_status"]["applied"]
    assert "systems" not in decisions["slabs"]


def test_document_profile_marker_must_match_frozen_identity(tmp_path):
    job, _ = bound_job(tmp_path, profile())
    document = _read(job / "document.json")
    document["source_profile_binding"] = {"version": "unrelated"}
    _write(job / "document.json", document)
    with pytest.raises(WorkflowError, match="document"):
        job_profile_binding(job)


def test_rules_cannot_be_rebound_in_place(tmp_path):
    job, rules = bound_job(tmp_path, profile())
    before = {path.name: path.read_bytes() for path in job.iterdir()}
    with pytest.raises(WorkflowError, match="新的明確工作版本"):
        freeze_job_rules(job, load_rules(default_rules_path()), profile(version="2.0.0"),
                         mode="library", source_sha256="a" * 64)
    assert before == {path.name: path.read_bytes() for path in job.iterdir()}
    assert load_job_rules(job) == rules


def test_new_job_marker_blocks_loss_of_all_frozen_artifacts(tmp_path):
    job, _ = bound_job(tmp_path)
    _write(job / "job.json", {"rules_binding_required": True})
    for name in FROZEN_FILES:
        if (job / name).exists():
            (job / name).unlink()
    with pytest.raises(WorkflowError, match="不能降級"):
        load_job_rules(job)


def test_new_inspect_discards_imported_profile_marker_without_mutating_extract(tmp_path):
    extracted = {"intake": {"source_sha256": "a" * 64, "units": "mm", "blockers": []},
                 "source_profile_binding": {"version": "foreign-project"}, "entities": [line()]}
    before = copy.deepcopy(extracted)
    with patch("dwg_semantic.intake.extract_document", return_value=extracted), patch("dwg_semantic.pipeline.review_job", return_value={}):
        inspect_source("synthetic.dwg", tmp_path / "inspected")
    assert extracted == before
    assert "source_profile_binding" not in _read(tmp_path / "inspected/document.json")
    assert job_profile_binding(tmp_path / "inspected") is None


def test_repeated_parent_handles_in_distinct_sources_do_not_cross_match():
    selected = profile()
    selected["layer_semantics"]["structural_add"] = ["ZZRC"]
    rules = load_rules(default_rules_path(), selected)
    parents = [{"type": "INSERT", "handle": "same", "layer": layer, "source_file": source,
                "owner_block": "*Model_Space"} for source, layer in (("a.dwg", "ZZRC"), ("b.dwg", "ZZW"))]
    child = line("child", "ZZW", source_file="b.dwg", instance_path="same/nested",
                 original_layer="ZZW", effective_layer="ZZW")
    assert not profile_review_requests({"entities": parents, "resolved_instances": [child]}, rules)
    child["source_file"] = "xref-without-unique-parent.dwg"
    requests = profile_review_requests({"entities": parents, "resolved_instances": [child]}, rules)
    ambiguity = next(row for row in requests if row["code"] == "parent_layer_evidence_ambiguous")
    assert ambiguity["source_entity_ids"] == ["child"]
    assert ambiguity["parent_layer_candidates"] == ["ZZRC", "ZZW"]
    assert profile_review_blockers([ambiguity], {"layer_mapping": {"ZZW": {"category": "architectural_wall", "reason": "general"}}})


def test_same_company_does_not_transfer_source_bound_decisions_to_another_job(tmp_path):
    library = tmp_path / "library"
    register(tmp_path, profile(), library)
    for index in (1, 2):
        source = tmp_path / f"source-{index}.json"
        _write(source, {"units": "mm", "entities": [line(f"project-{index}")]})
        inspect_source(source, tmp_path / f"job-{index}", source_profile="studio-a/plan@1.0.0", profile_library=library)
        if index == 1:
            decisions = _read(tmp_path / "job-1/decisions.json")
            decisions.update(floor_datum_m=123, object_overrides={"project-1": {"category": "column", "height_mm": 7777}})
            decisions["slabs"]["stair_opening_bindings"] = {"old-hole": {"applies_to_system_id": "old-system"}}
            _write(tmp_path / "job-1/decisions.json", decisions)
    first = job_profile_binding(tmp_path / "job-1")
    second = job_profile_binding(tmp_path / "job-2")
    assert first["profile_sha256"] == second["profile_sha256"]
    assert first["binding_sha256"] != second["binding_sha256"]
    decisions = _read(tmp_path / "job-2/decisions.json")
    assert decisions["object_overrides"] == {}
    assert "floor_datum_m" not in decisions
    assert "stair_opening_bindings" not in decisions["slabs"]


@pytest.mark.parametrize('wall_layer, window_layer', [('A-WALL-BW', 'A-WINDOW'), ('contour', 'upright')])
def test_names_that_conflict_with_repeated_facade_profiles_require_instance_decisions(wall_layer, window_layer):
    rules = load_rules(default_rules_path())
    rules["layer_semantics"]["architectural_wall"].append(wall_layer)
    rules["layer_semantics"]["curtain"].append(window_layer)
    edge = line("edge", wall_layer, end={"x": 4800, "y": 0})

    def profile_leaf(identity, x, *, depth=300, z=0, **fields):
        return {
            "entity_id": identity, "type": "LWPOLYLINE", "layer": window_layer, "closed": True,
            "vertices_world": [(x, 0, z), (x + 150, 0, z), (x + 150, depth, z), (x, depth, z)],
            **fields,
        }

    document = {
        "intake": {"units": "mm"},
        "entities": [
            edge, line("genuine-window-track", window_layer),
            profile_leaf("a", 300), profile_leaf("b", 900), profile_leaf("c", 1500),
            profile_leaf("compact-window-frame", 2200, depth=50),
            profile_leaf("on-other-level", 2600, z=500),
            profile_leaf("from-other-drawing", 3000, source_id="other"),
        ],
    }
    request, = profile_review_requests(document, rules)
    assert request["boundary_source_entity_id"] == "edge"
    assert request["profile_source_entity_ids"] == ["a", "b", "c"]
    assert request["status"] == "user_confirmation_required"

    decisions = {"layer_mapping": {window_layer: {"category": "column", "reason": "Blanket layer setting"}}}
    blocker, = profile_review_blockers([request], decisions)
    assert blocker["source_entity_ids"] == ["edge", "a", "b", "c"]
    decisions["slabs"] = {"confirmed_scope": True, "systems": [{"source_entity_ids": ["edge"]}]}
    decisions["object_overrides"] = {
        key: {"category": "curtain_accessory", "reason": "Reviewed the placed profile against the drawing."}
        for key in ("a", "b", "c")
    }
    assert not profile_review_blockers([request], decisions)
    decisions["object_overrides"].pop("c")
    assert profile_review_blockers([request], decisions)

    document["entities"].remove(next(row for row in document["entities"] if row["entity_id"] == "c"))
    assert not profile_review_requests(document, rules)

"""Explicit reusable source conventions and self-contained, frozen job rules.

The library is consulted only when selecting a new job's profile. Bound jobs
never consult it again. Hashes detect inconsistent artifacts; human approval
remains the separate source-bound review/approval workflow.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as _digest
from dwg_semantic.core.workflow_io import _write
from dwg_semantic.recognition.profile_schema import (
    PROFILE_SCHEMA,
    _token,
    profile_overrides,
    profile_selector,
    validate_profile,
)

RECORD_SCHEMA = "dwg-source-profile-record-v1"
BINDING_SCHEMA = "dwg-job-rules-binding-v1"
FROZEN_FILES = ("rules.base.json", "source-profile.json", "rules-binding.json")


def _read_json(path: Path) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"non-finite JSON value: {value}")

    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs,
                           parse_constant=reject_constant)
        if not isinstance(value, dict):
            raise ValueError("expected a JSON object")
        _digest(value)
        return value
    except (OSError, ValueError, TypeError) as error:
        raise WorkflowError(f"來源規則資料無法驗證 {path.name}: {error}") from error


def default_library() -> Path:
    explicit = os.environ.get("DWG_SKP_PROFILE_LIBRARY")
    return Path(explicit).expanduser() if explicit else Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "dwg-source-profiles"


def _profile_path(selector: str, library: Path | None) -> Path:
    try:
        prefix, version = selector.split("@")
        organization, identity = prefix.split("/")
    except ValueError as error:
        raise WorkflowError("請明確指定 organization/profile@version；不支援自動選取 latest。") from error
    for field, value in (("organization", organization), ("profile_id", identity), ("version", version)):
        _token(value, field)
    root = (Path(library) if library is not None else default_library()).resolve()
    path = (root / organization / identity / (version + ".json")).resolve()
    if root not in path.parents:
        raise WorkflowError("來源規則路徑超出規則庫。")
    return path


def _record(path: Path) -> dict:
    record = _read_json(path)
    if record.get("schema") != RECORD_SCHEMA:
        raise WorkflowError(f"來源規則庫記錄格式不符：{path}")
    profile = validate_profile(record.get("profile"))
    if record.get("profile_sha256") != _digest(profile):
        raise WorkflowError(f"來源規則庫版本雜湊不符：{path}")
    return profile


def select_profile(selector: str, library: Path | None = None) -> dict:
    profile = _record(_profile_path(selector, library))
    if profile_selector(profile) != selector:
        raise WorkflowError("來源規則庫路徑與身分／版本不符。")
    return profile


def register_profile(profile_file: Path, library: Path | None = None) -> dict:
    profile = validate_profile(_read_json(Path(profile_file)))
    selector = profile_selector(profile)
    target = _profile_path(selector, library)
    record = {"schema": RECORD_SCHEMA, "profile_sha256": _digest(profile), "profile": profile}
    target.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents a second process from replacing this version.
    try:
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    except FileExistsError:
        if _record(target) != profile:
            raise WorkflowError("同一來源規則版本已存在且內容不同；請建立新的明確版本。")
    return {"selector": selector, "profile_sha256": _digest(profile), "path": str(target)}


def list_profiles(library: Path | None = None, *, organization: str | None = None) -> list[dict]:
    root = (Path(library) if library is not None else default_library()).resolve()
    if organization is not None:
        _token(organization, "organization")
    result = []
    for path in sorted(root.glob("*/*/*.json")):
        if organization is not None and path.relative_to(root).parts[0] != organization:
            continue
        profile = _record(path)
        selector = profile_selector(profile)
        if _profile_path(selector, root) != path.resolve():
            raise WorkflowError(f"來源規則庫路徑與身分／版本不符：{path}")
        result.append({"selector": selector, "organization": profile["organization"],
                       "description": profile.get("description"), "profile_sha256": _digest(profile)})
    return result


def freeze_job_rules(job: Path, base_rules: dict, profile: dict | None, *, mode: str,
                     source_sha256: str) -> tuple[dict, dict]:
    """Write new-job snapshots, returning effective rules and their metadata pin."""
    from dwg_semantic.recognition.rules import load_rules
    job = Path(job)
    if any((job / name).exists() for name in (*FROZEN_FILES, "rules.json")):
        raise WorkflowError("本案規則已固定；變更來源規則需建立新的明確工作版本。")
    if mode not in {"library", "explicit_file", "unprofiled"} or (profile is None) != (mode == "unprofiled"):
        raise WorkflowError("來源規則選取模式與快照不符。")
    effective = load_rules(base_rules, profile=profile)
    identity = None
    if profile is not None:
        if profile.get("schema") == PROFILE_SCHEMA:
            validate_profile(profile)
            identity = {"kind": "source_profile", "selector": profile_selector(profile),
                        "profile_id": profile["profile_id"], "organization": profile["organization"],
                        "version": profile["version"], "profile_sha256": _digest(profile)}
        else:
            if mode == "library":
                raise WorkflowError("規則庫只接受可跨案重用的來源規則格式。")
            identity = {"kind": "legacy_file", "profile_id": profile.get("profile_id"),
                        "version": "unversioned-file", "profile_sha256": _digest(profile)}
        _write(job / "source-profile.json", profile)
    _write(job / "rules.base.json", base_rules)
    _write(job / "rules.json", effective)
    binding = {"schema": BINDING_SCHEMA, "mode": mode, "source_sha256": source_sha256,
               "base_rules_sha256": _digest(base_rules), "effective_rules_sha256": _digest(effective),
               "profile": identity}
    _write(job / "rules-binding.json", binding)
    return effective, {"schema": BINDING_SCHEMA, "sha256": _digest(binding)}


def _validated_job(job: Path, *, reader=None) -> tuple[dict, dict | None]:
    job = Path(job)
    read=reader or _read_json
    info = read(job / "job.json") if (job / "job.json").is_file() else {}
    pin = info.get("rules_binding")
    present = any((job / name).exists() for name in FROZEN_FILES)
    rules = read(job / "rules.json")
    if pin is None and not present:
        if info.get("source_profile") is not None or info.get("rules_binding_required"):
            raise WorkflowError("本案來源規則綁定遺失，不能降級使用舊案規則。")
        if (job / "document.json").is_file() and read(job / "document.json").get("source_profile_binding") is not None:
            raise WorkflowError("本案 document 仍有來源規則身分，固定綁定已遺失；不能降級使用舊案規則。")
        # Deliberately no default merging, registry lookup or legacy-file lookup.
        return rules, None
    if not isinstance(pin, dict) or pin.get("schema") != BINDING_SCHEMA:
        raise WorkflowError("本案來源規則綁定或 job.json 雜湊固定資料遺失。")
    binding = read(job / "rules-binding.json")
    if binding.get("schema") != BINDING_SCHEMA or _digest(binding) != pin.get("sha256"):
        raise WorkflowError("本案來源規則綁定雜湊不符。")
    if binding.get("mode") not in {"library", "explicit_file", "unprofiled"}:
        raise WorkflowError("本案來源規則綁定模式不符。")
    document = read(job / "document.json")
    if not binding.get("source_sha256") or binding["source_sha256"] != document.get("intake", {}).get("source_sha256"):
        raise WorkflowError("本案來源規則綁定的 DWG 來源雜湊不符。")
    base = read(job / "rules.base.json")
    if _digest(base) != binding.get("base_rules_sha256") or _digest(rules) != binding.get("effective_rules_sha256"):
        raise WorkflowError("本案固定規則快照雜湊不符；不能使用目前規則庫代替。")
    identity = binding.get("profile")
    profile = None
    if identity is not None:
        if not isinstance(identity, dict) or binding["mode"] == "unprofiled":
            raise WorkflowError("本案來源規則身分與模式不符。")
        profile = read(job / "source-profile.json")
        if identity.get("profile_sha256") != _digest(profile):
            raise WorkflowError("本案固定來源規則快照雜湊不符。")
        if identity.get("kind") == "source_profile":
            validate_profile(profile)
            expected = {"kind": "source_profile", "selector": profile_selector(profile),
                        "profile_id": profile["profile_id"], "organization": profile["organization"],
                        "version": profile["version"], "profile_sha256": _digest(profile)}
            if identity != expected:
                raise WorkflowError("本案來源規則身分／版本與固定快照不符。")
        elif identity.get("kind") != "legacy_file" or binding["mode"] != "explicit_file" or identity != {
            "kind": "legacy_file", "profile_id": profile.get("profile_id"),
            "version": "unversioned-file", "profile_sha256": _digest(profile)
        }:
            raise WorkflowError("本案明確指定的舊 profile 身分不符。")
    elif binding["mode"] != "unprofiled" or (job / "source-profile.json").exists():
        raise WorkflowError("本案來源規則快照或身分遺失／多出。")
    from dwg_semantic.recognition.rules import load_rules
    try:
        reproduced = load_rules(base, profile=profile)
    except (ValueError, TypeError, AttributeError) as error:
        raise WorkflowError(f"本案固定規則無法重現：{error}") from error
    if reproduced != rules:
        raise WorkflowError("本案有效規則與固定基礎／來源規則無法重現。")
    marker = document.get("source_profile_binding")
    if marker is not None and marker != _public_identity(binding):
        raise WorkflowError("本案 document 來源規則身分與固定綁定不符。")
    return rules, binding


def load_job_rules(job: Path) -> dict:
    """Return frozen effective rules, or an unchanged legacy rules.json.

    Missing/corrupt bound artifacts always raise WorkflowError. Registry changes
    are irrelevant. Old jobs without any binding artifacts remain readable;
    they never inherit current defaults or the file formerly named --profile.
    """
    return _validated_job(Path(job))[0]


def _public_identity(binding: dict | None) -> dict | None:
    if binding is None or binding["profile"] is None:
        return None
    return {**copy.deepcopy(binding["profile"]), "selection_mode": binding["mode"],
            "effective_rules_sha256": binding["effective_rules_sha256"],
            "binding_sha256": _digest(binding)}


def job_profile_binding(job: Path) -> dict | None:
    """Return validated profile identity/version/hashes; None for legacy/no profile."""
    return _public_identity(_validated_job(Path(job))[1])


def load_job_rule_context(job: Path, *, reader=None):
    """Validate frozen rules/profile together, sharing a command's input reader."""
    rules,binding=_validated_job(Path(job),reader=reader)
    return rules,_public_identity(binding)


def copy_job_rule_snapshots(source: Path, destination: Path) -> None:
    """Call alongside existing rules.json/job.json revision copying."""
    import shutil
    _validated_job(Path(source))
    for name in FROZEN_FILES:
        if (Path(source) / name).is_file():
            shutil.copy2(Path(source) / name, Path(destination) / name)


def profile_review_requests(document: dict, rules: dict) -> list[dict]:
    """Concrete per-job evidence gaps; never store these records in the library."""
    from dwg_semantic.recognition.mixed_roles import geometric_roles, mixed_role_requests
    geometry_requests = mixed_role_requests(document, rules)
    profile = rules.get("source_profile_conventions")
    if profile is None:
        return geometry_requests
    _, references = geometric_roles(document, rules)
    reference_ids = {key for row in references for key in row["source_entity_ids"]}
    validate_profile(profile)
    from dwg_semantic.recognition.rules import _matches
    from dwg_semantic.recognition.source_entities import _source, entity_key, model_entities
    semantics = profile_overrides(profile)["layer_semantics"]
    profile_terms = [term for terms in semantics.values() for term in terms]
    role_keys = {"architectural_wall": "wall", "structural": "structural", "wall_finish": "finish",
                 "opening": "opening", "curtain": "curtain", "curtain_accessory": "curtain",
                 "reference": "reference", "fire_protection_ignored": "opening"}

    def roles(layer):
        result = {role for category, role in role_keys.items()
                  if _matches(layer, rules.get("layer_semantics", {}).get(category, []))}
        if "finish" in result:
            result.discard("wall")
        return result

    def conflict(first, second=None):
        combined = first if second is None else first | second
        return len(combined) > 1 and not combined <= {"opening", "curtain"} and (second is None or not first & second)

    requests = {}
    entities = model_entities(document)
    # Containers remain evidence for explicit child-layer disagreements.
    ancestors = {}
    for ancestor in [*document.get("entities", []), *document.get("resolved_instances", [])]:
        if ancestor.get("type") not in {"INSERT", "BLOCK_REFERENCE"}:
            continue
        path = str(ancestor.get("instance_path") or ancestor.get("handle") or "").strip("/")
        ancestors.setdefault(path, {})[(_source(ancestor), str(ancestor.get("effective_layer") or ancestor.get("layer") or "0"))] = ancestor

    def add(code, layer, entity, **extra):
        evidence = {"code": code, "layer": layer, **extra}
        identity = "PROFILE-REVIEW:" + _digest(evidence)[:24]
        row = requests.setdefault(identity, {"id": identity, **evidence, "status": "user_confirmation_required",
                                             "source_entity_ids": [], "source_instances": []})
        source_id = entity_key(entity)
        if source_id not in row["source_entity_ids"]:
            row["source_entity_ids"].append(source_id)
            row["source_instances"].append({"entity_id": source_id, "original_layer": entity.get("original_layer", entity.get("raw_layer", entity.get("layer"))),
                                            "effective_layer": entity.get("effective_layer", entity.get("layer")),
                                            "block_layer": entity.get("block_layer"), "instance_path": entity.get("instance_path"),
                                            "source_file": entity.get("source_file"), "source_id": entity.get("source_id")})

    for entity in entities:
        if entity_key(entity) in reference_ids:
            continue
        original = str(entity.get("original_layer", entity.get("raw_layer", entity.get("layer", "0"))))
        effective = str(entity.get("effective_layer") or entity.get("layer") or "0")
        layer = effective if original in {"0", "Layer0"} else original
        actual_roles = roles(layer)
        if not _matches(layer, profile_terms):
            add("layer_not_in_selected_profile", layer, entity, suggested_roles=sorted(actual_roles),
                required="Confirm this layer's role in this job; update the library only as a separate explicit version.")
        if conflict(actual_roles):
            add("ambiguous_layer_semantics", layer, entity, role_candidates=sorted(actual_roles),
                required="Confirm a source-bound role; overlapping profile patterns do not authorize choosing one.")
        path = str(entity.get("instance_path") or "").strip("/")
        if original not in {"0", "Layer0"} and actual_roles:
            parts = path.split("/") if path else []
            candidates = []
            for i in range(len(parts), 0, -1):
                parent_path = "/".join(parts[:i])
                options = list(ancestors.get(parent_path, {}).values())
                same_source = [parent for parent in options if _source(parent) == _source(entity)]
                options = same_source or options
                if len({str(parent.get("effective_layer") or parent.get("layer") or "0") for parent in options}) > 1:
                    add("parent_layer_evidence_ambiguous", layer, entity, instance_path=parent_path,
                        parent_layer_candidates=sorted({str(parent.get("effective_layer") or parent.get("layer") or "0") for parent in options}),
                        required="Confirm the exact source instance; repeated handles across sources cannot select a parent.")
                    break
                if options:
                    candidates.append((parent_path, options[0]))
            if entity.get("block_layer"):
                candidates.append((path, {"layer": entity["block_layer"]}))
            for parent_path, parent in candidates:
                if not parent or parent is entity:
                    continue
                parent_layer = str(parent.get("effective_layer") or parent.get("layer") or "0")
                parent_roles = roles(parent_layer)
                if parent_roles and conflict(actual_roles, parent_roles):
                    add("parent_child_layer_conflict", layer, entity, parent_layer=parent_layer,
                        instance_path=parent_path, child_role_candidates=sorted(actual_roles),
                        parent_role_candidates=sorted(parent_roles), required="Confirm the affected placed child or its exact source-bound system.")
                    break
        for symbol in profile.get("symbol_conventions", []):
            if _matches(layer, symbol["layer_patterns"]) and entity.get("type") not in symbol["entity_types"]:
                add("symbol_evidence_mismatch", layer, entity, symbol_id=symbol["id"], meaning=symbol["meaning"],
                    actual_entity_type=entity.get("type"), expected_entity_types=symbol["entity_types"],
                    required="Review the actual symbol geometry and role; no dimensions or slab/host assignments are inherited.")
    return geometry_requests + [requests[key] for key in sorted(requests)]


def profile_review_blockers(requests: list[dict], decisions: dict) -> list[dict]:
    """Use existing job dispositions; none of these confirmations is an approval."""
    from dwg_semantic.recognition.mixed_roles import CODE, mixed_roles_decided
    blockers = []
    for request in requests:
        if request["code"] == CODE:
            if not mixed_roles_decided(request, decisions):
                blockers.append({"code": CODE, "request_id": request["id"], "layer": request["layer"],
                                 "source_entity_ids": request["source_entity_ids"], "details": request})
            continue
        configs = []
        for identity in request["source_entity_ids"]:
            override = decisions.get("object_overrides", {}).get(identity)
            config = override if override is not None else {} if request["code"] in {"parent_child_layer_conflict", "parent_layer_evidence_ambiguous"} else decisions.get("layer_mapping", {}).get(request["layer"], {})
            configs.append(config)
        # An exact source-bound recognition system choice already resolves the
        # same parent/child conflict in the automatic recognizer.
        system = decisions.get("recognition", {}).get("system_decisions", {}).get(request.get("instance_path"))
        resolved_system = request["code"] == "parent_child_layer_conflict" and isinstance(system, dict) and bool(system.get("reason"))
        if not resolved_system and not all(isinstance(config, dict) and config.get("category") in {
            "architectural_wall", "structural_wall", "column", "curtain", "curtain_accessory", "slab", "opening", "reference", "exclude"
        } and isinstance(config.get("reason"), str) and config["reason"].strip() for config in configs):
            blockers.append({"code": request["code"], "request_id": request["id"], "layer": request["layer"],
                             "source_entity_ids": request["source_entity_ids"], "details": request})
    return blockers


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Manage explicit, immutable DWG source conventions; never approve a job.")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list")
    listing.add_argument("--library", type=Path)
    listing.add_argument("--organization")
    adding = sub.add_parser("add")
    adding.add_argument("profile", type=Path)
    adding.add_argument("--library", type=Path)
    showing = sub.add_parser("show")
    showing.add_argument("selector")
    showing.add_argument("--library", type=Path)
    verifying = sub.add_parser("verify-job")
    verifying.add_argument("job", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            result = {"profiles": list_profiles(args.library, organization=args.organization)}
        elif args.command == "add":
            result = register_profile(args.profile, args.library)
        elif args.command == "show":
            profile = select_profile(args.selector, args.library)
            result = {"profile": profile, "profile_sha256": _digest(profile)}
        else:
            rules, binding = _validated_job(args.job)
            result = {"status": "pass", "rules_sha256": _digest(rules),
                      "compatibility": "frozen" if binding else "legacy_rules_json_only",
                      "profile": job_profile_binding(args.job)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Validate the rule override profile schema."""
from __future__ import annotations

import copy
import re
from typing import Any

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as _digest


PROFILE_SCHEMA = "dwg-source-profile-v1"

SEMANTICS = {"architectural_wall", "structural", "wall_finish", "opening", "curtain",
             "curtain_accessory", "sanitary", "reference", "excluded_from_wall_recovery",
             "fire_protection_ignored"}

SYMBOL_MEANINGS = {"door_opening", "window_opening", "fire_protection_opening"}

SYMBOL_TYPES = {"LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "INSERT",
                "BLOCK_REFERENCE", "SPLINE", "ELLIPSE"}

_TOKEN = re.compile(r"[a-z0-9][a-z0-9._-]{0,95}\Z")


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorkflowError(f"來源規則 {field} 必須是非空文字。")
    return value


def _token(value: Any, field: str) -> str:
    value = _text(value, field)
    if not _TOKEN.fullmatch(value) or value in {"latest", ".", ".."} or value.endswith((".", " ")):
        raise WorkflowError(f"來源規則 {field} 必須是明確版本／識別碼，使用小寫英文、數字、點、底線或連字號。")
    if value.split(".")[0] in {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}:
        raise WorkflowError(f"來源規則 {field} 使用了保留檔名。")
    return value


def _fields(value: Any, allowed: set[str], field: str) -> dict:
    if not isinstance(value, dict):
        raise WorkflowError(f"來源規則 {field} 必須是物件。")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise WorkflowError(f"來源規則 {field} 不允許本案資料或未支援欄位：{', '.join(unknown)}")
    return value


def _terms(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise WorkflowError(f"來源規則 {field} 必須是非空文字清單。")
    for item in value:
        _text(item, field)
        if item == "glob:":
            raise WorkflowError(f"來源規則 {field} 含空的 glob 模式。")
    return value


def validate_profile(profile: dict) -> dict:
    """Strict allowlist: no dimensions, handles, hosts, coordinates or approvals."""
    if not isinstance(profile, dict) or profile.get("schema") != PROFILE_SCHEMA:
        raise WorkflowError(f"來源規則 schema 必須是 {PROFILE_SCHEMA}；舊 --profile 檔案請直接明確指定，不可直接匯入規則庫。")
    _fields(profile, {"schema", "profile_id", "organization", "version", "description",
                      "layer_semantics", "symbol_conventions"}, "profile")
    _token(profile.get("profile_id"), "profile_id")
    _token(profile.get("version"), "version")
    organization = _fields(profile.get("organization"), {"id", "name", "kind"}, "organization")
    _token(organization.get("id"), "organization.id")
    _text(organization.get("name"), "organization.name")
    if organization.get("kind") not in {"studio", "developer", "other"}:
        raise WorkflowError("來源規則 organization.kind 必須是 studio、developer 或 other。")
    if "description" in profile:
        _text(profile["description"], "description")
    semantics = profile.get("layer_semantics", {})
    if not isinstance(semantics, dict):
        raise WorkflowError("來源規則 layer_semantics 必須是物件。")
    for key, value in semantics.items():
        if (key[:-4] if key.endswith("_add") else key) not in SEMANTICS:
            raise WorkflowError(f"來源規則不支援圖層用途：{key}")
        _terms(value, f"layer_semantics.{key}")
    symbols = profile.get("symbol_conventions", [])
    if not isinstance(symbols, list):
        raise WorkflowError("來源規則 symbol_conventions 必須是清單。")
    seen = set()
    for symbol in symbols:
        _fields(symbol, {"id", "meaning", "layer_patterns", "entity_types", "description"}, "symbol")
        identity = _token(symbol.get("id"), "symbol.id")
        if identity in seen:
            raise WorkflowError(f"來源規則符號 ID 重複：{identity}")
        seen.add(identity)
        if symbol.get("meaning") not in SYMBOL_MEANINGS:
            raise WorkflowError(f"來源規則不支援符號用途：{symbol.get('meaning')}")
        _terms(symbol.get("layer_patterns"), "symbol.layer_patterns")
        types = _terms(symbol.get("entity_types"), "symbol.entity_types")
        if not set(types) <= SYMBOL_TYPES:
            raise WorkflowError("來源規則符號含未支援的來源物件類型。")
        if "description" in symbol:
            _text(symbol["description"], "symbol.description")
    if not semantics and not symbols:
        raise WorkflowError("來源規則至少需要一項圖層或已支援的符號慣例。")
    _digest(profile)
    return copy.deepcopy(profile)


def profile_selector(profile: dict) -> str:
    return f"{profile['organization']['id']}/{profile['profile_id']}@{profile['version']}"


def profile_overrides(profile: dict) -> dict:
    """Compile only supported conventions into the existing classification rules."""
    profile = validate_profile(profile)
    declared = profile.get("layer_semantics", {})
    semantics = {}
    # Canonical JSON ignores object-key order. Replacements must therefore be
    # applied before additions regardless of the input file's key ordering.
    # Keep the historical generic/legacy merger unchanged.
    for category in sorted(SEMANTICS):
        additions = declared.get(category + "_add", [])
        if category in declared:
            semantics[category] = list(dict.fromkeys(declared[category] + additions))
        elif additions:
            semantics[category + "_add"] = copy.deepcopy(additions)
    for symbol in profile.get("symbol_conventions", []):
        target = "opening" if "opening" in semantics else "opening_add"
        semantics[target] = list(dict.fromkeys(semantics.get(target, []) + symbol["layer_patterns"]))
    return {"profile_id": profile_selector(profile), "layer_semantics": semantics,
            "source_profile_conventions": profile}

"""Load and match semantic layer rules."""
from __future__ import annotations

import copy
import fnmatch
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any


STAIR_LAYER_TERMS = ["stair", "strs", "樓梯", "楼梯"]


def default_rules_path() -> Path:
    return Path(__file__).resolve().parents[1] / "config" / "default_rules.json"


def load_rules(path: str | Path | dict[str, Any], profile: str | Path | dict[str, Any] | None = None) -> dict[str, Any]:
    rules = copy.deepcopy(path) if isinstance(path, dict) else json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(rules, dict):
        raise ValueError("Classification rules require a JSON object.")
    if profile is not None:
        overrides = profile if isinstance(profile, dict) else json.loads(Path(profile).read_text(encoding="utf-8-sig"))
        if not isinstance(overrides, dict):
            raise ValueError("Classification profile requires a JSON object.")
        from dwg_semantic.recognition.profile_schema import PROFILE_SCHEMA, profile_overrides
        if overrides.get("schema") == PROFILE_SCHEMA:
            overrides = profile_overrides(overrides)
        rules = _merge_rules(rules, overrides)
    policy = rules.get("policy", {})
    if not isinstance(policy, dict):
        raise ValueError("Classification rules policy requires a JSON object.")
    if policy.get("allow_handle_overrides") or policy.get("allow_coordinate_overrides"):
        raise ValueError("File-specific handle or coordinate overrides are forbidden by this classifier.")
    return rules


@lru_cache(maxsize=1024)
def _layer_matchers(terms: tuple[str, ...]):
    matchers = []
    for term in terms:
        term = term.casefold()
        if term.startswith("glob:"):
            matchers.append(re.compile(fnmatch.translate(term[5:])).match)
        elif term in {"strs", "glaz", "curt"}:
            matchers.append(re.compile(r"(?<![a-z0-9])" + term + r"(?![a-z0-9])").search)
        elif term and term.isascii():
            matchers.append(re.compile(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])").search)
        elif term:
            matchers.append(lambda value, term=term: term in value)
    return tuple(matchers)


def _matches(value: str | None, terms: list[str]) -> bool:
    """Match ASCII words at letter boundaries, Chinese substrings and explicit globs."""
    lowered = (value or "").casefold()
    return any(matches(lowered) for matches in _layer_matchers(tuple(terms)))


@lru_cache(maxsize=8192)
def _matches_layer(layer: str | None, terms: tuple[str, ...]) -> bool:
    return _matches(layer, terms)


def nonstructural_layer(layer: str | None, rules: dict[str, Any]) -> bool:
    semantics = rules.get("layer_semantics", {})
    return _nonstructural_layer(layer, tuple(semantics.get("sanitary", [])),
                                tuple(semantics.get("opening", [])),
                                tuple(semantics.get("excluded_from_wall_recovery", [])))


@lru_cache(maxsize=8192)
def _nonstructural_layer(layer, sanitary, opening, excluded):
    # Doors and windows have independent roles. Filled hatches can corroborate
    # existing boundaries, although hatch linework cannot recover wall edges.
    other_evidence = {*opening, "hatch"}
    return _matches(layer, sanitary) or _matches(layer, [term for term in excluded if term not in other_evidence])


def _merge_rules(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Merge objects, replace lists; a list key ending in _add appends terms."""
    result = copy.deepcopy(base)
    for key, value in overrides.items():
        if key.endswith("_add"):
            target = key[:-4]
            if not isinstance(value, list) or not isinstance(result.get(target, []), list):
                raise ValueError(f"{key} requires a list")
            result[target] = list(dict.fromkeys(result.get(target, []) + value))
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge_rules(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result

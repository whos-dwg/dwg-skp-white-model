"""Hash-bound plan envelopes shared with the SketchUp bridge."""
from __future__ import annotations

import hashlib
import json

from dwg_semantic.core.primitives import canonical_json


PLAN_SCHEMA = "dwg-skp-live-repair-plan-v1"


class LiveRepairError(ValueError):
    """A live repair cannot be proven safe from the supplied evidence."""

PLAN_ENVELOPE_SCHEMA = "dwg-skp-live-repair-plan-envelope-v2"

_SEAL_FIELDS = {"plan_sha256", "canonical_body_json", "body_json"}


def _plan_json(body):
    return canonical_json(body)


def seal_live_repair_plan(plan: dict) -> dict:
    """Bind the in-memory plan without retaining a second copy of its body."""
    plan.pop("canonical_body_json", None)
    body = {key: value for key, value in plan.items() if key not in _SEAL_FIELDS}
    plan["plan_sha256"] = hashlib.sha256(_plan_json(body).encode("utf-8")).hexdigest()
    return plan


def _validated_plan(raw):
    if not isinstance(raw, dict) or raw.get("schema") not in (PLAN_SCHEMA, PLAN_ENVELOPE_SCHEMA):
        raise LiveRepairError("即時修正計畫格式錯誤。")
    expected = raw.get("plan_sha256")
    envelope = raw["schema"] == PLAN_ENVELOPE_SCHEMA
    try:
        if envelope:
            if set(raw) != {"schema", "plan_sha256", "body_json"}:
                raise ValueError("invalid envelope fields")
            encoded = raw["body_json"]
        else:
            body = {key: value for key, value in raw.items() if key not in _SEAL_FIELDS}
            if "body_json" in raw:
                raise ValueError("unexpected envelope body")
            encoded = raw["canonical_body_json"] if "canonical_body_json" in raw else _plan_json(body)
        if not isinstance(encoded, str) or hashlib.sha256(encoded.encode("utf-8")).hexdigest() != expected:
            raise ValueError("body checksum mismatch")
        if envelope:
            body = json.loads(encoded)
            if not isinstance(body, dict) or body.get("schema") != PLAN_SCHEMA or _SEAL_FIELDS & body.keys():
                raise ValueError("invalid plan body")
        elif "canonical_body_json" in raw and _plan_json(json.loads(encoded)) != _plan_json(body):
            raise ValueError("canonical body differs from plan fields")
    except (TypeError, ValueError, OverflowError) as error:
        raise LiveRepairError("即時修正計畫雜湊不符；不得套用已變更的計畫。") from error
    return body, encoded, expected


def pack_live_repair_plan(plan: dict) -> dict:
    """Produce the disk/wire envelope using the bytes bound by confirmation."""
    _, encoded, digest = _validated_plan(plan)
    return {"schema": PLAN_ENVELOPE_SCHEMA, "plan_sha256": digest, "body_json": encoded}


def unwrap_live_repair_plan(raw: dict) -> dict:
    body, _, digest = _validated_plan(raw)
    return {**body, "plan_sha256": digest}


def validate_plan_digest(plan: dict) -> str:
    return _validated_plan(plan)[2]

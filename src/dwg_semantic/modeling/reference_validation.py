"""Geometry contract shared by review and native reference writing."""
import math


def _finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _point(value):
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(map(_finite_number, value))


def validate_references(payload):
    references = payload.get("references", [])
    if not isinstance(references, list):
        return [{"code": "invalid_2d_reference", "field": "references"}]
    issues = []
    for index, row in enumerate(references):
        prefix = f"references[{index}]"
        if not isinstance(row, dict):
            issues.append({"code": "invalid_2d_reference", "field": prefix})
            continue
        def issue(field):
            issues.append({"code": "invalid_2d_reference", "field": f"{prefix}.{field}",
                           "reference_id": row.get("id")})
        for field in ("name", "id", "tag"):
            value = row.get(field)
            if not isinstance(value, str) or not value.strip():
                issue(field)
        if not _finite_number(row.get("base_z_mm", 0)):
            issue("base_z_mm")
        segments = row.get("segments")
        if row.get("anchor_only") is True and segments == []:
            continue
        if not isinstance(segments, list) or not segments or row.get("anchor_only") is True:
            issue("segments")
            continue
        for number, segment in enumerate(segments):
            if not isinstance(segment, dict):
                issue(f"segments[{number}]")
                continue
            start, end = segment.get("start"), segment.get("end")
            if not (_point(start) and _point(end)) or tuple(start) == tuple(end):
                issue(f"segments[{number}]")
    return issues

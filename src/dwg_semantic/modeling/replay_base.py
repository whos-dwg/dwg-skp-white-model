"""Read and publish the source-validated building replay input."""
import hashlib
import json
from pathlib import Path

from dwg_semantic.core.decision_audit import atomic_bytes
from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.workflow_io import compact_json_bytes


REPLAY_BASE_FILE = "prepared-building-base.validated.json"


def resolve_building_replay_base(model, job_dir=None):
    base = model.get("building_replay_base")
    if isinstance(base, dict):
        return base
    if "building_replay_base_ref" not in model:
        return None
    ref = model["building_replay_base_ref"]
    if job_dir is None or not isinstance(ref, dict) or ref.get("file") != REPLAY_BASE_FILE:
        raise WorkflowError("樓板重算基底參照缺少有效的工作目錄或檔名。")
    job = Path(job_dir).resolve()
    path = job / REPLAY_BASE_FILE
    if path.resolve().parent != job:
        raise WorkflowError("樓板重算基底必須位於工作目錄內。")
    try:
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != ref.get("sha256"):
            raise WorkflowError("樓板重算基底 SHA-256 不符：" + REPLAY_BASE_FILE)
        base = json.loads(content)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise WorkflowError("無法讀取樓板重算基底：" + REPLAY_BASE_FILE) from error
    if not isinstance(base, dict):
        raise WorkflowError("樓板重算基底必須是 JSON 物件。")
    return base


def publish_building_replay_base(model, job_dir, *, publication=None):
    """Move an in-memory replay base into the same publication as its model."""
    base = model.pop("building_replay_base", None)
    if isinstance(base, dict):
        content = compact_json_bytes(base)
        sha256 = hashlib.sha256(content).hexdigest()
        if publication is None:
            path = Path(job_dir) / REPLAY_BASE_FILE
            if not path.is_file() or path.read_bytes() != content:
                atomic_bytes(path, content)
        else:
            publication.json(REPLAY_BASE_FILE, base, _content=content)
        model["building_replay_base_ref"] = {"file": REPLAY_BASE_FILE, "sha256": sha256}
    elif "building_replay_base_ref" in model:
        resolve_building_replay_base(model, job_dir)

"""Shared workflow IO and immutable source freshness; no modeling entry points."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import uuid4

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file


@contextmanager
def scoped_temporary_directory(*, prefix, directory=None, fallback=None):
    """Create scratch before yielding, so application I/O is never retried."""
    def create(stack, parent):
        if os.name != 'nt':
            return Path(stack.enter_context(tempfile.TemporaryDirectory(prefix=prefix, dir=parent)))
        # Python's Windows 0700 ACL may exclude the sandbox identity. Inherit
        # the chosen directory's ACL for this unique child.
        path = Path(parent or tempfile.gettempdir()) / (prefix + uuid4().hex)
        path.mkdir()
        stack.callback(shutil.rmtree, path)
        return path

    with ExitStack() as stack:
        try:
            if directory is not None:
                Path(directory).mkdir(parents=True, exist_ok=True)
            path = create(stack, directory)
        except OSError:
            if fallback is None:
                raise
            fallback.mkdir(parents=True, exist_ok=True)
            path = create(stack, fallback)
        yield path


def job_temporary_directory(job, *, prefix):
    """Use job-local scratch when configured or platform temp is unavailable."""
    return scoped_temporary_directory(prefix=prefix, directory=os.environ.get('DWG_SKP_TMP_DIR') or None,
                                      fallback=Path(job) / '.tmp')


def _read(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(value, dict) and value.get('schema') == 'dwg-skp-model-v2' and 'model_evidence_ref' in value:
        return restore_model_evidence(value, path.parent)
    return value


def _write(path: Path, data: Any) -> None:
    content = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode('utf-8')
    _write_bytes_if_changed(path, content)


def _write_compact(path: Path, data: Any) -> None:
    _write_bytes_if_changed(path, compact_json_bytes(data))


def compact_json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + "\n").encode('utf-8')


def _write_bytes_if_changed(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Avoid timestamp/hash invalidation and a second write of identical output.
    try:
        if path.stat().st_size == len(content) and path.read_bytes() == content:
            return
    except FileNotFoundError:
        pass
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.dwg-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


_source_digests = ContextVar("source_digests", default=None)


@contextmanager
def source_digest_scope():
    token = _source_digests.set({})
    try:
        yield
    finally:
        _source_digests.reset(token)


def source_digest(path: Path | str) -> str:
    """Reuse hashes for unchanged CAD files during one command."""
    cache = _source_digests.get()
    if cache is None:
        return digest_file(path)
    path = Path(path).resolve()
    before = path.stat()
    signature = (before.st_size, before.st_mtime_ns, before.st_ctime_ns, before.st_ino, before.st_dev)
    entry = cache.get(path)
    if entry is not None and entry[0] == signature:
        return entry[1]
    digest = digest_file(path)
    after = path.stat()
    if signature != (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino, after.st_dev):
        raise WorkflowError(f"計算雜湊期間來源或參照已改變：{path}")
    cache[path] = (signature, digest)
    return digest


def source_disk_state(document: dict) -> tuple[str | None, list[str]]:
    """Observe the main DWG digest separately from hard source/XREF failures."""
    intake = document.get("intake", {})
    issues = []
    main_sha256 = None
    entries = [{"path": intake.get("source_path"), "sha256": intake.get("source_sha256"), "status": "loaded"}, *intake.get("dependencies", [])]
    for index, entry in enumerate(entries):
        path, expected = entry.get("path"), entry.get("sha256")
        if not path or not expected:
            if entry.get("status") not in {"overlay_skipped", "not_used"}:
                issues.append(f"來源或參照缺少可驗證的路徑／雜湊：{path}")
            continue
        candidate = Path(path)
        try:
            actual = source_digest(candidate)
        except FileNotFoundError:
            issues.append(f"來源或參照已不存在：{path}")
            continue
        except (OSError, WorkflowError) as error:
            issues.append(f"來源或參照無法讀取：{path}（{error}）")
            continue
        if index == 0:
            main_sha256 = actual
        elif actual != expected:
            issues.append(f"來源或參照已改變，請重新解析：{path}")
    return main_sha256, issues


def _source_freshness(document: dict, *, expected_main_sha256: str | None = None) -> list[str]:
    actual, issues = source_disk_state(document)
    intake = document.get("intake", {})
    if actual is not None and actual != (expected_main_sha256 or intake.get("source_sha256")):
        issues.insert(0, f"來源或參照已改變，請重新解析：{intake.get('source_path')}")
    return issues


EVIDENCE_REF = 'model_evidence_ref'


def _evidence_name(sha256):
    return 'model-evidence-' + sha256 + '.json'


def evidence_ref(model):
    ref = model.get(EVIDENCE_REF)
    if EVIDENCE_REF not in model:
        return None
    if (not isinstance(ref, dict) or not isinstance(ref.get('sha256'), str)
        or not re.fullmatch('[0-9a-f]{64}', ref['sha256']) or ref.get('file') != _evidence_name(ref['sha256'])):
        raise WorkflowError('模型證據附檔參照無效。')
    return ref


def restore_model_evidence(model, job):
    ref = evidence_ref(model)
    if ref is None:
        return model
    path = Path(job) / ref['file']
    if path.resolve().parent != Path(job).resolve():
        raise WorkflowError('模型證據附檔必須位於工作目錄內。')
    try:
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != ref['sha256']:
            raise WorkflowError('模型證據附檔 SHA-256 不符：' + path.name)
        fields = json.loads(content)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise WorkflowError('無法讀取模型證據附檔：' + path.name) from error
    if not isinstance(fields, dict) or (model.keys() | {EVIDENCE_REF}) & fields.keys():
        raise WorkflowError('模型證據附檔欄位無效。')
    return {**{key: value for key, value in model.items() if key != EVIDENCE_REF}, **fields}


def evidence_hashes(path):
    ref = evidence_ref(json.loads(path.read_bytes()))
    return {ref['file']: ref['sha256']} if ref else {}


def copy_model_evidence(plan_path, destination):
    for name in evidence_hashes(plan_path):
        target = Path(destination) / name
        if not target.exists():
            shutil.copy2(plan_path.parent / name, target)

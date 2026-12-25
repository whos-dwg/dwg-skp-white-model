"""Command-local input versions and intended output bytes; never authority.

The caller chooses strong source/runtime/parent boundaries. A batch only
coalesces intermediate values; each target retains a content precondition and
an immediate comparison with its intended bytes, including unchanged writes.
"""
import hashlib
import os
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.decision_audit import atomic_bytes, encoded
from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.recognition.job_snapshot import JobSnapshot


if os.name == 'nt':
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [('creation_time', ctypes.c_int64), ('access_time', ctypes.c_int64),
                    ('write_time', ctypes.c_int64), ('change_time', ctypes.c_int64),
                    ('attributes', wintypes.DWORD)]

    _file_info = ctypes.WinDLL('kernel32', use_last_error=True).GetFileInformationByHandleEx
    _file_info.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _file_info.restype = wintypes.BOOL


def _file_version(stream):
    stat = os.fstat(stream.fileno())
    change_time = stat.st_ctime_ns
    if os.name == 'nt':
        # st_ctime on Windows is creation time. NTFS change time also sees
        # writes that restore the original mtime and leave size intact.
        info = FileBasicInfo()
        if not _file_info(msvcrt.get_osfhandle(stream.fileno()), 0, ctypes.byref(info), ctypes.sizeof(info)):
            return None
        change_time = info.change_time
    if not change_time or not stat.st_ino:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, change_time


def rollback_writes(writes):
    """Restore only this operation's bytes, with atomic per-file replacement."""
    failures = []
    for path, before, intended in reversed(writes):
        def require_intended():
            if not path.is_file() or path.read_bytes() != intended:
                raise _ExternalWrite

        try:
            if before is None:
                require_intended()
                path.unlink()
            elif before != intended:
                atomic_bytes(path, before, before_replace=require_intended)
        except _ExternalWrite:
            continue
        except OSError as error:
            failures.append((path.name, error))
    if failures:
        raise WorkflowError('無法回復發布檔案：' + ', '.join(name for name, _ in failures)) from failures[0][1]


class _ExternalWrite(Exception):
    pass


class Publication:
    def __init__(self, job, expected):
        self.job = Path(job).resolve()
        self.hashes = dict(expected)
        self.inputs = JobSnapshot(self.job)
        self.inputs.hashes = dict(expected)
        self.inputs.present = {name: True for name in expected}
        self.pending = {}
        self.versions = {}

    def read(self, name):
        # The snapshot checks actual bytes against the supplied version on its
        # first read. Consumers can mutate their copies without changing it.
        if name not in self.hashes:
            raise WorkflowError('工作快照沒有已驗證的輸入版本：' + name)
        return deepcopy(self.inputs.read(self.job / name))

    def verify_file(self, name):
        path = self.job / name
        expected = self.hashes.get(name)
        if ((expected is None and path.exists()) or
                (expected is not None and (not path.is_file() or digest_file(path) != expected))):
            raise WorkflowError('發布檔案或自身預期版本已改變：' + name)

    def verify(self):
        actual = {p.name for p in self.job.iterdir() if p.is_file()}
        if actual != set(self.hashes):
            raise WorkflowError('發布檔案清單已改變：' + ','.join(sorted(actual ^ set(self.hashes))))
        for name, expected in self.hashes.items():
            with (self.job / name).open('rb') as stream:
                version = _file_version(stream)
                if version is not None and self.versions.get(name) == (expected, version):
                    continue
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
                after = _file_version(stream)
                if actual != expected or version != after:
                    raise WorkflowError('發布檔案或自身預期版本已改變：' + name)
                self.versions[name] = (actual, after)

    def json(self, name, value, *, _content=None):
        value = deepcopy(value)
        self.pending[name] = (True, value, encoded(value) if _content is None else _content)

    def text(self, name, value):
        # Preserve the existing write_text(newline=None, encoding='utf-8') bytes.
        self.pending[name] = (False, None, value.replace('\n', os.linesep).encode('utf-8'))

    def flush(self, *, rollback=None):
        """Publish serialized bytes and track their hashes without reading them back."""
        for name, (is_json, value, content) in self.pending.items():
            path = self.job / name
            before = path.read_bytes() if path.is_file() else None
            actual = hashlib.sha256(before).hexdigest() if before is not None else None
            if actual != self.hashes.get(name) or (before is None and path.exists()):
                raise WorkflowError('發布檔案或自身預期版本已改變：' + name)
            expected = hashlib.sha256(content).hexdigest()
            if before != content:
                if rollback is not None:
                    rollback.append((path, before, content))
                atomic_bytes(path, content, before_replace=lambda: self.verify_file(name))
                self.versions.pop(name, None)
            self.hashes[name] = expected
            self.inputs.hashes[name] = expected
            self.inputs.present[name] = True
            if is_json:
                self.inputs.values[name] = value
        self.pending.clear()

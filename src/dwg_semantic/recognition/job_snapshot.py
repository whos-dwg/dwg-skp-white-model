"""One parsed input per command, with byte hashes and an end-of-read drift guard.

Consumers of this snapshot treat values as read-only while validating rules.
It is neither a persistent cache nor evidence of the state of a native model.
"""
import hashlib
import json
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.workflow_io import _write_bytes_if_changed, compact_json_bytes


class JobSnapshot:
    def __init__(self, job):
        self.job=Path(job).resolve()
        self.values={}
        self.hashes={}
        self.present={}
        self.stamps={}

    @staticmethod
    def _stamp(path):
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev

    def write_compact(self, name, value, *, _serialized=None):
        """Record bytes just written by this command for an owned handoff."""
        path = self.job / name
        if path.resolve().parent != self.job:
            raise WorkflowError('工作快照只能寫入本工作根目錄的直接輸入。')
        name = path.name
        raw = compact_json_bytes(value) if _serialized is None else _serialized
        _write_bytes_if_changed(path, raw)
        self.hashes[name] = hashlib.sha256(raw).hexdigest()
        self.present[name] = True
        self.stamps[name] = self._stamp(path)
        self.values[name] = value

    def read(self, path):
        path=Path(path).resolve()
        if path.parent!=self.job:
            raise WorkflowError('工作快照只能讀取本工作根目錄的直接輸入。')
        name=path.name
        stamp = self._stamp(path)
        if name in self.stamps and stamp != self.stamps[name]:
            raise WorkflowError('工作資料在讀取期間已變更：'+name)
        if name not in self.values:
            if self.present.get(name) is False:
                raise WorkflowError('工作資料在讀取期間新增：'+name)
            raw=path.read_bytes()
            sha=hashlib.sha256(raw).hexdigest()
            if name in self.hashes and self.hashes[name]!=sha:
                raise WorkflowError('工作資料在讀取期間已變更：'+name)
            self.hashes[name]=sha
            value=json.loads(raw.decode('utf-8-sig'))
            if isinstance(value, dict) and value.get('schema') == 'dwg-skp-model-v2' and 'model_evidence_ref' in value:
                from dwg_semantic.core.workflow_io import evidence_ref, restore_model_evidence
                ref = evidence_ref(value)
                value = restore_model_evidence(value, self.job)
                if ref['file'] in self.hashes and self.hashes[ref['file']] != ref['sha256']:
                    raise WorkflowError('工作快照中的模型證據版本已改變：' + ref['file'])
                self.hashes[ref['file']] = ref['sha256']
                self.present[ref['file']] = True
            if stamp != self._stamp(path):
                raise WorkflowError('工作資料在讀取期間已變更：'+name)
            self.values[name]=value
            self.present[name]=True
            self.stamps[name] = stamp
        return self.values[name]

    def take(self, path):
        """Transfer a value to a caller that may edit it, leaving the disk binding."""
        value = self.read(path)
        self.values.pop(Path(path).resolve().name)
        return value

    def track(self, names):
        for name in names:
            path=self.job/name
            exists=path.is_file()
            self.present.setdefault(name,exists)
            if exists and name not in self.hashes:
                self.hashes[name]=digest_file(path)

    def verify(self):
        for name,exists in self.present.items():
            path=self.job/name
            if path.is_file()!=exists or (exists and digest_file(path)!=self.hashes[name]):
                raise WorkflowError('工作資料在讀取期間已變更；請重新讀取：'+name)

"""Shared checks and geometry signature for current CAD selection."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess

from dwg_semantic.core.primitives import coerce_number, finite_number, json_sha256 as _digest
from dwg_semantic.intake.cad_environment import _path_key


def _error(message):
    from dwg_semantic.core.live_plan_contract import LiveRepairError
    return LiveRepairError(message)


def _finite(value):
    if isinstance(value,bool):raise _error('CAD 幾何數值不能是布林值。')
    try:result=coerce_number(value)
    except (ValueError,TypeError):raise _error('CAD 幾何缺少有限數值。')
    if not finite_number(result):raise _error('CAD 幾何含非有限數值。')
    return result


def require_fresh_selection(selection, *, max_age_seconds=30):
    try:
        observed=datetime.fromisoformat(selection['observed_at_utc'].replace('Z','+00:00'))
        if observed.tzinfo is None:raise ValueError('timezone required')
        age=(datetime.now(timezone.utc)-observed).total_seconds()
    except (KeyError,AttributeError,TypeError,ValueError):
        raise _error('即時 CAD 輪廓需要具時區的實際讀取時間。')
    if age < -5 or age > max_age_seconds:
        raise _error('CAD 即時選取已過期；請重新讀取目前 Pickfirst 選取再規劃／套用。')


def selection_geometry_signature(selection):
    return _digest({'document':_path_key(selection.get('document',{}).get('path')),
        'objects':[{k:obj.get(k)for k in ('handle','object_type','geometry','bounding_box')}|
                   {'layer':obj.get('properties',{}).get('Layer')}
                   for obj in selection.get('objects',[])]})


def capture_selection(source_path, output):
    """Read the native Pickfirst set without issuing AutoCAD commands."""
    from dwg_semantic.core.workflow_io import _read

    shell = shutil.which("pwsh") or shutil.which("powershell.exe")
    if os.name != "nt" or not shell:
        raise _error("CAD Pickfirst 即時讀取需要 Windows AutoCAD 與 PowerShell。")
    helper = Path(__file__).with_name("adapters") / "ReadActiveSelection2026.ps1"
    try:
        process = subprocess.run([shell, "-NoProfile", "-File", str(helper), "-SourcePath", str(source_path),
                                  "-OutputPath", str(output)], capture_output=True, text=True, encoding="utf-8-sig",
                                 errors="replace", timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise _error("CAD Pickfirst 唯讀快照未完成，請重新讀取目前圖面。") from error
    if process.returncode:
        raise _error("CAD Pickfirst 唯讀快照失敗：" + process.stderr.strip())
    try:
        return _read(Path(output))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise _error("CAD Pickfirst 未回傳有效快照。") from error


def _fail(message):
    from dwg_semantic.core.live_plan_contract import LiveRepairError
    raise LiveRepairError(message)

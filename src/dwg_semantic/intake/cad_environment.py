"""Locate AutoCAD and run a bounded read process."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path


def _find_autocad() -> Path | None:
    explicit = os.environ.get("DWG_LAYERED_ACCORECONSOLE")
    if explicit:
        candidate = Path(explicit)
        return candidate if candidate.is_file() else None
    found = shutil.which("accoreconsole.exe")
    if found and not re.search(r"AutoCAD LT", found, re.IGNORECASE):
        return Path(found)
    root = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Autodesk"
    matches = sorted((path for path in root.glob("AutoCAD */accoreconsole.exe")
                      if re.fullmatch(r"AutoCAD 20\d{2}", path.parent.name)), reverse=True) if root.exists() else []
    return matches[0] if matches else None


def _run(command: list[str], *, directory: Path, env: dict[str, str], timeout: int, log: Path) -> subprocess.CompletedProcess:
    # File output avoids inherited pipe handles making timeout cleanup hang when
    # AutoCAD launches a licensing or reporting subprocess.
    timed_out = False
    with log.open("wb") as stream:
        process = subprocess.Popen(command, cwd=directory, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            process.wait(timeout=10)
    value = log.read_bytes()
    encoding = "utf-16-le" if value[:200].count(b"\0") > 15 else "utf-8"
    log.write_text(value.decode(encoding, errors="replace"), encoding="utf-8")
    if timed_out:
        raise RuntimeError(f"engine_timeout_after_{timeout}s; diagnostics={log}")
    return subprocess.CompletedProcess(command, process.returncode, b"", b"")


def _path_key(value: str | Path | None) -> str:
    if not value:
        return ""
    return str(Path(value).expanduser().resolve()).replace("/", "\\").casefold()

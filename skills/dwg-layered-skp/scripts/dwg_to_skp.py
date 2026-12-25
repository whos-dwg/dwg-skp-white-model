"""Portable entry point for the installed skill; no project paths required."""
from pathlib import Path
import os
import sys

HERE = Path(__file__).resolve().parent
dependencies = os.environ.get("DWG_SKP_DEPENDENCIES", "").split(os.pathsep)
dependencies.append(str(HERE / ".deps"))
for directory in reversed(dependencies):
    if directory and Path(directory).is_dir():
        sys.path.insert(0, directory)
sys.path.insert(0, str(HERE / "runtime"))

from dwg_semantic.pipeline import main

if __name__ == "__main__":
    raise SystemExit(main())

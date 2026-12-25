"""Test-only provenance capture around the real portable CLI, without mocking it."""
import hashlib
import json
from pathlib import Path
import runpy
import sys

entry, evidence, *arguments = sys.argv[1:]
entry = Path(entry).resolve()
sys.argv = [str(entry), *arguments]
code = 0
try:
    runpy.run_path(str(entry), run_name="__main__")
except SystemExit as error:
    code = error.code if isinstance(error.code, int) else (0 if error.code is None else 1)
except BaseException:
    code = 1
    raise
finally:
    modules = {}
    for name in ("dwg_semantic", "dwg_semantic.pipeline", "dwg_semantic.command_summary",
                 "dwg_semantic.workflow_observation", "dwg_semantic.run_monitor"):
        module = sys.modules.get(name)
        path = Path(module.__file__).resolve() if module and module.__file__ else None
        if path:
            modules[name] = {"path": str(path),
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    Path(evidence).write_bytes((json.dumps({
        "entry": str(entry), "entry_sha256": hashlib.sha256(entry.read_bytes()).hexdigest(),
        "argv": sys.argv, "executable": sys.executable, "exit_code": code,
        "modules": modules, "test_probe_only": True,
        "isolated": sys.flags.isolated, "no_site": sys.flags.no_site,
        "dont_write_bytecode": sys.flags.dont_write_bytecode,
    }, ensure_ascii=True, indent=2) + "\n").encode("ascii"))
raise SystemExit(code)

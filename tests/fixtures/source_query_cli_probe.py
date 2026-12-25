"""Observe the unchanged portable launcher and forbid native SDK access."""
import json
import os
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

entry, runtime, evidence, *arguments = sys.argv[1:]
entry, runtime, evidence = Path(entry).resolve(), Path(runtime).resolve(), Path(evidence).resolve()
for directory in reversed(os.environ.get('DWG_SKP_DEPENDENCIES', '').split(os.pathsep)):
    if directory:
        sys.path.insert(0, directory)
sys.path.insert(0, str(runtime))
sys.argv = [str(entry), *arguments]
code = 0
with patch('dwg_semantic.skp_native.discover_library', side_effect=AssertionError('L2 forbids SDK discovery')) as discovery, \
     patch('dwg_semantic.skp_native.Native', side_effect=AssertionError('L2 forbids native SDK construction')) as native:
    try:
        runpy.run_path(str(entry), run_name='__main__')
    except SystemExit as error:
        code = error.code if isinstance(error.code, int) else 0 if error.code is None else 1
    finally:
        modules = {name: str(Path(module.__file__).resolve()) for name, module in sys.modules.items()
            if (name == 'dwg_semantic' or name.startswith('dwg_semantic.')) and getattr(module, '__file__', None)}
        evidence.write_text(json.dumps({'entry': str(entry), 'exit_code': code, 'modules': modules,
            'sdk_discovery_calls': discovery.call_count, 'native_construction_calls': native.call_count,
            'launcher_replaced': False, 'isolated': sys.flags.isolated, 'no_site': sys.flags.no_site},
            ensure_ascii=False, indent=2), encoding='utf-8')
raise SystemExit(code)

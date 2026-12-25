"""Exercise the product parser in isolation; substitute only the native boundary.

The supplied source tree is used directly. No installed/frozen runtime or dirty
PowerShell adapter is copied or executed. Call counters are independent spies.
"""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

source, evidence, *arguments = sys.argv[1:]
source, evidence = Path(source).resolve(), Path(evidence).resolve()
for directory in reversed(os.environ['DWG_SKP_DEPENDENCIES'].split(os.pathsep)):
    sys.path.insert(0, directory)
sys.path.insert(0, str(source))

from dwg_semantic import pipeline, classifier, plan_recognition, modeling, slab_modeling, native_preflight, base_assembly
from dwg_semantic.review_cache import runtime_fingerprint

forbid = os.environ.get('ADJ003_FORBID_PHYSICAL') == '1'
spies = {}
def boundary(payload, cache):
    return {'schema':'dwg-native-preflight-v1','available':False,
            'status':'test_native_boundary_substitute','checks':[]}

with ExitStack() as stack:
    for module, name in ((classifier, 'attach_automatic_plan'), (plan_recognition, 'recognize_plan'),
        (modeling, 'prepare_model'), (slab_modeling, 'prepare_slabs'),
        (native_preflight, 'prepare_review_geometry'), (base_assembly, 'assemble_building_base')):
        target = getattr(module, name)
        spies[name] = stack.enter_context(patch.object(module, name,
            side_effect=AssertionError('Pure presentation reached physical engine: ' + name) if forbid else None,
            wraps=target))
    spies['native_preflight_boundary'] = stack.enter_context(patch.object(native_preflight, 'probe_native_geometry',
        side_effect=AssertionError('Pure presentation reached SDK preflight boundary') if forbid else boundary))
    spies['native_sdk_construction'] = stack.enter_context(patch('dwg_semantic.skp_native.Native',
        side_effect=AssertionError('This fixed contract never constructs an actual SDK model')))
    stack.enter_context(patch('dwg_semantic.change_impact.native_identity',
        return_value={'available':False,'test_boundary_substitute':True}))
    code = 1
    try:
        code = pipeline.main(arguments)
    finally:
        modules = {name:str(Path(module.__file__).resolve()) for name,module in sys.modules.items()
            if (name == 'dwg_semantic' or name.startswith('dwg_semantic.')) and getattr(module,'__file__',None)}
        evidence.write_text(json.dumps({'exit_code':code,'argv':arguments,'product_source':str(source),
            'runtime_sha256':runtime_fingerprint(),'modules':modules,
            'independent_calls':{name:spy.call_count for name,spy in spies.items()},
            'physical_calls_forbidden':forbid,'native_boundary':'test_substitute_not_SDK_validation',
            'isolated':sys.flags.isolated,'no_site':sys.flags.no_site},ensure_ascii=False,indent=2),encoding='utf-8')
raise SystemExit(code)

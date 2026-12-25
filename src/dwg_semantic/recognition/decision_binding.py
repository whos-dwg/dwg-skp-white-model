"""Identity of source-bound decision context."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.primitives import digest_file, json_sha256 as digest


SCHEMA = 'dwg-skp-decision-context-v1'


def runtime_identity():
    root = Path(__file__).parents[1]
    files = {p.relative_to(root).as_posix(): digest_file(p) for p in sorted(root.rglob('*'))
             if p.is_file() and '__pycache__' not in p.parts and p.suffix in ('.py', '.cs', '.csproj')}
    for bridge in (root.parents[1] / 'skills/dwg-layered-skp/scripts/sketchup/dwg_live_repair_bridge.rb',
                   root.parents[1] / 'sketchup/dwg_live_repair_bridge.rb'):
        if bridge.is_file():
            files['bridge'] = digest_file(bridge)
            break
    return digest(files)


def initial_binding(document, decisions):
    """The native writer is called only after the normal review/approval gate."""
    return {'schema': SCHEMA, 'source_sha256': document.get('intake', {}).get('source_sha256'),
            'decisions_sha256': digest(decisions),
            'profile': deepcopy(document.get('source_profile_binding')),
            **({'planar_geometry_contract':_planar_contract(decisions)}if _planar_contract(decisions)else{}),
            'runtime_sha256': runtime_identity()}


def _planar_contract(decisions):
    if any(r.get('native_endcap_throat')is not None for r in
           (decisions or{}).get('recognition',{}).get('source_network',{}).get('opening_host_alignment_overrides',{}).values()):
        from dwg_semantic.recognition.canonical_arrangement import SCHEMA as contract
        return contract

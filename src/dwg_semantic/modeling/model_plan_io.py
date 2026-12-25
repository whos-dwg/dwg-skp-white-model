"""Keep large model plans portable with byte-verified audit evidence."""

import hashlib
import re
import shutil
from pathlib import Path

from dwg_semantic.core.decision_audit import atomic_bytes, encoded
from dwg_semantic.core.workflow_io import EVIDENCE_REF, _evidence_name, compact_json_bytes
from dwg_semantic.modeling.replay_base import publish_building_replay_base


MODEL_PLAN_LIMIT = 10_000_000
LARGE_FIELDS = ('references', 'wall_under_roof_audit', 'final_source_accounting',
                'opening_height_recipe', 'slab_audit', 'initial_component_index')


def publish_model_plan(model, job, *, publication=None):
    """Publish evidence before the plan that names it and return its bindings."""
    def write(name, value, content):
        if publication is None:
            path = Path(job) / name
            if not path.is_file() or path.read_bytes() != content:
                atomic_bytes(path, content)
        else:
            publication.json(name, value, _content=content)

    publish_building_replay_base(model, job, publication=publication)
    content = compact_json_bytes(model)
    evidence = {}
    plan = model
    if len(content) >= MODEL_PLAN_LIMIT:
        fields = {key: model[key] for key in LARGE_FIELDS if key in model}
        plan = {key: value for key, value in model.items() if key not in fields}
        # An unusually large geometry or blocker inventory can also exceed
        # the limit. Keep identity and counts in the compact root in that case.
        if len(compact_json_bytes(plan)) >= MODEL_PLAN_LIMIT - 256:
            header = {'schema', 'units', 'counts', 'source_manifest', 'building_replay_base_ref',
                      'document_digest', 'classification_digest', 'decisions_digest'}
            fields.update({key: value for key, value in plan.items() if key not in header})
            plan = {key: value for key, value in plan.items() if key in header}
            if len(compact_json_bytes(plan)) >= MODEL_PLAN_LIMIT - 256:
                fields.update({key: value for key, value in plan.items() if key not in {'schema', 'units'}})
                plan = {key: value for key, value in plan.items() if key in {'schema', 'units'}}
        raw_evidence = compact_json_bytes(fields)
        sha256 = hashlib.sha256(raw_evidence).hexdigest()
        name = _evidence_name(sha256)
        plan[EVIDENCE_REF] = {'file': name, 'sha256': sha256}
        evidence[name] = sha256
        content = compact_json_bytes(plan)
        write(name, fields, raw_evidence)
    elif len(content) < MODEL_PLAN_LIMIT // 2:
        pretty = encoded(model)
        if len(pretty) < MODEL_PLAN_LIMIT:
            content = pretty
    write('model.plan.json', plan, content)
    return evidence

"""One source-bound decision context for every sync geometry engine.

Job files describe intent. Native provenance describes applied geometry. Neither
a registry update nor an edited draft is an instruction to replace that geometry.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.core.workflow_io import _read
from dwg_semantic.recognition import decision_binding
from dwg_semantic.recognition.decision_binding import (
    SCHEMA,
    _planar_contract,
    initial_binding,
)


def bind_review_payload(job, document, decisions, payload):
    """Run after all composition, before hashing the review and approving it."""
    from dwg_semantic.recognition.source_profiles import load_job_rule_context
    from dwg_semantic.geometry.initial_index import initial_seed
    context = initial_binding(document, decisions)
    rules, profile = load_job_rule_context(Path(job))
    context.update(rules_sha256=digest(rules), profile=profile)
    payload['decision_context'] = context
    payload['initial_component_index'] = initial_seed(document, payload)
    payload['initial_component_index']['decision_context_sha256'] = digest(context)


def _approved_inputs(job, approval):
    from dwg_semantic.recognition.job_context import approved_inputs
    return approved_inputs(job, approval)


def resolve_job_context(job, document, snapshot):
    from dwg_semantic.recognition.job_context import load_job_context
    job = Path(job).resolve()
    loaded = load_job_context(job, document)
    decisions, rules, profile = loaded['decisions'], loaded['rules'], loaded['profile']
    intent = {'schema': SCHEMA, 'source_sha256': document['intake']['source_sha256'],
              'decisions_sha256': digest(decisions) if decisions is not None else None,
              'rules_sha256': digest(rules), 'profile': profile, 'runtime_sha256': decision_binding.runtime_identity()}
    if _planar_contract(decisions):intent['planar_geometry_contract']=_planar_contract(decisions)
    applied = snapshot['root'].get('decision_context')
    conflicts = []
    approval, approved = loaded['approval'], loaded['approved']
    # Old models can recover the decision digest only from the exact payload
    # actually written to this root. Matching a path or a source hash is not enough.
    if applied is None and (job / 'model.plan.json').is_file():
        payload = _read(job / 'model.plan.json')
        if digest(payload) == snapshot['root'].get('payload_sha256'):
            applied = payload.get('decision_context') or {
                'schema': SCHEMA, 'source_sha256': document['intake']['source_sha256'],
                'decisions_sha256': payload.get('decisions_digest')}
    if decisions is not None and not approved:
        conflicts.append({'code': 'job_decisions_not_approved', 'requested_sha256': intent['decisions_sha256']})
    if applied:
        for field in ('source_sha256', 'decisions_sha256', 'rules_sha256', 'profile'):
            if field in applied and applied[field] != intent.get(field):
                conflicts.append({'code': 'applied_intent_differs', 'field': field,
                                  'applied': applied[field], 'requested': intent.get(field)})
        if applied.get('planar_geometry_contract')!=intent.get('planar_geometry_contract'):
            conflicts.append({'code':'planar_geometry_contract_mismatch',
                'applied':applied.get('planar_geometry_contract'),'requested':intent.get('planar_geometry_contract')})
    elif decisions is not None or profile is not None:
        conflicts.append({'code': 'missing_applied_decision_binding',
                          'detail': '舊案缺少實際套用的決策綁定，不能猜測核定狀態。'})
    return {'schema': 'dwg-skp-decision-resolution-v1', 'job': str(job),
            'status': 'review_required' if conflicts else 'aligned', 'intent': intent,
            'applied': deepcopy(applied), 'conflicts': conflicts, 'rules': rules,
            'approval_sha256': digest(approval) if approval else None,
            'decisions': decisions if approved and not conflicts else {},
            'legacy_provenance_only': applied is None and decisions is None and profile is None}


def public_resolution(context):
    return {k: deepcopy(v) for k, v in context.items() if k not in ('rules', 'decisions')}


def validate_plan_context(plan):
    expected = plan.get('decision_resolution')
    if not expected:
        return
    if expected.get('status') != 'aligned':
        raise WorkflowError('決策差異尚未核定；此計畫只供檢視，不能套用。')
    current = resolve_job_context(expected['job'], {'intake': plan['source']['manifest']},
                                 {'root': plan['model']['snapshot_context']['root']})
    if public_resolution(current) != expected:
        raise WorkflowError('工作決策、來源規則或 runtime 在規劃後已變更；請重新比對。')

"""Read-only job diagnostics."""
from __future__ import annotations

import time
from pathlib import Path

from dwg_semantic.core.issues import issue_records, issue_summary


def diagnose_job(job, *, workflow):
    from dwg_semantic.recognition.job_context import load_job_context
    from dwg_semantic.core.workflow_io import _read, _source_freshness
    from dwg_semantic.core.primitives import digest_file
    start = time.perf_counter(); job = Path(job).resolve()
    context = load_job_context(job, include_classification=True)
    from dwg_semantic.geometry.data_contract import check_context
    basic = check_context(context)
    issues = list(context['document']['intake'].get('blockers',[]))
    issues += basic['issues']
    issues += _source_freshness(context['document'])
    review = _read(job/'review.json') if (job/'review.json').is_file() else None
    if review:
        issues.extend(review.get('blockers',[]))
        changed = [name for name, value in review.get('input_hashes',{}).items()
                   if Path(name).name != name or not (job/name).is_file() or digest_file(job/name) != value]
        if changed:issues.append({'code':'review_inputs_changed','files':changed})
    if context['decisions'] is None:issues.append({'code':'missing_job_decisions'})
    result = {'schema':'dwg-job-diagnostics-v1','workflow':workflow,
        'preflight':basic,
        'status':'review_required' if issues else 'inputs_consistent',
        'context':context['view'],'issues':issues,'issue_records':issue_records(issues),'summary':issue_summary(issues),
        'geometry_recomputed':False,'applications_contacted':False,'model_modified':False,
        'approval_granted':False,'native_validation_performed':False,
        'seconds':time.perf_counter()-start}
    if workflow == 'sync':result['required_next_evidence']='fresh_CAD_and_native_model_observation'
    result['next_action'] = ('source-report <job> --output <new-directory>; edit-decisions or revise; review current inputs'
        if issues else 'select-base with explicit current/intent; review or fresh preflight before model work')
    return result

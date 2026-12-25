"""Read-only job view shared by initial modeling and live sync.

This adapts existing frozen files; it does not migrate, approve or apply them.
Actual applied intent must still come from a fresh native observation.
"""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as digest
from dwg_semantic.core.workflow_io import _read
from dwg_semantic.recognition.source_profiles import load_job_rule_context


JOB_INPUT_FILES = ('document.json','decisions.json','rules.json','rules.base.json','rules-binding.json',
                   'source-profile.json','job.json','approval.json','review.json','source-composites.json',
                   'decision-edit.json')
REPORT_INPUT_FILES = (*JOB_INPUT_FILES, 'classification.json', 'model.plan.json',
                      'prepared-building-base.plan.json')


def source_version(intake):
    """Source/reference policy and units, independent of job dates or intent."""
    dependencies = intake.get('dependencies', [])
    if not isinstance(dependencies, list) or any(not isinstance(r, dict) for r in dependencies):
        raise WorkflowError('來源參照必須是物件清單。')
    refs = [{k: r.get(k) for k in ('path', 'sha256', 'status')} for r in dependencies]
    return digest({
        **{k: intake.get(k) for k in ('source_path', 'source_sha256', 'units', 'input_units', 'scale_to_mm')},
        'dependencies': sorted(refs, key=digest),
    })


def approved_inputs(job, approval, *, reader=None, file_digest=None):
    job = Path(job)
    if not isinstance(approval,dict) or approval.get('schema') != 'dwg-skp-approval-v2' or not (job/'review.json').is_file():
        return False
    review = (reader or _read)(job/'review.json')
    if not isinstance(review,dict):return False
    hashes = approval.get('input_hashes', {})
    if (not str(approval.get('confirmation') or '').strip() or
        review.get('status') != 'ready_for_confirmation' or review.get('blockers') or
        approval.get('review_sha256') != review.get('review_sha256') or
        approval.get('runtime_sha256') != review.get('runtime_sha256') or
        hashes != review.get('input_hashes') or
        review.get('review_sha256') != digest({k:v for k,v in review.items() if k not in ('created_utc','review_sha256')})):
        return False
    if not all(name in hashes for name in ('document.json','decisions.json','rules.json')):
        return False
    return all(Path(name).name == name and (job/name).is_file() and (file_digest or digest_file)(job/name) == expected
               for name, expected in hashes.items())


def load_report_context(job, *, require_decisions=False, include_saved_review=False):
    """Bind both report producers and draft consumers to the same job files."""
    return load_job_context(job, require_decisions=require_decisions,
                            include_classification=True, include_model_plan=True,
                            include_saved_review=include_saved_review)


def verify_report_inputs(context):
    from dwg_semantic.recognition.job_snapshot import JobSnapshot
    snapshot = JobSnapshot(context['job'])
    snapshot.hashes.update(context['view']['file_hashes'])
    snapshot.present.update({name: name in snapshot.hashes for name in REPORT_INPUT_FILES})
    snapshot.verify()


def job_input_binding(context):
    """The shared source-report and decision-draft input fingerprint."""
    from dwg_semantic.core.runtime_hashes import _runtime_digest
    return {
        'source_version_sha256': context['view']['source_version_sha256'],
        'input_file_hashes': deepcopy(context['view']['file_hashes']),
        'runtime_sha256': _runtime_digest(),
    }


def load_job_context(job, document=None, *, require_decisions=False, include_classification=False,
                     include_model_plan=False, include_saved_review=False, _snapshot=None):
    job = Path(job).resolve()
    files = JOB_INPUT_FILES
    if include_classification:files += ('classification.json',)
    if include_model_plan:files += ('model.plan.json','prepared-building-base.plan.json')
    from dwg_semantic.recognition.job_snapshot import JobSnapshot
    snapshot = _snapshot if _snapshot is not None else JobSnapshot(job)
    for name in files:
        snapshot.present.setdefault(name, (job/name).is_file())
    read=snapshot.read
    # Capture the initial version before rule validation can invoke other code.
    # Large required inputs are parsed/hash-bound in one read, then reused.
    for name in files:
        if not snapshot.present[name]:continue
        if name in ('review.json','approval.json','model.plan.json','prepared-building-base.plan.json'):
            snapshot.track([name])
        else:
            read(job/name)
    use_saved_document = document is None
    document = read(job/'document.json') if use_saved_document else deepcopy(document)
    if not isinstance(document, dict) or not isinstance(document.get('intake'), dict):
        raise WorkflowError('工作資料缺少來源 intake。')
    rules,profile = load_job_rule_context(job,reader=read)
    if profile is not None and profile.get('effective_rules_sha256') != digest(rules):
        raise WorkflowError('來源規則在讀取期間已變更；請重新比對。')
    decisions = read(job/'decisions.json') if (job/'decisions.json').is_file() else None
    if decisions is not None and not isinstance(decisions, dict):
        raise WorkflowError('decisions.json 必須是本案決策物件。')
    if require_decisions and decisions is None:
        raise WorkflowError('工作資料夾缺少 decisions.json。')
    if decisions and decisions.get('source_sha256') not in (None, document['intake'].get('source_sha256')):
        raise WorkflowError('工作決策屬於不同 CAD 來源。')
    approval = read(job/'approval.json') if (job/'approval.json').is_file() else None
    def snapshot_digest(path):
        snapshot.track([Path(path).name])
        return snapshot.hashes[Path(path).name]
    approved = decisions is not None and approved_inputs(job, approval,reader=read,file_digest=snapshot_digest)
    classification = snapshot.take(job/'classification.json') if include_classification else None
    saved_review = read(job/'review.json') if include_saved_review and snapshot.present['review.json'] else {}
    snapshot.track(files)
    snapshot.verify()
    if use_saved_document:
        document = snapshot.take(job/'document.json')
    after = {name:snapshot.hashes[name]for name in files if name in snapshot.hashes}
    try:
        decisions_digest = digest(decisions) if decisions is not None else None
    except ValueError:
        # Invalid numbers remain inspectable; preflight reports their fields.
        decisions_digest = None
    view = {'schema':'dwg-job-context-view-v1', 'source':deepcopy(document['intake']),
            'source_version_sha256':source_version(document['intake']),
            'review_sha256':approval.get('review_sha256') if approved else None,
            'decision_state':'approved' if approved else 'draft' if decisions is not None else 'absent',
            'decisions_sha256':decisions_digest,
            'rules_sha256':digest(rules), 'profile':deepcopy(profile),
            'applied_state':'requires_fresh_native_observation',
            'file_hashes':after}
    result = {'job':str(job),'document':document,'decisions':decisions,'rules':rules,
              'profile':profile,'approval':approval,'approved':approved,'view':view}
    if include_classification:
        result['classification'] = classification
    if include_saved_review:
        result['saved_review'] = saved_review
    return result

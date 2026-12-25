"""Rebind trace or presentation after an authenticated physical review."""

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.workflow_io import _read, _source_freshness
from dwg_semantic.core.workflow_observation import measured, workflow_scope
from dwg_semantic.modeling.review_display import DISPLAY_FILE, read_display


def visual_files(job, previous):
    from dwg_semantic.geometry.intent_impact import PHYSICAL_FILES, VISUAL_SUFFIXES
    manifest = job / 'presentation-files.json'
    value = _read(manifest) if manifest.is_file() else {'files': []}
    extra = value.get('files') if isinstance(value, dict) else None
    if (not isinstance(extra, list) or any(not isinstance(name, str) for name in extra)
        or len(set(extra)) != len(extra)):
        raise WorkflowError('審閱檔案清單無效。')
    for name in extra:
        if Path(name).name != name or not (job / name).is_file() or (job / name).resolve().parent != job:
            raise WorkflowError('額外審閱檔案需為本次工作根目錄的直接檔案。')
        if name in PHYSICAL_FILES or name in previous['input_hashes'] or name in {
            'review.json', 'approval.json', DISPLAY_FILE, 'decision-edit.json', 'change-impact.json'}:
            raise WorkflowError('方案輸入不能偽裝成額外審閱檔案。')
        if Path(name).suffix.lower() not in VISUAL_SUFFIXES:
            if previous.get('presentation_hashes', {}).get(name) != digest_file(job / name):
                raise WorkflowError('新增或變更的結構化證據需完整 review：' + name)
    # Omitted structured evidence stays bound; visual edits cannot delete it.
    preserved = {name for name in previous.get('presentation_hashes', {})
                 if name in previous.get('review_files', []) or Path(name).suffix.lower() not in VISUAL_SUFFIXES}
    return sorted(preserved | set(extra))


def _rebind_payload(payload, decisions):
    """Refresh exact provenance locations, preserving geometry and physical evidence."""
    from dwg_semantic.core.primitives import json_sha256 as fingerprint
    payload = deepcopy(payload)
    payload['decisions_digest'] = fingerprint(decisions)
    if 'decision_context' in payload:
        payload['decision_context']['decisions_sha256'] = fingerprint(decisions)
        if 'initial_component_index' in payload:
            payload['initial_component_index']['decision_context_sha256'] = fingerprint(payload['decision_context'])
    # Calculation audit digests keep their authenticated historical inputs.
    # Rebinding an explanation must not relabel a calculation as newly run.
    bindings = decisions.get('slabs', {}).get('stair_opening_bindings', {})
    def refresh(value):
        if isinstance(value, dict):
            candidate = value.get('source_candidate_id')
            binding = bindings.get(candidate, {})
            reason = binding.get('reason') if isinstance(binding, dict) else None
            if (value.get('method') == 'fixed_standard_entire_source_bound_stair_enclosure'
                and isinstance(reason, str) and reason.strip()
                and isinstance(value.get('slab_owner_binding_reason'), str)):
                value['slab_owner_binding_reason'] = reason
            for child in value.values():
                refresh(child)
        elif isinstance(value, list):
            for child in value:
                refresh(child)
    refresh(payload)
    return payload


def rebind_review(job, previous, assessment, *, explanations=False, render=False, display=None, physical_update=None,
                  prepared_base=None, _verify_parent=None):
    """Complete review/revise or preview rebinding without any physical engine."""
    from dwg_semantic.modeling.review_proof import certify_review, record
    from dwg_semantic.core.runtime_hashes import _runtime_digest
    from dwg_semantic.core.primitives import json_sha256 as digest_data
    from dwg_semantic.modeling.review_rendering import render_review
    from dwg_semantic.geometry.intent_impact import refresh_explanations
    from dwg_semantic.modeling.reuse_binding import make_binding, native_identity
    from dwg_semantic.modeling.reuse_report import write_report
    from dwg_semantic.modeling.change_impact import _native_dependencies
    job = Path(job).resolve()
    from dwg_semantic.modeling.publication import Publication, rollback_writes
    from dwg_semantic.modeling.replay_base import REPLAY_BASE_FILE, resolve_building_replay_base
    from dwg_semantic.core.workflow_io import evidence_hashes
    from dwg_semantic.modeling.model_plan_io import publish_model_plan
    publication = Publication(job, assessment['observed_files'])
    runtime = previous['runtime_sha256']
    # Establish the trusted directory version before taking working copies.
    measured('publication_files_start', publication.verify)
    document = publication.read('document.json')
    decisions = publication.read('decisions.json')
    payload = publication.read('model.plan.json')
    def guard(boundary):
        from dwg_semantic.recognition.decision_binding import runtime_identity
        if boundary != 'start':
            measured('publication_files_' + boundary, publication.verify)
        if _verify_parent is not None:
            measured('publication_parent_' + boundary, _verify_parent)
        if (_runtime_digest() != runtime or native_identity() != previous['reuse_binding']['native_kernel'] or
            runtime_identity() != previous['reuse_binding']['sync_generator_sha256']):
            raise WorkflowError('審閱重綁期間產生器或 native kernel 已改變。')
        if _source_freshness(document):
            raise WorkflowError('審閱重綁期間原圖／參照已改變。')
        measured('native_dependency_freshness', _native_dependencies, job, payload)
    guard('start')
    files = visual_files(job, previous)
    if explanations:
        decisions = refresh_explanations(decisions)
        if 'building_replay_base_ref' in payload:
            payload['building_replay_base'] = resolve_building_replay_base(payload, job)
        payload = _rebind_payload(payload, decisions)
    if physical_update is not None:
        decisions, payload = physical_update
        from dwg_semantic.modeling.reference_validation import validate_references
        from dwg_semantic.modeling.slab_workflow import audit_penetrations
        audit_penetrations(payload, document, publication.read("classification.json"), decisions,
                           publication.read("rules.json"))
        for issue in validate_references(payload):
            if issue not in payload["blockers"]:
                payload["blockers"].append(issue)
        from dwg_semantic.sync.sync_decisions import bind_review_payload
        bind_review_payload(job, document, decisions, payload)
    independent_proof=None
    if prepared_base is not None:
        from dwg_semantic.modeling.base_assembly import assembly_proof
        # Capture the checked calculation identity before any own publication.
        # A later source writer cannot become part of an independent receipt.
        independent_proof=assembly_proof(prepared_base,document,
                                         publication.read('classification.json'),decisions)
    updated = deepcopy(previous)
    updated['created_utc'] = datetime.now(timezone.utc).isoformat()
    updated.update(geometry_recomputed=physical_update is not None, geometry_replayed=physical_update is not None,
                   recognition_performed=False, native_probe_performed=False)
    if physical_update is not None:
        from dwg_semantic.core.workflow_observation import stage_counts
        updated['native_probe_performed'] = bool(stage_counts().get('sdk_component_probe'))
        updated['recognition_performed'] = bool(stage_counts().get('recognition')or stage_counts().get('local_source_recognition'))
        updated.update(status='blocked' if payload['blockers'] else 'ready_for_confirmation',
            blockers=deepcopy(payload['blockers']), warnings=deepcopy(payload.get('warnings', [])),
            references=deepcopy(payload.get('references', [])), excluded=deepcopy(payload.get('excluded', [])),
            group_count=len(payload['groups']))
        updated['source_sha256']=payload.get('source_manifest',{}).get('source_sha256',updated.get('source_sha256'))
        if assessment.get('source_revision'):
            from dwg_semantic.recognition.source_profiles import job_profile_binding
            profile=job_profile_binding(job)
            if profile is not None:updated['source_profile']=profile
        from dwg_semantic.core.issues import issue_summary
        updated['diagnostics'] = issue_summary(updated['blockers'])
    if render:
        current_display = display if display is not None else (
            publication.read(DISPLAY_FILE) if DISPLAY_FILE in publication.hashes else {})
        measured('review_presentation', render_review, job, document, decisions, payload, updated,
                 display=current_display, _publication=publication)
    def bound_hash(name):
        return publication.hashes[name]
    if prepared_base is not None:
        from dwg_semantic.core.workflow_io import compact_json_bytes
        publication.json('prepared-building-base.plan.json', prepared_base, _content=compact_json_bytes(prepared_base))
    replaced_evidence = {}
    model_evidence = {}
    if explanations or physical_update is not None:
        replaced_evidence = evidence_hashes(job / 'model.plan.json')
        publication.json('decisions.json', decisions)
        model_evidence = publish_model_plan(payload, job, publication=publication)
    if display is not None:
        publication.json(DISPLAY_FILE, display)
    writes = []
    try:
        if publication.pending:
            guard('before_batch')
            publication.flush(rollback=writes)
        updated['input_hashes'] = {name: bound_hash(name) for name in previous['input_hashes']
                                   if name not in replaced_evidence
                                   and (name != 'presentation-files.json' or (job / name).is_file())}
        updated['input_hashes'].update(model_evidence)
        for name in ('base-model.plan.json', 'opening-base-model.plan.json'):
            if name in publication.hashes:
                for sidecar in evidence_hashes(job / name):
                    updated['input_hashes'][sidecar] = bound_hash(sidecar)
        for name in ('job.json', 'decision-edit.json', 'presentation-files.json','source-revision.json'):
            if name in publication.hashes:
                updated['input_hashes'][name] = bound_hash(name)
        if 'building_replay_base_ref' in payload:
            ref_digest = payload['building_replay_base_ref']['sha256']
            if bound_hash(REPLAY_BASE_FILE) != ref_digest:
                raise WorkflowError('發布樓板重算基底參照已改變。')
            updated['input_hashes'][REPLAY_BASE_FILE] = ref_digest
        if DISPLAY_FILE in publication.hashes:
            read_display(job / DISPLAY_FILE)
            files = sorted(set(files) | {DISPLAY_FILE})
        updated['presentation_hashes'] = {name: bound_hash(name) for name in files}
        updated['reuse_binding'] = make_binding(job, decisions, native_kernel=previous['reuse_binding']['native_kernel'],
            sync_generator=previous['reuse_binding']['sync_generator_sha256'], file_hashes=publication.hashes)
        write_report(job, updated, assessment, reused=True, _publication=publication)
        updated['review_sha256'] = digest_data({k: v for k, v in updated.items() if k not in ('created_utc', 'review_sha256')})
        publication.json('review.json', updated)
        guard('before_review')
        publication.flush(rollback=writes)
        guard('before_certification')
        if not updated['blockers']:
            receipts = []
            if prepared_base is not None:
                status = record(job,'independent-base',independent_proof,_rollback=writes)
                if not status['valid']:
                    raise WorkflowError(status['code'] + '。' + status['next_action'])
            certify_review(job, updated, _expected_file_sha256=publication.hashes['review.json'], _rollback=writes)
            for path, _, intended in writes:
                if path.parent.name == '.validation-receipts' and (not path.is_file() or path.read_bytes() != intended):
                    raise WorkflowError('發布驗證收據已改變：' + path.name)
            guard('after_certification')
    except BaseException:
        rollback_writes(writes)
        raise
    return updated


@workflow_scope('initial', 'review_presentation')
def review_presentation(job, *, render=False, display_json=None):
    from dwg_semantic.modeling.change_impact import assess_reuse
    from dwg_semantic.modeling.reuse_report import write_report
    job = Path(job).resolve()
    if (job / 'approval.json').exists():
        raise WorkflowError('已核定版本請使用 revise。')
    display = read_display(display_json) if display_json is not None else None
    assessment, previous = measured('change_assessment', assess_reuse, job, allow_preview=True)
    if not assessment['eligible']:
        summary = write_report(job, {}, assessment, rejected=True)
        raise WorkflowError('沒有目前版本可驗證的完整審查；請先執行完整 review：' + '; '.join(assessment['reasons'])
            + '。' + summary['next_action'],
            issues=[{'code':'physical_reuse_rejected','field':'review','change_impact':summary}])
    updated = rebind_review(job, previous, assessment, render=render or display is not None, display=display)
    return {**updated, 'review_file': str(job / 'review.json'),
        'recognition_performed': False, 'geometry_replayed': False, 'native_probe_performed': False,
        'approval_granted': False, 'previous_approval_transferred': False}

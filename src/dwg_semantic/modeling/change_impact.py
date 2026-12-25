"""Authenticated work impact, separate from disposable calculation cache hits.

Only two decision explanations have a code-proved nonphysical projection.
Everything else, including arbitrary reason/evidence/unknown fields, is bound.
This contract concerns reviewed recipes, never the current CAD or SKP state.
"""


from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as fingerprint
from dwg_semantic.core.review_cache import runtime_fingerprint
from dwg_semantic.core.workflow_io import _read, _source_freshness
from dwg_semantic.core.workflow_observation import measured
from dwg_semantic.geometry.intent_impact import (
    IMPACT_MATRIX,
    PHYSICAL_FILES,
    SCHEMA,
    VISUAL_SUFFIXES,
    _classify_path,
    decision_projection,
    patch_impact,
)


# New/deleted optional physical inputs must invalidate even when an old review
# did not list them. Visual suffixes never exempt files in this set.


def preview_patch(job, patch_file):
    from dwg_semantic.recognition.job_context import job_input_binding, load_report_context
    from dwg_semantic.core.decision_edit import prepare_patch
    from dwg_semantic.geometry.data_contract import check_context
    context=load_report_context(job,require_decisions=True)
    patch=_read(Path(patch_file))
    if patch.get('schema') == 'dwg-underside-decision-draft-v1':
        from dwg_semantic.geometry.underside_preflight import draft_patch
        patch=draft_patch(context,patch)
    elif patch.get('schema') == 'dwg-source-decision-draft-v1':
        from dwg_semantic.recognition.candidate_review import draft_patch
        patch=draft_patch(context,patch)
    edited,changes=prepare_patch(context['decisions'],patch,
        source_sha256=context['document']['intake']['source_sha256'],
        decisions_file_sha256=context['view']['file_hashes']['decisions.json'],
        job_input_binding=job_input_binding(context) if 'job_input_binding' in patch else None)
    if _source_freshness(context['document']):raise WorkflowError('補丁預檢來源已變更。')
    result=patch_impact(job,context['decisions'],edited,changes)
    result.update(status='patch_preview_only',preflight=check_context({**context,'decisions':edited}),
                  job_inputs_modified=False)
    for name,expected in context['view']['file_hashes'].items():
        if digest_file(Path(job)/name)!=expected:raise WorkflowError('補丁預檢期間工作輸入已變更。')
    return result


def _native_dependencies(job, payload):
    base = payload.get('native_base')
    if base and (not Path(base['path']).is_file() or digest_file(base['path']) != base.get('sha256')):
        raise WorkflowError('原生基底已變更或刪除，必須重新觀測。')
    if (job / 'base-model.plan.json').is_file():
        from dwg_semantic.modeling.review_binding import verify_base_snapshot
        verify_base_snapshot(job)
    if (job / 'opening-base-model.plan.json').is_file():
        from dwg_semantic.modeling.review_binding import verify_opening_base_snapshot
        verify_opening_base_snapshot(job)


def assess_reuse(job, *, parent=None, decisions=None, allow_explanations=False, allow_preview=False, changes=None,
                 native_state_changed=False, allow_opening_height=False, _historical_source=False,allow_slab_changes=False):
    """Authenticate the old review, compare actual inputs/artifacts, then qualify.

    A negative assessment is a full-review fallback, not permission to skip a
    source/native guard. Explicit presentation commands reject it instead.
    """
    from dwg_semantic.modeling.review_proof import _proof
    from dwg_semantic.core.validation_receipts import validation_status
    job = Path(job).resolve()
    parent = Path(parent).resolve() if parent else job
    report = {'schema': SCHEMA, 'eligible': False, 'changes': [], 'checks': [], 'reasons': [],
              'native_state': 'not_observed_requires_fresh_CAD_and_SKP_for_live_operations',
              'previous_approval_transferred': False}
    def check(name, passed, reason, **detail):
        report['checks'].append({'identity': name, 'matched': bool(passed), 'reason': 'matched' if passed else reason, **detail})
        if not passed:
            report['reasons'].append(reason)
    if native_state_changed:
        check('actual_native_state', False, 'fresh_CAD_and_SKP_observation_required_including_deletions')
        report['changes'].append({'kind': 'native_state'})
        report['matrix'] = {'native_state': deepcopy(IMPACT_MATRIX['native_state'])}
        return report, None
    if not (parent / 'review.json').is_file():
        check('authenticated_review', False, 'no_certified_review_full_calculation_required')
        return report, None
    try:
        observed = {p.name: digest_file(p) for p in job.iterdir() if p.is_file()}
        previous = _read(parent / 'review.json')
        report['previous_review_sha256'] = previous.get('review_sha256')
        authentication = validation_status(parent, 'full-review', _proof(parent, previous))
        report['authentication'] = authentication
        check('review_receipt', authentication['valid'], authentication['code'])
        check('authenticated_review', authentication['valid'] and
              previous.get('review_sha256') == fingerprint({k: v for k, v in previous.items()
                if k not in ('created_utc', 'review_sha256')}) and
              previous.get('status') == 'ready_for_confirmation' and not previous.get('blockers'),
              'authenticated_complete_review_required')
        if report['reasons']:
            return report, previous
        check('generator_dependencies', previous.get('runtime_sha256') == runtime_fingerprint(),
              'generator_or_dependency_changed')
        binding = previous.get('reuse_binding')
        check('change_contract', isinstance(binding, dict) and binding.get('schema') == SCHEMA,
              'certified_change_binding_required')
        if report['reasons']:
            return report, previous
        from dwg_semantic.modeling.reuse_binding import native_identity
        check('native_kernel', binding['native_kernel'] == measured('native_identity_read', native_identity),
              'native_kernel_identity_changed')
        from dwg_semantic.recognition.decision_binding import runtime_identity
        check('sync_generator', binding['sync_generator_sha256'] == runtime_identity(), 'sync_generator_changed')
        candidate = decisions if decisions is not None else _read(job / 'decisions.json')
        # G4 preservation review is intentionally not a presentation shortcut.
        # This independent entry must retain the same restriction as review_job.
        if candidate.get('additive_revision') is not None:
            check('additive_preservation', False, 'explicit_additive_revision_requires_preservation_review')
            return report, previous
        physical, trace = decision_projection(candidate)
        physical_same = fingerprint(physical) == binding['physical_decisions_sha256']
        local = None
        if not physical_same and allow_opening_height:
            from dwg_semantic.modeling.opening_height import qualifies
            prepared=_read(job/'prepared-building-base.plan.json')if(job/'prepared-building-base.plan.json').is_file()else None
            local = qualifies(binding, candidate, _read(job / 'model.plan.json'), binding['physical_files'],prepared_base=prepared)
            report['opening_height'] = local
            if local['eligible']:
                report['reuse_scope'] = 'opening_height'
                report['changes'].append({'kind':'opening_height','paths':local['changed_paths']})
        if not physical_same and not(local and local['eligible'])and allow_slab_changes:
            from dwg_semantic.modeling.slab_local import qualifies as qualifies_slabs
            prepared=_read(job/'prepared-building-base.plan.json')if(job/'prepared-building-base.plan.json').is_file()else None
            slab=qualifies_slabs(binding,candidate,_read(job/'model.plan.json'),binding['physical_files'],
                                 prepared_base=prepared,job_dir=job)
            report['slab_change']=slab
            if slab['eligible']:
                local=slab;report['reuse_scope']='slab_change'
                report['changes'].append({'kind':'slab_physical','paths':slab['changed_paths']})
        if local and not local['eligible']:report['reasons'].append(local['reason'])
        check('physical_decisions_precision', physical_same or bool(local and local['eligible']),
              'physical_decision_or_precision_changed')
        prior_trace = binding['trace']
        trace_changed = trace != prior_trace
        check('trace_allowlist', not trace_changed or allow_explanations, 'explanation_requires_review_or_revise')
        old_trace = {tuple(row['path']): row['value'] for row in prior_trace}
        bindings = candidate.get('slabs', {}).get('stair_opening_bindings', {})
        for row in trace:
            if row['path'][-1] == 'slab_owner_binding_reason' and row['value'] != old_trace.get(tuple(row['path'])):
                node = candidate
                for part in row['path'][:-1]:
                    node = node[part]
                expected = bindings.get(node.get('source_candidate_id'), {}).get('reason')
                check('derived_stair_trace', row['value'] == expected,
                      'derived_stair_explanation_requires_binding_reason_edit')
        if physical_same and trace_changed:
            report['changes'].append({'kind': 'explanation', 'paths': [row['path'] for row in trace
                                      if row not in prior_trace]})
        if not physical_same and not (local and local['eligible']):
            paths = [row['path'] for row in (changes or []) if row.get('changed')]
            if not paths:
                paths = [[key] for key in set(binding['decision_sections']) | set(physical)
                         if binding['decision_sections'].get(key) != fingerprint(physical.get(key))]
            report['changes'].extend({'kind': _classify_path(path, candidate), 'path': path} for path in paths)
        present = {name for name in PHYSICAL_FILES if (job / name).is_file()}
        check('physical_input_inventory', present == set(binding['physical_files']), 'physical_input_added_or_deleted',
              added=sorted(present - set(binding['physical_files'])),
              deleted=sorted(set(binding['physical_files']) - present))
        # Changes in decision-edit.json are audit metadata for the same typed
        # patch. Its bytes are rebound, never interpreted as physical evidence.
        allowed = {'decisions.json', 'decision-edit.json'} if allow_explanations else set()
        if allow_preview:
            allowed.add('presentation-files.json')
        if parent != job:
            allowed.add('job.json')
            check('job_physical_identity', fingerprint({k: v for k, v in _read(job / 'job.json').items()
                  if k not in ('created_utc', 'parent_job')}) == binding['job_physical_sha256'],
                  'job_physical_settings_changed')
        for name, expected in {**binding['physical_files'], **previous['input_hashes']}.items():
            if (Path(name).name != name or (job / name).resolve().parent != job):
                check('input_path:' + name, False, 'input_must_be_direct_job_file:' + name)
                continue
            if name in allowed:
                continue
            matched = (Path(name).name == name and (job / name).is_file() and
                       (job / name).resolve().parent == job and digest_file(job / name) == expected)
            check('input:' + name, matched, 'physical_input_changed_or_deleted:' + name)
            if not matched:
                kind = 'source_units' if name == 'document.json' else (
                    'rules_precision_generator' if 'rules' in name or 'profile' in name else 'unclassified_physical')
                report['changes'].append({'kind': kind, 'file': name})
        for name, expected in previous.get('presentation_hashes', {}).items():
            # Extra visual attachments may change; official outputs and all
            # structured evidence must match before any optional re-render.
            if allow_preview and name not in previous.get('review_files', []) and Path(name).suffix.lower() in VISUAL_SUFFIXES:
                continue
            check('artifact:' + name, Path(name).name == name and (job / name).is_file() and
                  (job / name).resolve().parent == job and digest_file(job / name) == expected,
                  'certified_artifact_changed_or_deleted:' + name)
        if _historical_source:
            report['historical_source_only']=True
        else:
            check('source_freshness', not measured('source_freshness', _source_freshness, _read(job / 'document.json')),
                  'source_or_reference_drift_requires_reextraction')
        try:
            measured('native_dependency_freshness', _native_dependencies, job, _read(job / 'model.plan.json'))
        except WorkflowError as error:
            check('native_dependencies', False, 'native_dependency_drift_requires_fresh_base', detail=str(error))
        check('assessment_input_drift', observed == {p.name: digest_file(p) for p in job.iterdir() if p.is_file()},
              'inputs_changed_during_impact_assessment')
        report['observed_files'] = observed
        report['eligible'] = not report['reasons']
        if allow_preview:
            report['changes'].append({'kind': 'preview'})
        report['matrix'] = {row['kind']: deepcopy(IMPACT_MATRIX[row['kind']]) for row in report['changes']}
        return report, previous
    except (OSError, KeyError, TypeError, ValueError) as error:
        check('complete_artifact_binding', False, 'incomplete_or_changed_certified_artifact:' + str(error))
        report['eligible'] = False
        return report, None

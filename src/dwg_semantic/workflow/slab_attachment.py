"""Coordinate a slab revision and review."""
from __future__ import annotations

import copy
import shutil
from pathlib import Path


def attach_slab_job(parent_job, destination, slab_decisions_path, *, document_path=None, review_job):
    from dwg_semantic.core.issues import WorkflowError
    from dwg_semantic.core.workflow_io import _read, _write, _write_compact, _source_freshness
    from dwg_semantic.core.primitives import digest_file
    from dwg_semantic.modeling.review_binding import _now
    from dwg_semantic.modeling.review_binding import verified_approved_parent
    parent,destination=Path(parent_job).resolve(),Path(destination).resolve()
    if destination==parent or destination in parent.parents or parent in destination.parents:
        raise WorkflowError('Create the RC revision in a separate sibling job directory')
    if destination.exists():
        raise WorkflowError('Revision already exists; choose a new job directory')
    prior_review,approval,base=verified_approved_parent(parent)
    if base.get('schema')!='dwg-skp-model-v2' or base.get('blockers') or not base.get('groups'):
        raise WorkflowError('RC slabs require a valid building base plan')
    hashes=prior_review.get('input_hashes',{})
    if not hashes or hashes.get('model.plan.json')!=digest_file(parent/'model.plan.json'):
        raise WorkflowError('Base model plan is not bound to its reviewed version')
    if approval.get('review_sha256')!=prior_review.get('review_sha256') or approval.get('input_hashes')!=hashes or not approval.get('confirmation'):
        raise WorkflowError('Base model has no matching original approval')
    for name,digest in {**hashes,**prior_review.get('presentation_hashes',{})}.items():
        path=(parent/name).resolve()
        if path.parent!=parent or not path.is_file() or digest_file(path)!=digest:
            raise WorkflowError(f'Base reviewed input changed: {name}')
    document=_read(document_path or parent/'document.json')
    if document.get('intake',{}).get('source_sha256')!=base.get('source_manifest',{}).get('source_sha256'):
        raise WorkflowError('New annotations and approved base are from different DWG versions')
    issues=_source_freshness(document)
    if issues or document.get('intake',{}).get('blockers') or document.get('intake',{}).get('units')!='mm':
        raise WorkflowError('RC slab source must be current, complete and normalized to mm: '+'; '.join(map(str,issues)))
    config=_read(slab_decisions_path)
    config=config.get('slabs',config)
    if not isinstance(config,dict) or 'systems' not in config:
        raise WorkflowError('Provide a slabs object containing systems and source-bound extents')
    decisions=_read(parent/'decisions.json')
    prior_policy=decisions.get('slabs',{})
    source_sha=document.get('intake',{}).get('source_sha256')
    for policy in (prior_policy,config):
        if policy.get('source_sha256') not in (None,source_sha):
            raise WorkflowError('Slab review exceptions belong to a different DWG version')
    # Carry only source-bound interpretation policy, never old slab geometry,
    # dimensions, confirmed_scope or approval. New per-entity decisions win.
    config=copy.deepcopy(config)
    for key in ('source_sha256','symbol_endpoint_tolerance_mm'):
        if key not in config and key in prior_policy:
            config[key]=copy.deepcopy(prior_policy[key])
    prior_overrides=prior_policy.get('region_overrides',{})
    incoming_overrides=config.get('region_overrides',{})
    if isinstance(prior_overrides,dict) and isinstance(incoming_overrides,dict) and (prior_overrides or incoming_overrides):
        config['region_overrides']={**copy.deepcopy(prior_overrides),**incoming_overrides}
    delivery=_read(parent/'delivery_qa.json') if (parent/'delivery_qa.json').is_file() else {}
    saved=Path(delivery['output']) if delivery.get('output') else None
    if saved and (not saved.is_file() or digest_file(saved)!=delivery.get('output_sha256')):
        raise WorkflowError('Existing saved SKP no longer matches its delivery record')
    destination.mkdir(parents=True)
    for name in ('classification.json','rules.json','layers.json','job.json'):
        shutil.copy2(parent/name,destination/name)
    from dwg_semantic.recognition.source_profiles import copy_job_rule_snapshots
    copy_job_rule_snapshots(parent,destination)
    _write_compact(destination/'document.json',document)
    decisions['slabs']=config
    from dwg_semantic.geometry.modeling_standard import seed_standard
    seed_standard(decisions)
    if any(system.get('role')=='overhead'for system in config.get('systems',[])):
        decisions.setdefault('presentation',{}).setdefault('overhead_visible',True)
    decisions['slab_revision_status']='awaiting_current_user_confirmation'
    # Original decisions are provenance, never approval for this RC revision.
    decisions.pop('confirmation',None)
    _write(destination/'decisions.json',decisions)
    shutil.copy2(parent/'model.plan.json',destination/'base-model.plan.json')
    from dwg_semantic.core.workflow_io import copy_model_evidence
    copy_model_evidence(parent/'model.plan.json',destination)
    _write(destination/'base-origin.json',{'schema':'dwg-slab-base-snapshot-v1','parent_job':str(parent),'parent_review_sha256':prior_review['review_sha256'],'parent_approval_sha256':digest_file(parent/'approval.json'),'parent_input_hashes':{**hashes,**prior_review.get('presentation_hashes',{})},'base_plan_file_sha256':digest_file(parent/'model.plan.json'),'saved_model':str(saved) if saved else None,'saved_model_sha256':digest_file(saved) if saved else None,'note':'Original approval covers the preserved building base only; RC additions require current review confirmation.'})
    info=_read(destination/'job.json')
    info.update(parent_job=str(parent),created_utc=_now(),revision_kind='rc_slab_addition',modeling_standard=decisions['modeling_standard'])
    _write(destination/'job.json',info)
    return review_job(destination)

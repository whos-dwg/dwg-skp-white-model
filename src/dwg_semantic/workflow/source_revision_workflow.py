"""Coordinate source revision and review."""
from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as fingerprint
from dwg_semantic.core.workflow_io import _source_freshness
from dwg_semantic.core.workflow_observation import (
    measured,
    stage_counts,
    work_items,
    workflow_scope,
)
from dwg_semantic.geometry.slabs.slab_replay import rebind_unchanged_slab_metadata
from dwg_semantic.geometry.source_delta import LocalUnavailable
from dwg_semantic.geometry.source_identity import delta_and_scope, identity_map, replace_ids
from dwg_semantic.modeling import source_revision


@workflow_scope('initial','revise_source')
def revise_source_job(job,destination,source,*,backend='auto',unit=None,force_full=False, review_job):
    from dwg_semantic.modeling.change_impact import assess_reuse
    from dwg_semantic.intake.intake import extract_document
    from dwg_semantic.core.review_cache import ReviewCache
    from dwg_semantic.modeling.base_assembly import prepare_base_job
    from dwg_semantic.modeling.source_inventory import inventory_layers
    from dwg_semantic.modeling.presentation_review import rebind_review
    from dwg_semantic.modeling.publication import Publication
    import shutil
    job,destination,source=Path(job).resolve(),Path(destination).resolve(),Path(source).resolve()
    if destination.exists()or destination in job.parents or job in destination.parents:raise WorkflowError('來源修訂須使用不存在且獨立的新版目錄。')
    assessment,review=measured('historical_source_authentication',assess_reuse,job,_historical_source=True)
    if not assessment['eligible']:raise WorkflowError('來源修訂缺目前產生器可認證的歷史完整審閱：'+'; '.join(assessment['reasons']))
    parent=Publication(job,assessment['observed_files'])
    parent.verify()
    original=parent.hashes
    old=parent.read('document.json');old_class=parent.read('classification.json');old_decisions=parent.read('decisions.json')
    rules=parent.read('rules.json')
    destination.mkdir(parents=True)
    document=measured('source_extraction',extract_document,source,output_dir=destination/'extract',backend=backend,unit=unit)
    if document.get('intake',{}).get('blockers')or _source_freshness(document):raise WorkflowError('新來源抽取不完整或實檔／參照已漂移。')
    if Path(document['intake']['source_path']).resolve()!=source:raise WorkflowError('新觀測沒有綁目前要求的來源路徑。')
    if old.get('source_profile_binding')and not document.get('source_profile_binding'):
        document['source_profile_binding']=deepcopy(old['source_profile_binding'])
    expected={}
    for name,sha in original.items():
        if name in ('approval.json','review.json','change-impact.json','review-performance.json'):continue
        if (job/name).suffix.lower()not in ('.json','.svg','.md','.html','.png','.jpg','.jpeg','.webp'):continue
        if (destination/name).exists():raise WorkflowError('來源修訂複製前目標已改變：'+name)
        expected[name]=sha
        shutil.copy2(job/name,destination/name)
        if digest_file(destination/name)!=sha:raise WorkflowError('來源修訂複製期間歷史產物已改變。')
    output=Publication(destination,expected)
    expected=output.hashes
    def parent_boundary(*, dependencies=True):
        from dwg_semantic.core.review_cache import runtime_fingerprint
        from dwg_semantic.modeling.reuse_binding import native_identity
        from dwg_semantic.recognition.decision_binding import runtime_identity
        if runtime_fingerprint()!=review['runtime_sha256']:raise WorkflowError('來源修訂期間產生器已改變。')
        if dependencies and (native_identity()!=review['reuse_binding']['native_kernel']or
            runtime_identity()!=review['reuse_binding']['sync_generator_sha256']):
            raise WorkflowError('來源修訂期間產生器或 native kernel 已改變。')
        parent.verify()
        if _source_freshness(document):raise WorkflowError('來源修訂期間目前來源／參照已改變。')
    def guard(boundary, *, dependencies=False):
        measured('source_publication_'+boundary,output.verify)
        parent_boundary(dependencies=dependencies)
    def flush(boundary, *, before_checked=False):
        if not before_checked:guard('before_'+boundary)
        output.flush()
        guard('after_'+boundary)
    def publish(name,value):
        output.json(name,value)
    guard('after_extract')
    local_scope=None;slab_revision=False;reason='explicit_force_full_source_revision'if force_full else None
    source_change = old['intake']['source_sha256'], document['intake']['source_sha256']
    decisions=source_revision.rebind_source_hashes(old_decisions,old['intake']['source_sha256'],document['intake']['source_sha256'])
    try:
        mapping=identity_map(old,document,old_class)
        from dwg_semantic.modeling.replay_base import resolve_building_replay_base
        previous=parent.read('model.plan.json')
        replay_base=resolve_building_replay_base(previous, job)
        if replay_base is not None:
            previous['building_replay_base']=replay_base
            previous.pop('building_replay_base_ref',None)
        previous=replace_ids(previous,mapping,source_change=source_change)
        prior_class=replace_ids(old_class,mapping,source_change=source_change)
        from dwg_semantic.recognition.classifier import attach_automatic_plan, classify_source_entities
        current_class = measured('global_source_classification', classify_source_entities, document, rules,
                                 prior_class.get('source_name', 'input.json'))
        if 'generated_utc' in prior_class:
            current_class['generated_utc'] = prior_class['generated_utc']
        current_class['automatic_plan'] = prior_class.get('automatic_plan', {})
        previous_document=replace_ids(old,mapping)
        decisions=replace_ids(old_decisions,mapping)
        decisions=source_revision.rebind_source_hashes(decisions,old['intake']['source_sha256'],document['intake']['source_sha256'])
        rebind_unchanged_slab_metadata(previous,old_decisions,decisions)
        from dwg_semantic.modeling.source_revision import revise_contours
        from dwg_semantic.geometry.intent_impact import decision_projection
        old_physical,old_trace=decision_projection(decisions)
        contours=revise_contours(previous_document,document,previous,decisions,prior_class)
        if contours is None:
            local_scope=delta_and_scope(previous_document,document,previous,decisions,prior_class,
                current_classification=current_class)
        else:
            decisions,local_scope=contours;slab_revision=True
            from dwg_semantic.modeling.slab_local import qualifies
            qualified=qualifies({'decision_snapshot':old_physical,'trace':old_trace},decisions,previous,original,
                prepared_base=replace_ids(parent.read('prepared-building-base.plan.json'),mapping)if'prepared-building-base.plan.json'in original else None)
            if not qualified['eligible']:raise LocalUnavailable(qualified['reason'])
            local_scope.update(qualified)
        local_scope['source_identity_map']=[{'old':k,'new':v}for k,v in mapping.items()if k!=v]
        inverse={v:k for k,v in mapping.items()}
        for row in local_scope['source_influence']:row['old_source_id']=inverse.get(row['old_source_id'],row['old_source_id'])
        local_scope['historical_invalidated_component_ids']=[replace_ids(k,inverse)for k in local_scope['invalidated_component_ids']]
        local_scope['historical_candidate_ids']=[replace_ids(k,inverse)for k in local_scope['old_candidate_ids']]
        if any((job/name).is_file()for name in ('prepared-plan.json','base-model.plan.json','opening-base-model.plan.json','source-composites.json')):
            raise LocalUnavailable('historical_snapshot_or_explicit_composite_source_revision_requires_full_review')
        if 'prepared-building-base.plan.json'in original and parent.read('prepared-building-base.plan.json').get('assembly_recipe',{}).get('schema')!='dwg-building-assembly-recipe-v1':
            raise LocalUnavailable('generated_assembly_recipe_required_for_source_revision')
        if not force_full or local_scope.get('rc_cut_replay'):
            classification = source_revision.recognize_scope(document, current_class, rules, decisions, local_scope)
        else:
            measured('recognition', attach_automatic_plan, current_class, document, rules, decisions.get('recognition'))
            classification = current_class
    except LocalUnavailable as error:
        reason=str(error)
        from dwg_semantic.recognition.classifier import classify_document
        classification=measured('recognition',classify_document,document,rules,recognition_decisions=decisions.get('recognition'))
    info=parent.read('job.json');info.update(parent_job=str(job),source=str(source))
    if (job/'rules-binding.json').is_file():
        binding=parent.read('rules-binding.json');binding['source_sha256']=document['intake']['source_sha256']
        info['rules_binding']={**info['rules_binding'],'sha256':fingerprint(binding)}
        if document.get('source_profile_binding'):document['source_profile_binding']['binding_sha256']=fingerprint(binding)
        publish('rules-binding.json',binding)
    for name,value in [('document.json',document),('classification.json',classification),('decisions.json',decisions),
                       ('layers.json',inventory_layers(document,classification)),('job.json',info)]:publish(name,value)
    publication={'schema':'dwg-source-revision-v1','historical_review_sha256':review['review_sha256'],
        'historical_source_sha256':old['intake']['source_sha256'],'current_source_sha256':document['intake']['source_sha256'],
        'observation':'fresh_complete_extraction_not_a_live_CAD_or_SKP_observation','scope':local_scope,'fallback':reason}
    publish('source-revision.json',publication)
    flush('inputs')
    def full_review(fallback):
        if local_scope and local_scope.get('rc_cut_replay'):
            from dwg_semantic.geometry.building_geometry import assemble_building_base
            from dwg_semantic.geometry.rc_target_binding import rebind_targets
            slabs=[g for g in previous['groups']if g['category']=='slab']
            candidate,_=measured('full_source_rc_target_binding',assemble_building_base,document,classification,
                decisions,_scope=local_scope,_slab_groups=slabs)
            rebind_targets(decisions,previous,candidate,local_scope)
            publish('decisions.json',decisions)
            publication['scope']=local_scope;publish('source-revision.json',publication)
            flush('full_targets')
        if (job/'prepared-building-base.plan.json').is_file():
            guard('before_full_prepare')
            (destination/'prepared-building-base.plan.json').unlink()
            expected.pop('prepared-building-base.plan.json')
            prepare_base_job(destination,destination/'prepared-building-base.plan.json')
        parent_boundary()
        return review_job(destination,force_full=True,_prior_stage_counts=stage_counts(),_prior_work_items=work_items(),
            _parent_assessment={'reasons':[fallback],'changes':[{'kind':'slab_physical'if slab_revision else'wall_junction','source_delta':(local_scope or{}).get('source_delta')} ]},
            _publication_guard=parent_boundary)
    if reason is not None:return full_review(reason)
    from dwg_semantic.recognition.recognition_review import write_recognition_review
    from dwg_semantic.core.decision_audit import encoded
    import os
    recognition_sha=hashlib.sha256(encoded(classification['automatic_plan']).replace(b'\n',os.linesep.encode())).hexdigest()
    rendered=measured('recognition_presentation',write_recognition_review,classification['automatic_plan'],destination)
    # The structured recognition output has known bytes. Other outputs are
    # presentation renders; later publication guards bind their actual versions.
    expected.update({name:digest_file(destination/name)for name in rendered if name!='recognition.json'})
    expected['recognition.json']=recognition_sha
    guard('after_recognition_presentation', dependencies=True)
    parent_base=replace_ids(parent.read('prepared-building-base.plan.json'),mapping,
        source_change=source_change)if'prepared-building-base.plan.json'in original else deepcopy(previous)
    if slab_revision and not parent_base.get('assembly_recipe'):
        parent_base=deepcopy(resolve_building_replay_base(previous))
    elif not parent_base.get('assembly_recipe'):
        parent_base['groups']=deepcopy(previous['opening_height_recipe']['materials'])
        for key in ('wall_under_roof_audit','slab_audit','base_component_cut_audit','native_base'):parent_base.pop(key,None)
    cache=ReviewCache(destination/'.review-cache')
    try:
        if slab_revision:
            from dwg_semantic.modeling.slab_local import recalculate
            payload,base,fallback=measured('local_slab_source_revision',recalculate,destination,document,classification,
                decisions,previous,local_scope,cache,parent_base=parent_base)
            if payload is None:raise LocalUnavailable(fallback)
        else:
            payload,base=source_revision.calculate(document,classification,decisions,previous,parent_base,local_scope,cache)
    except LocalUnavailable as error:
        publication['fallback']=str(error);publish('source-revision.json',publication);flush('fallback')
        return full_review(str(error))
    guard('after_calculation')
    local_scope['historical_invalidated_component_ids']=[replace_ids(k,inverse)for k in local_scope['invalidated_component_ids']]
    publication['scope']=local_scope;publish('source-revision.json',publication)
    # Only in-memory scope fields changed since after_calculation: that strong
    # check is also the precondition for this immediately following batch.
    flush('scope', before_checked=True)
    assessment.update(eligible=True,reuse_scope='slab_change'if slab_revision else'source_junction',
        source_revision=local_scope,observed_files=expected,
        changes=[{'kind':'slab_physical'if slab_revision else'wall_junction','source_delta':local_scope['source_delta']}],prior_stage_counts={})
    if slab_revision:assessment['slab_change']=local_scope
    result=rebind_review(destination,review,assessment,render=True,physical_update=(decisions,payload),
        prepared_base=base if parent_base.get('assembly_recipe')else None,_verify_parent=parent.verify)
    parent_boundary()
    return result

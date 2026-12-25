"""Formal source-bound pre-RC assembly, using the existing modeling engines.

Composites supply explicit candidate contours, never classifications, physical
defaults or approval. The independent recipe replay remains part of review.
"""

from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError, issue_summary
from dwg_semantic.core.operation_guard import blocked_diagnostic_guard
from dwg_semantic.core.primitives import digest_file, json_sha256 as digest
from dwg_semantic.core.review_cache import ReviewCache
from dwg_semantic.core.workflow_io import _read, _source_freshness, _write, _write_compact, compact_json_bytes
from dwg_semantic.core.workflow_observation import measured, workflow_scope
from dwg_semantic.geometry.assembly_contract import (
    RECIPE_SCHEMA,
    _assembly_decisions,
    _prepared_base_rules,
)
from dwg_semantic.geometry.slabs.roof_inputs import check_roof_inputs
from dwg_semantic.recognition.job_context import load_report_context
from dwg_semantic.recognition.source_composites import COMPOSITE_FILE, apply_source_composites


def verify_assembly_recipe(base, document, classification, decisions, *, job=None, _slab_groups=None):
    marker = base.get('assembly_recipe')
    if marker is None:return  # Existing independently supplied base contract.
    if not isinstance(marker,dict) or marker.get('schema') != RECIPE_SCHEMA:
        raise WorkflowError('基底組裝配方版本不支援。')
    from dwg_semantic.core.validation_receipts import valid, record
    proof=assembly_proof(base,document,classification,decisions)
    if job is not None and valid(job,'independent-base',proof):
        if any(decisions.get(key) != value for key, value in _prepared_base_rules(base).items()):
            raise WorkflowError('基底衍生規則與獨立組裝結果不同。')
        return {'status':'reused_independent_validation','geometry_replayed':False}
    from dwg_semantic.geometry.building_geometry import assemble_building_base
    expected,effective = measured('independent_building_recipe_replay',assemble_building_base,document,classification,decisions,
                                  _slab_groups=_slab_groups)
    if digest(expected) != digest(base):raise WorkflowError('可信基底與目前來源／決策的獨立組裝結果不同。')
    for key in ('prepared_base_height_rules','prepared_categories_by_primary_layer'):
        if effective.get(key) != decisions.get(key):raise WorkflowError('基底衍生規則與獨立組裝結果不同。')
    if job is not None:record(job,'independent-base',proof)
    return {'status':'independently_replayed','geometry_replayed':True}


def assembly_proof(base, document, classification, decisions):
    from dwg_semantic.core.review_cache import runtime_fingerprint
    return {'runtime':runtime_fingerprint(),'document':digest(document),'classification':digest(classification),
            'decisions':digest(_assembly_decisions(decisions)),'base':digest(base)}


@workflow_scope('initial','prepare_base')
@blocked_diagnostic_guard('prepare_base')
def prepare_base_job(job, output, *, composites=None, rerun_reason=None):
    from dwg_semantic.recognition.classifier import attach_automatic_plan
    from dwg_semantic.modeling.prepared import validate_prepared_building_base
    job,output = Path(job).resolve(),Path(output).resolve()
    if output.parent == job and output.name != 'prepared-building-base.plan.json':
        raise WorkflowError('job 根目錄的基底輸出僅可命名 prepared-building-base.plan.json。')
    if (job/'approval.json').exists():raise WorkflowError('已核定工作請先 revise 建立新版本。')
    if output.exists() or (job/'prepared-building-base.plan.json').exists():
        raise WorkflowError('基底已存在；請保留舊版並建立新版本。')
    context = measured('job_context',load_report_context,job,require_decisions=True)
    document,c,decisions = context['document'],context['classification'],context['decisions']
    from dwg_semantic.modeling.additive_revision import check_job as check_additive_job
    check_additive_job(job,document,decisions)
    recipe = _read(Path(composites)) if composites else _read(job/COMPOSITE_FILE) if (job/COMPOSITE_FILE).is_file() else None
    from dwg_semantic.geometry.data_contract import check_context
    if recipe is not None:
        from dwg_semantic.geometry.data_contract import check_inputs
        basic = check_inputs(document, decisions, c, composites=recipe)
    else:
        basic = check_context(context)
    if basic['issues']:
        return {**basic, 'base_written': False}
    freshness = _source_freshness(document)
    if freshness:raise WorkflowError('；'.join(freshness))
    if c.get('automatic_plan') is not None or recipe is not None:
        c.setdefault('components',{});c.setdefault('counts',{})
        measured('recognition',attach_automatic_plan,c,document,context['rules'],decisions.get('recognition'),
                 slab_decisions=decisions.get('slabs'),review_cache=ReviewCache(job/'.review-cache'))
    if recipe is not None:apply_source_composites(document,c,recipe,rules=context['rules'],decisions=decisions)
    from dwg_semantic.geometry.standard_defaults import _fixed_stair_source_defaults
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions
    info = _read(job/'job.json') if (job/'job.json').is_file() else {}
    if info.get('modeling_standard') and not isinstance(decisions.get('modeling_standard'),dict):
        raise WorkflowError('固定規範已從本案決策移除；請先修正決策。')
    _fixed_stair_source_defaults(document,c,decisions)
    issues = apply_standard_decisions(decisions,c,document=document)
    from dwg_semantic.recognition.source_profiles import profile_review_blockers
    issues += profile_review_blockers(c.get('audits',{}).get('source_profile_review_requests',[]),decisions)
    if issues:return {'status':'blocked','issues':issues,'summary':issue_summary(issues),'base_written':False,'approval_granted':False}
    from dwg_semantic.geometry.data_contract import check_inputs
    basic = check_inputs(document, decisions, c, composites=recipe)
    if basic['issues']:
        return {**basic, 'base_written': False}
    checked_roofs, slab_preparation = check_roof_inputs(document, c, decisions)
    if checked_roofs and checked_roofs['issues']:
        return {**checked_roofs, 'base_written': False}
    from dwg_semantic.geometry.building_geometry import assemble_building_base
    base,effective = assemble_building_base(document,c,decisions, _slab_groups=slab_preparation['payload']['groups'] if slab_preparation else None)
    if base.get('blockers'):
        return {'status': 'blocked', 'issues': base['blockers'], 'summary': issue_summary(base['blockers']),
                'base_written': False, 'approval_granted': False, 'validation_skipped': 'existing_base_blockers'}
    if slab_preparation and decisions.get('modeling_standard'):
        from dwg_semantic.geometry.underside_preflight import spatial_diagnostics
        diagnostic = measured('underside_boundary_2d_diagnostic', spatial_diagnostics,
            document,c,decisions,slab_preparation,base=base)
        if diagnostic['issues']:
            from dwg_semantic.geometry.underside_preflight import publish_blocked_draft
            draft_files=publish_blocked_draft(context,diagnostic)
            return {'status':'blocked','issues':diagnostic['issues'],'summary':issue_summary(diagnostic['issues']),
                    'underside_diagnostics':diagnostic,'base_written':False,'approval_granted':False,
                    **draft_files,
                    'next_step':'Copy underside_draft, explicitly select and complete evidence; edit-decisions --patch-json <choices>; then necessary prepare-base and full review'}
    checked = measured('base_validation',validate_prepared_building_base,base,document,c,effective)
    if checked.get('blockers'):
        return {'status':'blocked','issues':checked['blockers'],'summary':issue_summary(checked['blockers']),
                'base_written':False,'approval_granted':False}
    for name,value in context['view']['file_hashes'].items():
        if not (job/name).is_file() or digest_file(job/name) != value:
            raise WorkflowError('工作資料在基底準備期間已變更；請重新讀取。')
    freshness = _source_freshness(document)
    if freshness:raise WorkflowError('；'.join(freshness))
    if output.exists() or (job/'approval.json').exists():raise WorkflowError('基底輸出或核定狀態已變更；請重新讀取。')
    content = compact_json_bytes(base)
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('xb') as stream:
        stream.write(content)
    if recipe is not None:_write(job/COMPOSITE_FILE,recipe)
    _write_compact(job/'classification.json',c);_write(job/'decisions.json',effective)
    return {'status':'ready_for_review','base':str(output),'base_sha256':digest_file(output),
            'group_count':len(base['groups']),'height_rule_count':len(effective['prepared_base_height_rules']),
            'base_written':True,'approval_granted':False,'native_delivery_created':False}

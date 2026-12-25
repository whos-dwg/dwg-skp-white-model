"""Stable source evidence interface shared by initial modeling and sync.

Proposals are diagnostic only. They cannot approve a role, declare missing
material to be reference, or produce a trusted prepared base.
"""

import json
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError, issue_records, issue_summary
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.workflow_io import _read, _source_freshness, _write, _write_compact
from dwg_semantic.core.workflow_observation import measured, workflow_scope


@workflow_scope('initial','source_report')
def source_report(job, output, *, diagnostic_base=False, source_ids=(), candidate_ids=(), candidate_refs=(), layers=(), instance_refs=(),evidence_map=False,map_bounds=None,issue_indices=(),from_report=None,underside=False,prepared_base_plan=None,include_sources=False):
    from dwg_semantic.recognition.job_context import load_report_context, verify_report_inputs
    from dwg_semantic.recognition.plan_geometry import SourceIndex, shape_of
    from dwg_semantic.recognition.classifier import attach_automatic_plan
    from dwg_semantic.recognition.source_composites import attach_job_composites
    from dwg_semantic.geometry.building_geometry import assemble_building_base
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions
    from dwg_semantic.core.review_cache import ReviewCache
    from shapely.ops import unary_union
    job,output=Path(job).resolve(),Path(output).resolve()
    if output==job or output.exists():
        raise WorkflowError('來源報告需使用尚未存在的獨立輸出資料夾。')
    context=measured('job_context',load_report_context,job,include_saved_review=True)
    if prepared_base_plan is not None and (not underside or diagnostic_base or from_report is not None):
        raise WorkflowError('--prepared-base-plan僅供--underside明示唯讀觀察；不可與diagnostic-base/from-report並用。')
    doc,dec,cla=context['document'],deepcopy(context['decisions'] or {}),context['classification']
    from dwg_semantic.recognition.candidate_contract import _recipe_candidate_view
    if (job/'source-composites.json').is_file():
        cla=_recipe_candidate_view(doc,cla,_read(job/'source-composites.json'))
    from dwg_semantic.geometry.data_contract import check_context, require_source_inputs, SCHEMA
    source_inputs = require_source_inputs(doc)
    from dwg_semantic.geometry.source_queries import select_scope, saved_payload, source_evidence, remainder_records
    from dwg_semantic.geometry.source_relations import relation_view
    saved_review=context['saved_review']
    saved, saved_basis=saved_payload(context,saved_review)
    reused=None
    if from_report is not None:
        from dwg_semantic.geometry.source_report_reuse import read_report
        reused=read_report(context,from_report)
        if diagnostic_base:
            raise WorkflowError('--from-report 與 --diagnostic-base 不可並用；漂移後請另建報告。')
        cla=reused['classification']
    basic=check_context(context,payload=saved if saved_basis['state']=='current' else None,
                        _source_inputs=source_inputs)
    issues=list(doc['intake'].get('blockers',[]))+_source_freshness(doc)
    if issues:raise WorkflowError('來源報告的原圖未通過新鮮度檢查：'+str(issues))
    saved_issues=list(saved_review.get('blockers',[]))
    base=None
    preflight_slabs=None
    if diagnostic_base and not basic['issues']:
        cla = deepcopy(cla)  # Recognition and composition update this diagnostic view.
        if cla.get('automatic_plan')is not None:
            measured('recognition',attach_automatic_plan,cla,doc,context['rules'],dec.get('recognition'),
                slab_decisions=dec.get('slabs'),review_cache=ReviewCache(job/'.review-cache'))
        attach_job_composites(job,doc,cla)
        issues=apply_standard_decisions(dec,cla,document=doc)
        from dwg_semantic.geometry.data_contract import check_inputs
        basic = check_inputs(doc, dec, cla)
        if not issues and not basic['issues']:
            from dwg_semantic.geometry.slabs.roof_inputs import check_roof_inputs
            roof_check, preflight_slabs = check_roof_inputs(doc, cla, dec)
            if roof_check and roof_check['issues']:
                basic = roof_check
        if not issues and not basic['issues']:
            base, _ = measured('diagnostic_building_recipe', assemble_building_base, doc, cla, dec,
                               _slab_groups=preflight_slabs['payload']['groups'] if preflight_slabs else None)
            issues=list(base.get('blockers',[]))
    if reused is not None:
        base=reused['base']
    underside_diagnostic = None
    if underside or reused is not None and reused.get('underside') is not None:
        if reused is not None:
            if reused.get('underside') is None:
                raise WorkflowError('原報告未做板底診斷；請另建 source-report --underside。')
            underside_diagnostic = reused['underside']
        else:
            from dwg_semantic.geometry.underside_preflight import report_diagnostics
            apply_standard_decisions(dec,cla,document=doc)
            observed_base=base
            observation=None
            if prepared_base_plan is not None:
                path=Path(prepared_base_plan).resolve();before=digest_file(path)
                observed_base=_read(path)
                from dwg_semantic.core.primitives import json_sha256 as digest
                if (observed_base.get('document_digest') != digest(doc) or
                    observed_base.get('source_manifest',{}).get('source_sha256') != doc['intake']['source_sha256'] or
                    any(g.get('category')=='slab' for g in observed_base.get('groups',[])) or
                    not observed_base.get('groups') or before != digest_file(path)):
                    raise WorkflowError('板底觀察需同一document／來源的純建築基底；不轉移舊base資格。')
                observation={'path':str(path),'sha256':before,'qualified':False,
                    'state':'explicit_retained_geometry_observation_not_current_recipe_validation'}
            underside_diagnostic = report_diagnostics(context,cla,dec,base=observed_base,packet=preflight_slabs)
            if observation is not None:
                underside_diagnostic.update(basis=observation['state'],observed_base=observation)
    automatic=cla.get('automatic_plan',{})
    index=SourceIndex(doc, include_planes=False)
    scope=select_scope(doc,cla,index,source_ids=source_ids,layers=layers,candidate_ids=candidate_ids,
                       candidate_refs=candidate_refs,instance_refs=instance_refs,_copy_candidates=False)
    candidates=scope['candidates']
    sources=[index.by_id[k]for k in scope['direct_source_ids']]
    observed=base if base is not None else saved
    basis={'kind':'current_diagnostic_building_recipe','state':'current','file':str(output/'diagnostic-base.plan.json'),
           'source_sha256':doc['intake']['source_sha256'],'input_file_hashes':deepcopy(context['view']['file_hashes']),
           'approval_granted':False}if base is not None else saved_basis
    if reused is not None:
        basis=deepcopy(reused['report']['evidence_basis'])
    artifact='diagnostic_base'if base is not None else'model_plan'
    geometry_details={}
    if base is not None:
        groups={g['id']:g for g in base.get('groups',[])}
        air=unary_union([shape_of(row).boundary for s in automatic.get('facade_systems',[])
                         for row in s.get('bay_air_regions',[])])
        air_band=air.buffer(index.precision)
        for row in base.get('final_source_accounting',{}).get('records',[]):
            key=row['source_entity_id']
            if key not in scope['direct_source_ids']:continue
            validation=row.get('geometry_validation')or{}
            if row.get('status')!='pending'and validation.get('uncovered_length_mm')==0:continue
            item={'source_entity_id':key,'source_layer':row.get('source_layer'),
                  'status':row['status'],'component_ids':row.get('component_or_boundary_ids',[]),
                  'geometry_validation':validation,'disposition':'requires_semantic_review'}
            supported=[shape_of(groups[k])for k in item['component_ids']if k in groups]
            lines=index.lines_by_id.get(key,[])
            if base is not None and lines:
                material=unary_union(supported).buffer(index.precision)
                missing_line=unary_union([line.difference(material)for line in lines])
                item.update(uncovered_geometry_wkt=missing_line.wkt,
                    measured_uncovered_length_mm=missing_line.length,
                    facade_air_boundary_length_mm=missing_line.intersection(air_band).length,
                    outside_facade_air_boundary_length_mm=missing_line.difference(air_band).length)
            geometry_details[key]=item
    from dwg_semantic.geometry.slabs.slab_modeling import prepare_slabs
    slabs=deepcopy(reused['slabs']) if reused is not None else None
    if diagnostic_base and not basic['issues'] and not issues and dec.get('slabs',{}).get('enabled'):
        slabs=deepcopy(preflight_slabs['payload']) if preflight_slabs else measured('diagnostic_slab_regions',prepare_slabs,doc,dec['slabs'])
        issues.extend(slabs.get('blockers',[]))
    payloads=[(observed,basis,artifact)]
    if slabs is not None:payloads.append((slabs,{'kind':'current_diagnostic_slabs','state':'current'},'diagnostic_slabs'))
    classification_changed=cla!=context['classification']
    relations=relation_view({**context,'classification':cla},index,scope,payloads,
        classification_artifact='queried_classification'if classification_changed else'classification')
    evidence=source_evidence(context,index,scope,observed,basis,
        dependency_ids=relations['dependency_source_ids'],artifact=artifact)
    # Index the already computed relations once; do not expand each slab's
    # complete source graph again for every supporting source record.
    accounted=defaultdict(list); depended=defaultdict(list)
    for relation in relations['edges']:
        target=relation['to']
        if target.get('kind')!='source':continue
        if relation['type']=='accounts_for_source_material_or_boundary':
            accounted[target['source_entity_id']].append(relation['from'])
        if relation['type']=='depends_on_source'and relation['from']['kind']in {'component','boundary','opening'}:
            depended[target['source_entity_id']].append(relation['from'])
    def ref_key(ref):return json.dumps(ref,sort_keys=True,ensure_ascii=False)
    node_index={ref_key(node['ref']):(i,node)for i,node in enumerate(relations['nodes'])}
    for row in evidence:
        key=row['source_ref']['source_entity_id']
        refs=accounted[key]
        row['representation_refs']=refs
        representation_refs={ref_key(ref)for ref in [*refs,*depended[key]]}
        row['representations']=[{**{k:v for k,v in node.items()if k in
            ('ref','resolution','category','height','boundary_role','validity','evidence')},
            'relations_ref':{'artifact':'relations','pointer':'/nodes/'+str(i)+'/relations'}}
            for i,node in sorted(node_index[ref]for ref in representation_refs if ref in node_index)]
        if any(ref['kind']=='accounting_target'for ref in refs):
            row['coverage'].update(status='unavailable',reason='unresolved_accounting_target',
                                   source_length_mm=None,uncovered_length_mm=None)
    remainders=remainder_records(evidence)
    for row in remainders:
        detail=geometry_details.get(row['source_entity_id'],{})
        row.update({k:v for k,v in detail.items()if k.endswith('_wkt')or k.startswith('measured_')or k.endswith('_boundary_length_mm')})
    from dwg_semantic.recognition.mixed_roles import CODE as MIXED_ROLE_CODE, mixed_role_requests
    from dwg_semantic.recognition.source_profiles import profile_review_blockers
    role_issues = profile_review_blockers(mixed_role_requests(doc, context['rules']), dec)
    basic['issues'].extend({**row, 'field':'decisions.object_overrides', 'state':'pending', 'blocks':'model'}
                           for row in role_issues)
    scoped_basic,basic_indices=scoped_issues(basic['issues'],scope,relations)
    basic_positions={original:position for position,original in enumerate(basic_indices)}
    primary_issues=(reused['issues'] if reused is not None else issues if diagnostic_base else saved_issues)
    indexed_primary=[(i,row) for i,row in enumerate(primary_issues)
                     if not isinstance(row,dict) or row.get('code')!=MIXED_ROLE_CODE]
    current_issues=[row for _,row in indexed_primary] + basic['issues']
    origins=[{'kind':'current_diagnostic'if base is not None else'saved_review',
              'validity':'current'if base is not None else saved_basis['state'],
              'evidence':{'artifact':artifact if base is not None else'saved_review','pointer':'/blockers/'+str(i)}}
             for i,_ in indexed_primary]
    origins.extend({'kind':'current_preflight','validity':'current','evidence':{'artifact':'source_report',
                    'pointer':'/preflight/issues/'+str(basic_positions.get(i,i))}}for i in range(len(basic['issues'])))
    if underside_diagnostic is not None and reused is None:
        current_issues.extend(underside_diagnostic['issues'])
        origins.extend({'kind':'current_underside_diagnostic','validity':'current',
                        'evidence':{'artifact':'underside_diagnostics','pointer':'/issues/'+str(i)}}
                       for i in range(len(underside_diagnostic['issues'])))
    current_issues,selected_issue_indices=scoped_issues(current_issues,scope,relations)
    origins=[origins[i]for i in selected_issue_indices]
    if diagnostic_base:
        for i,origin in enumerate(origins):
            if origin['kind']!='current_preflight':
                origin.update(kind='current_diagnostic',validity='current',
                              evidence={'artifact':'issues','pointer':'/raw_issues/'+str(i)})
    causes=common_causes(current_issues,origins,evidence,source_sha256=doc['intake']['source_sha256'],
        relation_view=relations,known_source_ids=index.by_id.keys(),
        height_pending_ids={key for row in basic['issues']if row.get('code')=='height_requires_decision'
                            and row.get('state')=='pending'for key in row.get('source_entity_ids',[])})
    basic_view={**basic,'whole_job_issue_count':len(basic['issues']),'issues':scoped_basic,
                'issue_records':issue_records(scoped_basic),'summary':issue_summary(scoped_basic)}
    # Recheck exact bytes after computation, including optional input files.
    for name,sha in context['view']['file_hashes'].items():
        if not (job/name).is_file()or digest_file(job/name)!=sha:
            raise WorkflowError('來源報告計算期間輸入已改變：'+name)
    if _source_freshness(doc):raise WorkflowError('來源報告計算期間原圖已改變。')
    output.mkdir(parents=True,exist_ok=False)
    reference_candidates = [row for row in automatic.get("facade_reference_candidates", [])
                            if not scope["filtered"] or set(row["source_entity_ids"]) & set(scope["direct_source_ids"])]
    _write_compact(output/'candidates.json',{'candidates':candidates,
        'facade_reference_candidates': reference_candidates,'approval_granted':False})
    dependency_ids=[r['source_ref']['source_entity_id']for r in evidence if r['selection']=='dependency']
    selection={k:v for k,v in scope.items()if k!='candidates'}
    selection.update(dependency_source_ids=dependency_ids,direct_candidate_refs=[r.get('candidate_ref')for r in candidates])
    source_payload={'annotations':[row for row in sources if row.get('text')],
        'source_refs':[{'source_entity_id':key,'record_index':i}for i,key in enumerate(scope['direct_source_ids'])],
        'dependency_sources':[index.by_id[k]for k in dependency_ids if k in index.by_id]}
    if scope['filtered'] or include_sources:
        source_payload['sources'] = sources
    else:
        source_payload.update(schema='dwg-source-ref-v1', mode='job_document_ref', document='document.json',
                              document_sha256=context['view']['file_hashes']['document.json'],
                              source_count=len(sources))
    _write_compact(output/'sources.json',source_payload)
    _write(output/'selection.json',selection)
    _write_compact(output/'source-evidence.json',{'schema':'dwg-source-evidence-v1','basis':basis,'records':evidence})
    _write_compact(output/'relations.json',relations)
    from dwg_semantic.recognition.candidate_review import form_evidence, assembly_evidence, decision_draft
    forms=measured('candidate_form_evidence',form_evidence,doc,cla,dec,candidates,observed,basis,index)
    _write_compact(output/'candidate-forms.json',{'records':forms,'assemblies':assembly_evidence(cla,candidates),
        'source_disposition_is_not_form_coverage':True,'approval_granted':False})
    slab_refs=[n['ref']for n in relations['nodes']if n['ref']['kind']in {'system','shell','region'}]
    _write_compact(output/'decision-draft.json',decision_draft(context,candidates,evidence,forms,slab_refs))
    if underside_diagnostic is not None:
        from dwg_semantic.geometry.underside_preflight import decision_draft as underside_draft
        _write(output/'underside-diagnostics.json',underside_diagnostic)
        _write(output/'underside-draft.json',underside_draft(context,underside_diagnostic,output))
        observed_input=underside_diagnostic.get('observed_base')
        if observed_input and digest_file(Path(observed_input['path']))!=observed_input['sha256']:
            raise WorkflowError('板底診斷期間觀察基底已變更。')
    _write(output/'root-causes.json',causes)
    if classification_changed:_write_compact(output/'queried-classification.json',cla)
    _write(output/'remainders.json',{'records':remainders,'approval_granted':False,
        'short_lines_are_not_automatically_reference':True})
    _write(output/'issues.json',{'schema':'dwg-typed-issues-v1','issue_records':issue_records(current_issues),
        'raw_issues':current_issues,'issue_origins':origins,'summary':issue_summary(current_issues),
        'basis':'current_diagnostic_assembly'if diagnostic_base and not basic['issues'] else
                'basic_preflight_only_saved_candidates'if diagnostic_base else'saved_review_not_new_geometry_validation'})
    if base is not None:_write_compact(output/'diagnostic-base.plan.json',base)
    if slabs is not None:_write_compact(output/'diagnostic-slabs.json',slabs)
    map_result=None
    if evidence_map or map_bounds is not None or issue_indices:
        from dwg_semantic.recognition.source_map import render_source_map
        map_result=measured('evidence_map',render_source_map,output,index,scope,candidates,observed,basis,remainders,current_issues,origins,
            bounds=map_bounds,issue_indices=issue_indices,source_sha256=doc['intake']['source_sha256'],
            input_file_hashes=context['view']['file_hashes'],candidate_forms=forms)
        for name,sha in context['view']['file_hashes'].items():
            if not(job/name).is_file()or digest_file(job/name)!=sha:raise WorkflowError('圖面輸出期間輸入已改變：'+name)
        if _source_freshness(doc):raise WorkflowError('圖面輸出期間來源已改變。')
    result={'schema':'dwg-source-report-v1','status':'needs_decisions'if current_issues else'diagnostic_ready',
        'data_contract':SCHEMA, 'preflight':basic_view,'selection':selection,'evidence_basis':basis,'evidence_map':map_result,
        'root_causes':causes,
        'relation_counts':{'nodes':len(relations['nodes']),'edges':len(relations['edges']),'unresolved':len(relations['unresolved'])},
        'coverage_counts':dict(Counter(r['coverage']['status']for r in evidence if r['selection']=='direct')),
        'slab_references':slab_refs,
        'candidate_form_counts':dict(Counter(r['role_state']for r in forms)),
        'candidate_forms':str(output/'candidate-forms.json'),'decision_draft':str(output/'decision-draft.json'),
        'underside_diagnostics':str(output/'underside-diagnostics.json') if underside_diagnostic is not None else None,
        'underside_draft':str(output/'underside-draft.json') if underside_diagnostic is not None else None,
        'analysis_reused':reused is not None,'reused_report':str(from_report) if reused is not None else None,
        'artifacts':{'document':str(job/'document.json'),'decisions':str(job/'decisions.json'),
            'classification':str(job/'classification.json'),'saved_review':str(job/'review.json'),
            'model_plan':str(job/'model.plan.json'),'diagnostic_base':str(output/'diagnostic-base.plan.json'),
            'diagnostic_slabs':str(output/'diagnostic-slabs.json'),'candidates':str(output/'candidates.json'),
            'relations':str(output/'relations.json'),'source_evidence':str(output/'source-evidence.json'),
            'sources':str(output/'sources.json'),
            'candidate_forms':str(output/'candidate-forms.json'),'decision_draft':str(output/'decision-draft.json'),
            'source_report':str(output/'source-report.json'),'issues':str(output/'issues.json'),
            'queried_classification':str(output/'queried-classification.json')if classification_changed else None},
        'source_sha256':doc['intake']['source_sha256'],'input_file_hashes':context['view']['file_hashes'],
        'source_counts_by_layer':dict(Counter(index.layers[k]for k in index.by_id)),
        'selected_source_counts_by_layer':dict(Counter(index.layers[k]for k in scope['direct_source_ids'])),
        'candidate_counts':dict(Counter(row['kind']for row in candidates)),
        'source_count':len(index.by_id),'selected_source_count':len(sources),'dependency_source_count':len(dependency_ids),
        'remainder_count':len(remainders),
        'issues':current_issues,'issue_records':issue_records(current_issues),'summary':issue_summary(current_issues),
        'diagnostic_base_computed':base is not None,'trusted_base_written':False,
        'approval_granted':False,'model_modified':False,'job_inputs_modified':False,
        'candidate_freshness':'computed_from_current_inputs'if diagnostic_base and not basic['issues'] else'saved_candidates_require_current_review',
        'files':{p.name:str(p)for p in output.iterdir()if p.is_file()}}
    from dwg_semantic.geometry.source_report_reuse import bind_report
    verify_report_inputs(context)
    if _source_freshness(doc):raise WorkflowError('報告綁定前來源已改變。')
    if underside_diagnostic and underside_diagnostic.get('observed_base'):
        observation=underside_diagnostic['observed_base']
        if digest_file(Path(observation['path']))!=observation['sha256']:raise WorkflowError('報告綁定前觀察基底已變更。')
    bind_report(result,context,output)
    _write(output/'source-report.json',result)
    return {**result,'report':str(output/'source-report.json')}


def edit_decisions(job, patch_file, *, _bound_context=None):
    """Apply typed edits only to an unapproved draft; never generates answers."""
    from dwg_semantic.recognition.job_context import job_input_binding, load_report_context, verify_report_inputs
    from dwg_semantic.core.decision_edit import prepare_patch
    job=Path(job).resolve()
    if (job/'approval.json').exists():raise WorkflowError('已核定工作請使用 revise。')
    context=_bound_context or load_report_context(job,require_decisions=True)
    if Path(context['job']) != job:
        raise WorkflowError('決策修改的工作路徑不符。')
    patch=_read(Path(patch_file))
    if isinstance(patch,dict) and patch.get('schema')=='dwg-source-decision-draft-v1':
        from dwg_semantic.recognition.candidate_review import draft_patch
        patch=draft_patch(context,patch)
    elif isinstance(patch,dict) and patch.get('schema')=='dwg-underside-decision-draft-v1':
        from dwg_semantic.geometry.underside_preflight import draft_patch
        patch=draft_patch(context,patch)
    from dwg_semantic.recognition.source_composites import COMPOSITE_FILE, contour_patch_recipe
    decision_patch = {k: v for k, v in patch.items() if k != 'source_composites'} if isinstance(patch, dict) else patch
    result,changes=prepare_patch(context['decisions'],decision_patch,source_sha256=context['document']['intake']['source_sha256'],
        decisions_file_sha256=context['view']['file_hashes']['decisions.json'],
        job_input_binding=job_input_binding(context) if 'job_input_binding' in patch else None)
    composites = contour_patch_recipe(context, result, patch)
    from dwg_semantic.geometry.data_contract import check_context, require_ready
    basic=check_context({**context, 'decisions':result},
        payload=_read(job/'model.plan.json') if (job/'model.plan.json').is_file() else None,
        composites=composites)
    require_ready({**basic, 'issues':[row for row in basic['issues'] if row['state']=='error']})
    from dwg_semantic.core.decision_audit import encoded, audit_record, commit_draft
    from hashlib import sha256
    def guard(composite_sha256=None):
        if(job/'approval.json').exists():raise WorkflowError('此版本已核定；請使用 revise。')
        if _source_freshness(context['document']):raise WorkflowError('來源已變更。')
        snapshot = context
        if composite_sha256 is not None:
            hashes = {**context['view']['file_hashes'], COMPOSITE_FILE: composite_sha256}
            snapshot = {**context, 'view': {**context['view'], 'file_hashes': hashes}}
        verify_report_inputs(snapshot)
    record=audit_record(patch,changes,prior_sha256=patch['expected_decisions_file_sha256'],
                        result_sha256=sha256(encoded(result)).hexdigest())
    for field in ('selection', 'batch_operations'):
        if field in patch:
            record[field] = patch[field]
    recipe_update = None
    if composites is not None:
        recipe_update = (COMPOSITE_FILE, encoded(composites))
        record['source_composites'] = {
            'prior_sha256': context['view']['file_hashes'].get(COMPOSITE_FILE),
            'result_sha256': sha256(recipe_update[1]).hexdigest(),
            'candidate_ids': sorted(patch['source_composites']),
        }
    receipt=commit_draft(job,result,record,guard,recipe_update=recipe_update)
    from dwg_semantic.geometry.intent_impact import patch_impact
    return {'status':'draft_edited_review_required','decisions_sha256':record['result_decisions_file_sha256'],
        **receipt,'changed_path_count':sum(c['changed']for c in changes),
        'patch_impact':patch_impact(job,context['decisions'],result,changes),
        'approval_granted':False,'geometry_recomputed':False}


def common_causes(issues, origins, evidence, *, source_sha256, relation_view, known_source_ids, height_pending_ids):
    sources = {r['source_ref']['source_entity_id']: r for r in evidence}
    current_hosts = {r['to'].get('component_id') for r in relation_view['edges'] if r['type'] == 'opening_host' and r['validity'] == 'current'}
    unresolved_hosts = {n['ref'].get('component_id') for n in relation_view['nodes']
                        if n['ref']['kind'] == 'component' and n['resolution'] == 'unresolved'}
    unresolved_hosts &= current_hosts
    groups = {}
    for i, row in enumerate(issue_records(issues)):
        origin = origins[i]
        ids = list(dict.fromkeys([*row.get('source_entity_ids', []), *row.get('source_ids', []),
                                  *([row['source_entity_id']] if isinstance(row.get('source_entity_id'), str) else [])]))
        component_ids = [*row.get('component_ids', []), *([row['component_id']] if isinstance(row.get('component_id'), str) else [])]
        cause, action, proof = None, None, []
        if origin['validity'] == 'current':
            if(row['code']in {'height_requires_decision','height_requires_confirmation'}and ids and
               set(ids)<=set(height_pending_ids)):
                keys = []
                for identity in ids:
                    source = sources.get(identity)
                    if not source or source['decision']['height_value_state']!='missing' or not source['decision']['category']:
                        keys = []; break
                    decision = source['decision']
                    keys.append({'kind': 'missing_decision_height', 'path': decision['height_path'],
                        'source_file': source.get('source_file'), 'base_z_mm': decision['requested_base_z_mm'],
                        'category': decision['category']})
                if keys and all(key == keys[0] for key in keys):
                    cause = keys[0]
                    action = {'operation': 'edit-decisions', 'file': 'decisions.json', 'path': cause['path']}
                    proof = [{'kind': 'current_effective_height_absent', 'source_entity_id': key} for key in ids]
            elif row['code'] == 'source_id_unknown' and ids and not any(key in known_source_ids for key in ids):
                cause = {'kind': 'missing_source_dependency', 'source_entity_ids': sorted(ids), 'field': row.get('field')}
                action = {'operation': 'review_source_binding', 'field': row.get('field')}
                proof = [{'kind': 'reference_absent_from_current_source_document', 'source_entity_ids': sorted(ids)}]
            elif row['code'] == 'opening_host_unknown' and row.get('component_id') in unresolved_hosts:
                cause = {'kind': 'missing_explicit_host_record', 'component_id': row['component_id'], 'field': row.get('field')}
                action = {'operation': 'review_host_binding', 'component_id': row['component_id'], 'field': row.get('field')}
                proof = [{'kind': 'explicit_host_has_no_matching_record_in_supplied_payload'}]
        if cause is not None:
            key = ('proven', json.dumps(cause, sort_keys=True, ensure_ascii=False))
        else:
            # Identical unknown observations may be displayed together, but this
            # is explicitly not a claim that their underlying causes are shared.
            key = ('unknown', json.dumps({k: v for k, v in row.items() if k != 'index'}, sort_keys=True, ensure_ascii=False))
        group = groups.setdefault(key, {'cause_status': 'proven_missing_input' if cause else 'unknown',
            'cause': deepcopy(cause), 'action': action or {'operation': 'inspect_issue_evidence'},
            'issue_indices': [], 'issue_codes': [], 'source_entity_ids': [], 'component_ids': [],
            'proof': proof, 'source_sha256': source_sha256, 'evidence_origins': []})
        group['issue_indices'].append(i)
        for field, values in [('issue_codes', [row['code']]), ('source_entity_ids', ids), ('component_ids', component_ids)]:
            group[field] = sorted(set(group[field]) | set(values))
        if origin not in group['evidence_origins']:
            group['evidence_origins'].append(deepcopy(origin))
    rows = sorted(groups.values(), key=lambda g: (g['cause_status'] == 'unknown', g['issue_indices'][0]))
    for i, group in enumerate(rows):
        group.update(cause_index=i, issue_count=len(group['issue_indices']),
            affected_source_count=len(group['source_entity_ids']), affected_component_count=len(group['component_ids']),
            common_cause_proven=group['cause_status'] != 'unknown' and
                                (len(group['issue_indices']) > 1 or len(group['source_entity_ids']) > 1))
    return {'schema': 'dwg-source-causes-v1', 'issue_count': len(issues), 'group_count': len(rows),
            'proven_group_count': sum(g['cause_status'] != 'unknown' for g in rows),
            'unknown_issue_count': sum(g['issue_count'] for g in rows if g['cause_status'] == 'unknown'),
            'groups': rows, 'detail_file': 'issues.json', 'conservation': 'every_issue_index_occurs_exactly_once'}


def scoped_issues(issues, scope, relations):
    """Retain global/unattributed issues; narrow explicitly attributed scopes."""
    source_ids = set(scope['direct_source_ids']) | set(scope['dependency_source_ids']) | set(relations['dependency_source_ids'])
    component_ids = {n['ref'].get('component_id') for n in relations['nodes'] if 'component_id' in n['ref']}
    candidate_ids = {r.get('id') for r in scope['candidates'] if r.get('id')}
    systems = {n['ref'].get('system_id') for n in relations['nodes'] if 'system_id' in n['ref']}
    selected, indices = [], []
    for i, raw in enumerate(issues):
        row = raw if isinstance(raw, dict) else {}
        refs = set(row.get('source_entity_ids', [])) | set(row.get('source_ids', []))
        if isinstance(row.get('source_entity_id'), str):
            refs.add(row['source_entity_id'])
        components = set(row.get('component_ids', []))
        if isinstance(row.get('component_id'), str):
            components.add(row['component_id'])
        attributed = bool(refs or components or row.get('candidate_id') or row.get('system_id'))
        if not scope['filtered'] or not attributed or refs & source_ids or components & component_ids or row.get('candidate_id') in candidate_ids or row.get('system_id') in systems:
            selected.append(deepcopy(raw)); indices.append(i)
    return selected, indices

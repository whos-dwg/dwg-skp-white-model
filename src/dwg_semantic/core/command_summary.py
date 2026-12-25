"""Compact optional CLI output; complete review/QA artifacts are retained."""
from pathlib import Path


def _scope_counts(scope):
    return {key: (value if isinstance(value,(str,int,float,bool,type(None))) else
                  {'count':len(value)}) for key,value in scope.items()}


def _impact(impact):
    value={key:impact[key]for key in ('schema','mode','eligible','reuse_scope','native_state',
           'previous_approval_transferred','actual_calls','component_calculation_counts','native_preflight_evidence',
           'authentication','next_action')if key in impact}
    for key in ('reasons','changes','change_kinds','reused','invalidated','recomputed','not_performed'):
        rows=impact.get(key)
        if isinstance(rows,list):
            value[key+'_count']=len(rows)
            if key in ('reasons','change_kinds','not_performed'):value[key]=rows[:5]
    for key in ('source_revision','slab_change','opening_height'):
        if isinstance(impact.get(key),dict):value[key]=_scope_counts(impact[key])
    return value


def _issue(row):
    if not isinstance(row,dict):return str(row)[:600]
    value={key:row[key]for key in ('code','rule','field','status','id','component_id','candidate_id')if key in row}
    for key in ('message','detail','reason'):
        if key in row:value[key]=str(row[key])[:600]
    for key in ('source_entity_ids','component_ids'):
        if isinstance(row.get(key),list):value[key]=row[key][:5];value[key+'_count']=len(row[key])
    return value


def _cause(cause):
    if not isinstance(cause,dict):return cause
    value=dict(cause)
    if isinstance(value.get('source_entity_ids'),list):
        value['source_entity_ids']=cause['source_entity_ids'][:5]
        value['source_entity_ids_count']=len(cause['source_entity_ids'])
    return value


def summarize(result, job=None):
    if result.get('schema') == 'dwg-job-diagnostics-v1':
        # Diagnose is a read-only discovery command, including --summary.
        # Do not send it through the result-sidecar writer below.
        context = result['context']
        source = context['source']
        issues = result['issue_records']
        return {**{key: result[key] for key in ('schema', 'workflow', 'status', 'next_action',
                'geometry_recomputed', 'applications_contacted', 'model_modified',
                'approval_granted', 'native_validation_performed')},
            'source': {key: source.get(key) for key in ('source_path', 'source_sha256', 'units')},
            'version': {key: context.get(key) for key in ('source_version_sha256', 'decisions_sha256',
                'rules_sha256', 'review_sha256', 'decision_state', 'applied_state')},
            'issue_count': len(issues), 'issues_preview': [_issue(row) for row in issues[:5]],
            'issues_truncated': len(issues) > 5,
            'required_next_evidence': result.get('required_next_evidence'),
            'job_inputs_modified': False}
    if result.get('schema') == 'dwg-authority-readiness-v1' or 'readiness' in result:
        return result
    if result.get('schema') in ('dwg-base-selection-v1', 'dwg-skp-route-preflight-v1'):
        # Selection already is bounded metadata, and must retain rejection reasons.
        return result
    keys=('schema','status','review_sha256','group_count','all_pass','saved_file','sha256',
          'base','base_written','base_sha256','report','files','approval_granted',
          'geometry_replayed','recognition_performed','native_probe_performed',
          'source_count','remainder_count','candidate_counts','trusted_base_written',
          'candidate_form_counts','candidate_forms','decision_draft','analysis_reused','reused_report',
          'underside_diagnostics','underside_draft','underside_result','underside_diagnostics_file','patch_impact','draft_only','job','next_step',
          'decisions_sha256','model_modified','job_inputs_modified','preflight_only','decision_state',
          'edit_id','audit_file','audit_state','changed_path_count','record_count','current_decisions_file_sha256','evidence_map',
          'previous_approval_transferred','validation_receipt')
    value={k:result[k]for k in keys if k in result}
    if isinstance(result.get('underside_diagnostics'),dict):
        diagnostic=result['underside_diagnostics']
        value['underside_diagnostics']={k:diagnostic.get(k) for k in ('schema','basis','spatial_check','reason')}
        value['underside_diagnostics'].update(uncovered_region_count=len(diagnostic.get('uncovered_regions',[])),
            boundary_support_count=len(diagnostic.get('boundary_supports',[])),issue_count=len(diagnostic.get('issues',[])))
    if isinstance(result.get('change_impact'),dict):value['change_impact']=_impact(result['change_impact'])
    if result.get('schema') == 'dwg-change-impact-v1' and 'eligible' in result:
        value['reuse_eligibility'] = _impact(result)
    if 'root_causes' in result:
        causes=result['root_causes']
        value['cause_summary']={k:causes[k]for k in ('issue_count','group_count','proven_group_count','unknown_issue_count')}
        value['cause_groups']=[{k:g[k]for k in ('cause_index','cause_status','cause','issue_count',
            'affected_source_count','affected_component_count','common_cause_proven','action')}
            for g in causes['groups'][:5]]
        for group in value['cause_groups']:group['cause']=_cause(group['cause'])
        value['cause_groups_truncated']=len(causes['groups'])>5
        value['query_counts']={k:result[k]for k in ('selected_source_count','dependency_source_count','coverage_counts','relation_counts')if k in result}
        value['evidence_basis']={k:result['evidence_basis'].get(k)for k in ('kind','state','mismatches','missing_evidence')}
    value['blocker_count']=len(result.get('blockers',result.get('issues',[])))
    value['issues_preview']=[_issue(row)for row in result.get('blockers',result.get('issues',[]))[:5]]
    if isinstance(result.get('summary'),dict):
        groups=result['summary'].get('groups',[])
        value['issue_group_count']=len(groups)
        value['issue_groups_truncated']=len(groups)>5
        value['issue_groups']=[{'code':g['code'],'field':g.get('field'),
            'count':len(g.get('issue_indices',[])),
            'source_count':len(g.get('source_entity_ids',[])),
            'component_count':len(g.get('component_ids',[]))}for g in groups[:5]]
    if 'groups'in result:value['group_count']=len(result['groups'])
    if 'checks'in result:value['qa_check_count']=len(result['checks'])
    if isinstance(result.get("delivery_overlay"), dict):
        overlay = result["delivery_overlay"]
        value["delivery_overlay"] = {key: overlay[key] for key in ("path", "source_counts", "reopened_counts", "difference_counts")}
    if job:
        root=Path(job).resolve()
        value['artifacts']={**result.get('artifacts',{}),**{name:str(root/name)for name in
            ('review.json','model.plan.json','delivery_qa.json','review-performance.json','change-impact.json')if(root/name).is_file()}
        }
        if root.is_dir():
            # A single complete response sidecar accompanies the bounded CLI
            # view. It is outside the physical job roster; full JSON is unchanged.
            from uuid import uuid4
            from dwg_semantic.core.workflow_io import _write
            full=root/'performance'/('command-result-'+uuid4().hex+'.json')
            _write(full,result)
            value['full_result_file']=str(full)
    value['complete_artifacts_retained']=True
    return value

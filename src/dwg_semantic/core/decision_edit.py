"""Version-bound structured decision edits; never confer approval."""
import json
from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError


PATCH_SCHEMA = 'dwg-job-decision-patch-v1'
PATCH_OPERATIONS = {'set', 'remove'}


def apply_patch(decisions, patch, *, source_sha256, decisions_file_sha256):
    return prepare_patch(decisions,patch,source_sha256=source_sha256,
                         decisions_file_sha256=decisions_file_sha256)[0]


def path_state(value,path):
    try:
        for part in path:
            if isinstance(value,dict)and not isinstance(part,str):raise KeyError(part)
            if isinstance(value,list)and(not isinstance(part,int)or isinstance(part,bool)or part<0):raise KeyError(part)
            value=value[part]
        return {'exists':True,'value':deepcopy(value)}
    except(KeyError,IndexError,TypeError):
        return {'exists':False}


def prepare_patch(decisions, patch, *, source_sha256, decisions_file_sha256, job_input_binding=None):
    allowed = {'schema','source_sha256','expected_decisions_file_sha256','reason','edits','job_input_binding','selection',
               'batch_operations'}
    if (not isinstance(patch,dict) or set(patch)-allowed or
        patch.get('schema') != PATCH_SCHEMA or
        patch.get('source_sha256') != source_sha256 or
        patch.get('expected_decisions_file_sha256') != decisions_file_sha256 or
        not isinstance(patch.get('reason'),str) or not patch['reason'].strip() or
        not isinstance(patch.get('edits'),list) or not patch['edits']):
        raise WorkflowError('決策修改缺來源、本版雜湊、理由或有效 edits。')
    if 'job_input_binding' in patch and (
            job_input_binding is None or patch['job_input_binding'] != job_input_binding):
        raise WorkflowError('job_inputs_changed：補丁的工作輸入已漂移，請重新產生補丁。')
    if 'selection' in patch:
        selection = patch['selection']
        if (not isinstance(selection, dict) or set(selection) != {'candidate_ids', 'source_ids'}
                or any(not isinstance(ids, list) or any(not isinstance(key, str) or not key for key in ids)
                       or len(ids) != len(set(ids)) for ids in selection.values())):
            raise WorkflowError('補丁的候選及來源清單格式無效。')
    if 'batch_operations' in patch:
        operations = patch['batch_operations']
        fields = {'action', 'reason', 'cluster_ids', 'candidate_ids', 'source_ids', 'target_ids'}
        if not isinstance(operations, list) or not operations or any(
                not isinstance(row, dict) or row.keys() != fields
                or not all(isinstance(row[key], str) for key in ('action', 'reason'))
                or any(not isinstance(row[key], list) or any(not isinstance(v, str) for v in row[key])
                       for key in ('cluster_ids', 'candidate_ids', 'source_ids', 'target_ids')) for row in operations):
            raise WorkflowError('補丁的批次操作紀錄格式無效。')
    result = deepcopy(decisions)
    changes=[]
    protected = {'source_sha256','prepared_base_height_rules','prepared_categories_by_primary_layer','component_height_rules',
                 'confirmation','approved_by','approval','review_sha256','runtime_sha256','decision_context','initial_component_index','additive_revision'}
    for edit in patch['edits']:
        path = edit.get('path') if isinstance(edit,dict) else None
        if (not isinstance(path,list) or not path or not all(isinstance(p,(str,int)) and not isinstance(p,bool) for p in path)
            or path[0] in protected or edit.get('op') not in PATCH_OPERATIONS
            or set(edit)-{'op','path','value'} or (edit['op']=='set' and 'value' not in edit)):
            raise WorkflowError('決策修改路徑或動作無效；衍生規則必須重新計算。')
        node = result
        before=path_state(result,path)
        try:
            for part in path[:-1]:
                if isinstance(node,dict)and not isinstance(part,str):raise KeyError(part)
                if isinstance(node,dict) and part not in node:
                    if edit['op'] != 'set': raise KeyError(part)
                    node[part] = {}
                if isinstance(node,list) and (not isinstance(part,int) or part < 0): raise KeyError(part)
                node = node[part]
            part = path[-1]
            if isinstance(node,dict)and not isinstance(part,str):raise KeyError(part)
            if isinstance(node,list) and (not isinstance(part,int) or part < 0): raise KeyError(part)
            if edit['op']=='set': node[part] = deepcopy(edit['value'])
            else: del node[part]
        except (KeyError,IndexError,TypeError) as error:
            raise WorkflowError('決策修改路徑無法套用：'+str(path)) from error
        after=path_state(result,path)
        changed=json.dumps(before,sort_keys=True,allow_nan=False)!=json.dumps(after,sort_keys=True,allow_nan=False)
        changes.append({'op':edit['op'],'path':deepcopy(path),'before':before,'after':after,'changed':changed})
    if result.get('source_sha256') != source_sha256:
        raise WorkflowError('決策修改不能改變來源身分。')
    return result,changes

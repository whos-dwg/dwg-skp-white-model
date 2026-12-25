"""Typed workflow issues and summary counts."""
from __future__ import annotations


def issue_identities(issue):
    """Extract exact locator IDs from typed issues and their structured detail."""
    ids = []
    detail = issue.get('detail')
    for row in (issue, detail if isinstance(detail, dict) else {}):
        ids.extend(row.get(field) for field in (
            'candidate_id', 'component_id', 'opening_id', 'entity_id', 'source_entity_id'))
        for field in ('candidate_ids', 'component_ids', 'opening_ids', 'source_entity_ids', 'source_ids'):
            values = row.get(field)
            if isinstance(values, (list, tuple)):
                ids.extend(values)
    return list(dict.fromkeys(key for key in ids if isinstance(key, str) and key))


def issue_summary(issues):
    """Group issue classes without claiming they have a proven common cause."""
    groups = {}
    for index, issue in enumerate(issues):
        row = issue if isinstance(issue,dict) else {'code':'message','message':str(issue)}
        code = str(row.get('code') or row.get('rule') or 'unclassified')
        key = (code, str(row.get('field') or row.get('input') or ''))
        group = groups.setdefault(key, {'code':code,'field':key[1] or None,
            'issue_indices':[],'source_entity_ids':set(),'component_ids':set(),
            'common_cause_inferred':False})
        group['issue_indices'].append(index)
        for name in ('source_entity_ids','source_ids'):
            group['source_entity_ids'].update(row.get(name) or [])
        for name in ('candidate_id','component_id','id','system_id'):
            if isinstance(row.get(name),str):group['component_ids'].add(row[name])
        group['component_ids'].update(row.get('component_ids') or [])
    return {'issue_count':len(issues),'group_count':len(groups),'groups':[
        {**g,'source_entity_ids':sorted(g['source_entity_ids']),'component_ids':sorted(g['component_ids'])}
        for g in groups.values()]}


def issue_records(issues):
    """Stable typed diagnostic view; retain legacy/raw issues separately."""
    from copy import deepcopy
    return [({'index':index,**deepcopy(row),'code':str(row.get('code')or row.get('rule')or'unclassified')}
             if isinstance(row,dict)else{'index':index,'code':'message','message':str(row)})
            for index,row in enumerate(issues)]


class WorkflowError(ValueError):
    def __init__(self, message, *, issues=None):
        super().__init__(message)
        self.issues = issues

    def as_dict(self):
        result = {'status': 'error', 'message': str(self)}
        if self.issues is not None:
            result.update(schema='dwg-typed-issues-v1', issue_records=issue_records(self.issues),
                          summary=issue_summary(self.issues))
        return result

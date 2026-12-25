"""Type of independently calculated local model validation."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as fingerprint


class LocalValidation:
    """In-memory calculation context; there is no JSON activation flag."""
    def __init__(self,document,classification,decisions,base,slabs,independent):
        self.identity=fingerprint([document,classification,decisions,base])
        self.slabs=deepcopy(slabs)
        fit=independent.get('wall_under_roof_audit',{})
        self.revision={'groups':[deepcopy(g)for g in independent['groups']if g['category']!='slab'],
            'wall_under_roof_audit':deepcopy(fit),'height_rules':deepcopy(fit.get('height_rules',{})),'blockers':[]}
        if 'base_component_cut_audit'in independent:
            cuts=independent['base_component_cut_audit']
            self.revision['base_component_cut_audit']=deepcopy(cuts)
            self.revision['height_rules'].update(deepcopy(cuts.get('height_rules',{})))
        actual={g['id']for g in self.revision['groups']}
        self.revision['height_rules']={k:v for k,v in self.revision['height_rules'].items()if k in actual}

    def verify(self,document,classification,decisions,base):
        if self.identity!=fingerprint([document,classification,decisions,base]):
            raise WorkflowError('局部 prepared 獨立驗證輸入已改變。')

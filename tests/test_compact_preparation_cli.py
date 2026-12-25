"""Formal compact success/blocked/revision outputs retain complete responses."""
import json
from pathlib import Path
from unittest.mock import patch
import pytest
from test_opening_height_local import fixture
from test_change_impact import native_boundary
from dwg_semantic.pipeline import main
from dwg_semantic.workflow_io import _read, _write


def complete(summary):
    full=Path(summary['full_result_file'])
    assert full.is_file() and summary['complete_artifacts_retained']
    result=_read(full)
    assert result['status']==summary['status']
    return result


@pytest.mark.parametrize('blocked',[False,True])
def test_formal_compact_prepare_and_review_keep_complete_files(tmp_path,native_boundary,capsys,blocked):
    job,target=fixture(tmp_path/'source')
    if blocked:
        decisions=_read(job/'decisions.json')
        decisions['object_overrides'][target]['height_mm']=-100
        _write(job/'decisions.json',decisions)
    else:
        assert main(['prepare-base',str(job),'--output',str(job/'prepared-building-base.plan.json'),'--summary'])==0
        summary=json.loads(capsys.readouterr().out)
        assert complete(summary)['status']=='ready_for_review'
    assert main(['review',str(job),'--force-full','--summary'])==(2 if blocked else 0)
    summary=json.loads(capsys.readouterr().out);result=complete(summary)
    assert summary['status']==('blocked' if blocked else 'ready_for_confirmation')
    assert len(summary['issues_preview'])<=5 and 'groups'not in summary
    assert summary['review_sha256']==result['review_sha256']
    assert Path(summary['artifacts']['review.json']).is_file()


def test_formal_compact_source_revision_counts_scope_and_retains_details(tmp_path,native_boundary,capsys):
    from test_source_revision_local import baseline,observe
    job=baseline(tmp_path/'source','detach',True)
    source,current=observe(job,'detach')
    capsys.readouterr()
    with patch('dwg_semantic.intake.extract_document',return_value=current):
        assert main(['revise-source',str(job),'--to',str(tmp_path/'local'),'--source',str(source),'--summary'])==0
    summary=json.loads(capsys.readouterr().out);result=complete(summary)
    full_scope=result['change_impact']['source_revision']
    compact=summary['change_impact']['source_revision']
    assert isinstance(full_scope['scope_source_ids'],list)
    assert compact['scope_source_ids']=={'count':len(full_scope['scope_source_ids'])}
    assert not isinstance(compact.get('source_influence'),list)
    assert summary['review_sha256']==_read(tmp_path/'local/review.json')['review_sha256']


def test_compact_query_preserves_typed_cause_and_unknown_without_large_identity_lists(tmp_path,capsys):
    from test_source_queries import query_case,bind_saved
    from dwg_semantic.sync import main as sync_main
    job,_,decisions,payload=query_case(tmp_path/'query')
    decisions['layer_mapping']['A']['height_mm']=None;_write(job/'decisions.json',decisions);bind_saved(job,payload)
    with patch('dwg_semantic.base_assembly.assemble_building_base')as recipe,patch('dwg_semantic.classifier.attach_automatic_plan')as recognition:
        assert sync_main(['source-report',str(job),'--output',str(tmp_path/'out'),'--layer','A','--diagnostic-base','--summary'])==0
    assert recipe.call_count==recognition.call_count==0
    summary=json.loads(capsys.readouterr().out)
    causes=[g['cause']for g in summary['cause_groups']]
    assert any(cause and cause.get('kind')=='missing_decision_height' and cause.get('path') for cause in causes)
    assert all(cause is None or isinstance(cause,dict)for cause in causes)
    raw=_read(tmp_path/'out/root-causes.json')
    assert raw['proven_group_count']==summary['cause_summary']['proven_group_count']

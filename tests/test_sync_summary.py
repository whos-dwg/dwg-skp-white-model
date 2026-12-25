"""Compact sync reports retain the same complete artifacts as the core CLI."""
import json

from dwg_semantic.sync import main


def test_source_report_summary_preserves_full_mixed_issues(tmp_path, capsys, monkeypatch):
    from dwg_semantic import source_review

    job = tmp_path / 'job'
    job.mkdir()
    output = tmp_path / 'report'
    issues = ['中文\ue9ba', {'code': 17, 'message': 'fixture'}] * 1024

    def report(actual_job, actual_output, **filters):
        assert actual_job == job and actual_output == output
        assert filters['source_ids'] == ['entity:fixture']
        output.mkdir()
        full = output / 'source-report.json'
        full.write_text(json.dumps({'issues': issues}, ensure_ascii=False), encoding='utf-8')
        return {'status': 'ready', 'source_count': 1, 'issues': issues,
                'report': str(full), 'files': {'issues': str(full)},
                'summary': {'groups': [{'code': 'fixture', 'issue_indices': list(range(2048))}]}}

    monkeypatch.setattr(source_review, 'source_report', report)
    assert main(['source-report', str(job), '--output', str(output),
                 '--source-id', 'entity:fixture', '--summary']) == 0
    compact = json.loads(capsys.readouterr().out)
    assert compact['source_count'] == 1
    assert compact['blocker_count'] == 2048
    assert compact['issue_groups'][0]['count'] == 2048
    assert len(compact['issues_preview']) == 5
    assert json.loads((output / 'source-report.json').read_text(encoding='utf-8'))['issues'] == issues
    assert compact['report'] == str(output / 'source-report.json')


def test_summary_preserves_error_exit_and_does_not_create_output(tmp_path, capsys, monkeypatch):
    from dwg_semantic import source_review

    def reject(*args, **kwargs):
        raise ValueError('unknown source condition 中文\ue9ba')

    monkeypatch.setattr(source_review, 'source_report', reject)
    output = tmp_path / 'missing'
    assert main(['source-report', str(tmp_path), '--output', str(output), '--summary']) == 2
    assert json.loads(capsys.readouterr().err)['status'] == 'error'
    assert not output.exists()

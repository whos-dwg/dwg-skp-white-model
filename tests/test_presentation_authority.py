"""Authentication diagnostics and conservative additive restriction, L2 SDK seam."""
from pathlib import Path
import pytest

from dwg_semantic.change_impact import assess_reuse
from dwg_semantic.presentation_review import review_presentation
from dwg_semantic.workflow_io import _read, _write, WorkflowError
from test_change_impact import baseline, native_boundary, no_physical_calls, make_job


def test_auth_failure_is_read_only_and_does_not_create_key(tmp_path, native_boundary):
    import os
    job, _, _ = baseline(tmp_path / 'source')
    key = Path(os.environ['DWG_SKP_AUTHORITY_DIR']) / 'key-v1'
    key.unlink()
    before = (job / 'review.json').read_bytes()
    with no_physical_calls():
        assessment, _ = assess_reuse(job, allow_preview=True)
        assert assessment['authentication']['code'] == 'authority_key_missing'
        with pytest.raises(WorkflowError, match='authority_key_missing'):
            review_presentation(job)
    assert not key.exists() and (job / 'review.json').read_bytes() == before


def test_additive_presentation_is_explicitly_unsupported(tmp_path, native_boundary):
    job, _, _ = baseline(tmp_path / 'source')
    decision = _read(job / 'decisions.json')
    decision['additive_revision'] = {'synthetic':'restriction-only; no valid scope claim'}
    _write(job / 'decisions.json', decision)
    with no_physical_calls():
        assessment, _ = assess_reuse(job, allow_preview=True)
        assert assessment['authentication']['valid']
        assert not assessment['eligible']
        assert 'explicit_additive_revision_requires_preservation_review' in assessment['reasons']
        with pytest.raises(WorkflowError, match='preservation_review'):
            review_presentation(job)


def test_xref_bytes_drift_cannot_use_presentation(tmp_path, native_boundary):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.workflow_io import digest_file
    job, _ = make_job(tmp_path / 'source')
    xref = tmp_path / 'xref.dwg'; xref.write_bytes(b'SYNTHETIC xref identity')
    doc = _read(job / 'document.json')
    doc['intake']['dependencies'] = [{'path':str(xref),'sha256':digest_file(xref),'status':'loaded'}]
    _write(job / 'document.json', doc)
    result = review_job(job, force_full=True)
    assert result['status'] == 'ready_for_confirmation'
    xref.write_bytes(b'CHANGED xref identity')
    with no_physical_calls():
        assessment, _ = assess_reuse(job, allow_preview=True)
        assert 'source_or_reference_drift_requires_reextraction' in assessment['reasons']
        with pytest.raises(WorkflowError, match='source_or_reference_drift'):
            review_presentation(job)


def test_native_dependency_drift_has_a_reason_not_an_uncaught_generic_error(tmp_path, native_boundary, monkeypatch):
    job, _, _ = baseline(tmp_path / 'source')
    def changed(*args):
        raise WorkflowError('Synthetic base native/recipe/QA identity changed')
    monkeypatch.setattr('dwg_semantic.change_impact._native_dependencies', changed)
    with no_physical_calls():
        assessment, _ = assess_reuse(job, allow_preview=True)
        assert not assessment['eligible']
        assert 'native_dependency_drift_requires_fresh_base' in assessment['reasons']
        with pytest.raises(WorkflowError, match='native_dependency_drift_requires_fresh_base'):
            review_presentation(job)


def test_real_native_base_file_identity_drift_is_rejected(tmp_path):
    from dwg_semantic.change_impact import _native_dependencies
    from dwg_semantic.workflow_io import digest_file
    # File-identity contract only; these bytes are not a native-model QA claim.
    native = tmp_path / 'SYNTHETIC-file-identity.skp'
    native.write_bytes(b'Synthetic native dependency identity A')
    payload = {'native_base':{'path':str(native),'sha256':digest_file(native)}}
    _native_dependencies(tmp_path, payload)
    native.write_bytes(b'Synthetic native dependency identity B')
    with pytest.raises(WorkflowError, match='原生基底已變更'):
        _native_dependencies(tmp_path, payload)


def test_full_review_retains_success_but_reports_authority_write_failure_in_summary(
        tmp_path, native_boundary, monkeypatch, capsys):
    import json
    from dwg_semantic.pipeline import main
    job, _ = make_job(tmp_path / 'source')
    blocked = tmp_path / 'blocked-user-state'; blocked.write_bytes(b'Synthetic permission/location failure')
    monkeypatch.delenv('DWG_SKP_AUTHORITY_DIR')
    monkeypatch.setenv('LOCALAPPDATA', str(blocked))
    monkeypatch.setenv('XDG_STATE_HOME', str(blocked))
    with pytest.warns(RuntimeWarning, match='authority_key_create_unavailable'):
        assert main(['review', str(job), '--force-full', '--summary']) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['status'] == 'ready_for_confirmation'
    assert summary['validation_receipt']['code'] == 'authority_key_create_unavailable'
    assert 'DWG_SKP_AUTHORITY_DIR' in summary['validation_receipt']['next_action']
    persisted = _read(job / 'review.json')
    assert 'validation_receipt' not in persisted
    assert not (job / '.validation-receipts/full-review.json').exists()
    assert not (job / 'approval.json').exists()


def test_existing_receipt_write_denied_preserves_known_failure_in_cli_output(
        tmp_path, native_boundary, monkeypatch, capsys):
    import errno
    import json
    from dwg_semantic import validation_receipts as receipts
    from dwg_semantic.pipeline import main
    from dwg_semantic.presentation_review import _proof
    job, _, previous = baseline(tmp_path / 'source')
    receipt = job / '.validation-receipts/full-review.json'
    original_receipt = receipt.read_bytes()
    original_write = receipts._write
    def denied(path, value):
        if Path(path) == receipt:
            raise PermissionError(errno.EACCES, 'SYNTHETIC exact receipt write denied')
        return original_write(path, value)
    monkeypatch.setattr(receipts, '_write', denied)
    with pytest.warns(RuntimeWarning, match='receipt_record_write_unavailable'):
        assert main(['review',str(job),'--force-full','--summary']) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['status'] == 'ready_for_confirmation'
    assert summary['validation_receipt']['code'] == 'receipt_record_write_unavailable'
    assert '.validation-receipts' in summary['validation_receipt']['next_action']
    assert '寫入權限' in summary['validation_receipt']['next_action']
    current = _read(job / 'review.json')
    assert current['review_sha256'] != previous['review_sha256']
    assert receipt.read_bytes() == original_receipt
    assert receipts.validation_status(job,'full-review',_proof(job,current))['code'] == 'receipt_payload_mismatch'
    assert 'validation_receipt' not in current
    assert not (job / 'approval.json').exists()

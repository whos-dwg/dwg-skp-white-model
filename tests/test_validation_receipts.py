"""G5 private authority and actionable authentication failures; no real user state."""
import errno
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic import validation_receipts as receipts
from dwg_semantic.workflow_io import _read, _write


@pytest.fixture
def private_state(tmp_path, monkeypatch):
    monkeypatch.delenv('DWG_SKP_AUTHORITY_DIR', raising=False)
    monkeypatch.delenv('DWG_SKP_VALIDATION_AUTHORITY', raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'private-user-state'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'private-user-state'))
    return tmp_path


@pytest.mark.parametrize('operation', ['read', 'write'])
def test_prepare_summary_exposes_one_copyable_recovery_command(private_state, monkeypatch, capsys, operation):
    from dwg_semantic.workflow.pipeline import main

    authority = private_state / 'private-authority'
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(authority))
    key = authority / 'key-v1'
    if operation == 'read':
        read_bytes = Path.read_bytes

        def deny_read(path):
            if path == key:
                raise PermissionError(errno.EACCES, 'fixture denied')
            return read_bytes(path)

        monkeypatch.setattr(Path, 'read_bytes', deny_read)
    else:
        mkdir = Path.mkdir

        def deny_write(path, *args, **kwargs):
            if path == authority:
                raise PermissionError(errno.EACCES, 'fixture denied')
            return mkdir(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'mkdir', deny_write)

    assert main(['prepare-authority', '--summary']) == 2
    output = capsys.readouterr().out
    result = json.loads(output)
    expected = 'read' if operation == 'read' else 'create'
    assert result['authority']['code'] == f'authority_key_{expected}_unavailable'
    assert result['authority']['errno'] == errno.EACCES
    command = result['recovery_command']
    assert command.startswith('$env:DWG_SKP_AUTHORITY_DIR = ')
    assert command.endswith('prepare-authority --summary')
    assert command.splitlines() == [command]
    assert output.count('prepare-authority --summary') == 1


def test_default_authority_survives_temp_and_launch_directory_changes(private_state, monkeypatch):
    job = private_state / 'job'
    assert receipts.record(job, 'full-review', {'version':1})['valid']
    directory = receipts.authority_directory()
    original = (directory / 'key-v1').read_bytes()
    monkeypatch.setenv('TEMP', str(private_state / 'different-temp'))
    monkeypatch.setenv('TMP', str(private_state / 'another-temp'))
    monkeypatch.chdir(private_state)
    assert receipts.authority_directory() == directory
    assert receipts.valid(job, 'full-review', {'version':1}) is True
    assert receipts.valid(job, 'full-review', {'version':2}) is False
    assert (directory / 'key-v1').read_bytes() == original
    assert not list(job.rglob('key-v1'))


@pytest.mark.parametrize('failure,code', [
    ('record_missing','receipt_record_missing'), ('record_unreadable','receipt_record_read_unavailable'),
    ('record_invalid','receipt_record_invalid'), ('payload','receipt_payload_mismatch'),
    ('key_missing','authority_key_missing'), ('key_unreadable','authority_key_read_unavailable'),
    ('key_invalid','authority_key_invalid'), ('mac','receipt_mac_mismatch')])
def test_diagnostic_and_bool_compatibility(private_state, failure, code):
    job = private_state / 'job'
    proof = {'version':1}
    assert receipts.record(job, 'full-review', proof)['valid']
    record = job / '.validation-receipts/full-review.json'
    key = receipts.authority_directory() / 'key-v1'
    if failure == 'record_missing': record.unlink()
    if failure == 'record_invalid': record.write_text('[]')
    if failure == 'key_missing': key.unlink()
    if failure == 'key_invalid': key.write_bytes(b'invalid-test-only-key')
    if failure == 'payload': proof = {'version':2}
    if failure == 'mac':
        value = _read(record); value['mac'] = '0'*64; _write(record, value)
    original = Path.read_bytes
    original_text = Path.read_text
    def read_bytes(path):
        if failure == 'key_unreadable' and path == key:
            raise PermissionError(errno.EACCES, 'test-only denied')
        return original(path)
    def read_text(path, *args, **kwargs):
        if failure == 'record_unreadable' and path == record:
            raise PermissionError(errno.EACCES, 'test-only denied')
        return original_text(path, *args, **kwargs)
    with patch.object(Path, 'read_bytes', read_bytes), patch.object(Path, 'read_text', read_text):
        status = receipts.validation_status(job, 'full-review', proof)
        assert status['code'] == code
        assert status['next_action'] and receipts.valid(job, 'full-review', proof) is False
        if failure == 'record_unreadable':
            assert '.validation-receipts' in status['next_action'] and '讀取權限' in status['next_action']
        assert not {'key','mac','payload'} & status.keys()


def test_creation_write_failure_override_and_no_key_rotation(private_state, monkeypatch):
    blocked = private_state / 'blocked'; blocked.write_bytes(b'file blocks directory creation')
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(blocked / 'private'))
    job = private_state / 'job'
    assert receipts.record(job, 'full-review', {})['code'] == 'authority_key_create_unavailable'
    override = private_state / 'explicit-private'
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(override))
    assert receipts.record(job, 'full-review', {})['valid']
    key = override / 'key-v1'; key.write_bytes(b'malformed-preserve')
    assert receipts.record(job, 'full-review', {})['code'] == 'authority_key_invalid'
    assert key.read_bytes() == b'malformed-preserve'
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(job / 'secret'))
    assert receipts.record(job, 'full-review', {})['code'] == 'authority_inside_job_refused'
    assert not (job / 'secret').exists()
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', 'relative-path')
    assert receipts.record(job, 'full-review', {})['code'] == 'authority_location_invalid'
    monkeypatch.delenv('DWG_SKP_AUTHORITY_DIR')
    blocked_job = private_state / 'blocked-job'; blocked_job.mkdir()
    (blocked_job / '.validation-receipts').write_bytes(b'blocks receipt directory')
    assert receipts.record(blocked_job, 'full-review', {})['code'] == 'receipt_record_write_unavailable'

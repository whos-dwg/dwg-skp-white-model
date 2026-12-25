"""Frozen source tests must stop on tool/manifest failure, not silently retry."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest


def fixture(tmp):
    script=Path(__file__).resolve().parents[1]/'tools/frozen_source_observer.py'
    spec=importlib.util.spec_from_file_location('frozen_observer_test',script)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    kit=tmp/'kit';kit.mkdir();data=kit/'rule.txt';data.write_bytes(b'generic rule')
    manifest=kit/'manifest.json'
    manifest.write_text(json.dumps({'files':{'rule.txt':hashlib.sha256(data.read_bytes()).hexdigest()}}),encoding='utf-8')
    common=['--kit',str(kit),'--manifest-sha256',hashlib.sha256(manifest.read_bytes()).hexdigest(),
            '--workspace',str(tmp/'case'),'--case','anonymous']
    assert mod.main(common+['init'])==0
    return mod,common,tmp/'case',data


def test_unexpected_command_failure_ends_frozen_run(tmp_path):
    mod,args,work,_=fixture(tmp_path)
    assert mod.main(args+['activity','manual','source interpretation'])==0
    assert mod.main(args+['run','--phase','helper','--',sys.executable,'-c','raise ValueError("test failure")'])==2
    state=mod.read(work/'source-run.json')
    assert state['status']=='failed'and state['elapsed_seconds']>=0
    assert(work/'monitor-summary.json').is_file()
    with pytest.raises(ValueError,match='has ended'):
        mod.main(args+['run','--phase','retry','--',sys.executable,'-c','print(1)'])


def test_expected_missing_decisions_are_recorded_but_not_invented(tmp_path):
    mod,args,work,_=fixture(tmp_path)
    code='import sys; print(\'{"status":"blocked","blockers":["human data required"]}\'); sys.exit(2)'
    assert mod.main(args+['run','--phase','inspect','--allow-blocked','--',sys.executable,'-c',code])==0
    state=mod.read(work/'source-run.json')
    assert state['status']=='active'and state['commands'][0]['exit_code']==2
    assert state['commands'][0]['status']=='expected_missing_decisions'
    assert not list(work.glob('**/approval.json'))


def test_frozen_file_drift_ends_run_before_next_command(tmp_path):
    mod,args,work,data=fixture(tmp_path)
    data.write_bytes(b'changed rule')
    with pytest.raises(ValueError,match='Frozen artifact changed'):
        mod.main(args+['run','--phase','attempt','--',sys.executable,'-c','print(1)'])
    assert mod.read(work/'source-run.json')['status']=='failed'
    assert not(work/'commands').exists()


def test_observer_outputs_private_use_unicode_with_a_cp950_host(tmp_path,monkeypatch):
    import io
    raw=io.BytesIO()
    stream=io.TextIOWrapper(raw,encoding='cp950')
    monkeypatch.setattr(sys,'stdout',stream)
    mod,args,work,_=fixture(tmp_path)
    assert mod.main(args+['run','--phase','unicode-document','--',sys.executable,'-c',
        "print('\\ue9ba')"])==0
    stream.flush()
    assert '\ue9ba'.encode('utf-8')in raw.getvalue()
    assert mod.read(work/'source-run.json')['status']=='active'


def assert_failed_closed(mod, work):
    from dwg_semantic.run_monitor import summarize
    state = mod.read(work/'source-run.json')
    assert state['status'] == 'failed'
    assert state['activity_span'] is None
    assert state.get('pending_command') is None
    assert (work/'monitor-summary.json').is_file()
    assert summarize(work/'events')['incomplete_spans'] == []
    return state


def test_success_has_durable_output_and_inflight_identity_before_wait(tmp_path, monkeypatch):
    mod, args, work, _ = fixture(tmp_path)
    original_wait = mod.subprocess.Popen.wait
    checkpoints = []

    def observe_wait(process, *positional, **keywords):
        pending = mod.read(work/'source-run.json').get('pending_command')
        checkpoints.append(pending)
        return original_wait(process, *positional, **keywords)

    monkeypatch.setattr(mod.subprocess.Popen, 'wait', observe_wait)
    assert mod.main(args+['run', '--phase', 'success', '--', sys.executable, '-u', '-c',
                         'import sys; print("partial stdout",flush=True); print("partial stderr",file=sys.stderr,flush=True)']) == 0
    state = mod.read(work/'source-run.json')
    assert checkpoints and all(row and row.get('child_pid') for row in checkpoints)
    row = state['commands'][0]
    assert row['exit_code'] == 0 and row['status'] == 'completed'
    assert Path(row['stdout']).read_text(encoding='utf-8').strip() == 'partial stdout'
    assert Path(row['stderr']).read_text(encoding='utf-8').strip() == 'partial stderr'
    assert state.get('pending_command') is None
    assert (work/'commands'/(row['id']+'.started.json')).is_file()


def test_launch_failure_records_exit_and_never_retries(tmp_path, monkeypatch):
    mod, args, work, _ = fixture(tmp_path)
    original = mod.subprocess.Popen
    attempts = []

    def launch(*positional, **keywords):
        attempts.append(positional[0])
        return original(*positional, **keywords)

    monkeypatch.setattr(mod.subprocess, 'Popen', launch)
    assert mod.main(args+['run', '--phase', 'spawn', '--', str(tmp_path/'missing-synthetic-child.exe')]) == 2
    state = assert_failed_closed(mod, work)
    assert len(attempts) == 1
    assert state['commands'][0]['exit_code'] == 126
    assert Path(state['commands'][0]['stderr']).read_text(encoding='utf-8')


def test_precommand_guard_io_failure_closes_known_activity_without_executing(tmp_path):
    mod, args, work, data = fixture(tmp_path)
    (data.parent/'manifest.json').unlink()
    with pytest.raises(OSError):
        mod.main(args+['run', '--phase', 'never-started', '--', sys.executable, '-c',
                       'from pathlib import Path; Path("must-not-exist").write_text("unexpected")'])
    state = assert_failed_closed(mod, work)
    assert state['commands'] == []
    assert not (work/'must-not-exist').exists()
    report = mod.read(work/'monitor-summary.json')
    assert report.get('summary_available') is False
    assert report['incomplete_spans'] == []


def test_postcommand_guard_io_failure_keeps_exit_and_partial_artifacts(tmp_path, monkeypatch):
    mod, args, work, _ = fixture(tmp_path)
    original = mod.verify_kit
    calls = []

    def verify(*positional):
        calls.append(True)
        if len(calls) == 2:
            raise PermissionError('synthetic post-command guard read failure')
        return original(*positional)

    monkeypatch.setattr(mod, 'verify_kit', verify)
    try:
        result = mod.main(args+['run', '--phase', 'post-guard', '--', sys.executable, '-u', '-c',
                                'print("child finished before guard failure",flush=True)'])
    except OSError:
        result = 'unhandled_guard_error'
    assert result == 2
    state = assert_failed_closed(mod, work)
    row = state['commands'][0]
    assert row['exit_code'] == 0 and row['status'] == 'failed'
    assert 'synthetic post-command guard' in row['frozen_guard_error']
    assert 'child finished' in Path(row['stdout']).read_text(encoding='utf-8')
    assert row['finished_utc'] and row['wall_seconds'] >= 0


def test_catchable_interrupt_retains_output_exit_and_closed_spans(tmp_path, monkeypatch):
    import time
    mod, args, work, _ = fixture(tmp_path)
    original_wait = mod.subprocess.Popen.wait
    interrupted = []

    def interrupt_once(process, *positional, **keywords):
        if not interrupted:
            deadline = time.monotonic()+2
            while not (work/'child-ready').exists() and time.monotonic() < deadline:
                time.sleep(.01)
            interrupted.append(True)
            raise KeyboardInterrupt('synthetic caught interrupt')
        return original_wait(process, *positional, **keywords)

    monkeypatch.setattr(mod.subprocess.Popen, 'wait', interrupt_once)
    code = ('from pathlib import Path; import sys,time; '
            'print("before interrupt",flush=True); '
            'print("stderr before interrupt",file=sys.stderr,flush=True); '
            'Path("child-ready").write_text("ready"); time.sleep(.3)')
    try:
        result = mod.main(args+['run', '--phase', 'interrupt', '--', sys.executable, '-u', '-c', code])
    except KeyboardInterrupt:
        result = 'unhandled_interrupt'
    assert result == 130
    state = assert_failed_closed(mod, work)
    row = state['commands'][0]
    assert row['status'] == 'failed' and row['observer_exit_code'] == 130
    assert row['interruption']['type'] == 'KeyboardInterrupt'
    assert isinstance(row['exit_code'], int)
    assert 'before interrupt' in Path(row['stdout']).read_text(encoding='utf-8')
    assert 'stderr before interrupt' in Path(row['stderr']).read_text(encoding='utf-8')


def test_unfinished_external_attempt_refuses_new_execution(tmp_path):
    mod, args, work, _ = fixture(tmp_path)
    state = mod.read(work/'source-run.json')
    state['pending_command'] = {'id': 'external-attempt', 'exit_code': None,
                                'finished_utc': None, 'status': 'running'}
    mod.write(work/'source-run.json', state)
    before = (work/'source-run.json').read_bytes()
    with pytest.raises(ValueError, match='unfinished command'):
        mod.main(args+['run', '--phase', 'forbidden-retry', '--', sys.executable, '-c',
                       'from pathlib import Path; Path("must-not-exist").write_text("unexpected")'])
    assert (work/'source-run.json').read_bytes() == before
    assert not (work/'must-not-exist').exists()


def test_guard_failure_preserves_already_closed_run(tmp_path):
    mod, args, work, data = fixture(tmp_path)
    assert mod.main(args+['finish', '--status', 'failed', '--reason', 'synthetic deliberate stop']) == 0
    before = (work/'source-run.json').read_bytes()
    data.write_bytes(b'changed generic rule')
    with pytest.raises(ValueError, match='Frozen artifact changed'):
        mod.main(args+['summary'])
    assert (work/'source-run.json').read_bytes() == before


def test_guard_failure_with_foreign_case_cannot_rewrite_original_run(tmp_path):
    mod, args, work, data = fixture(tmp_path)
    before = (work/'source-run.json').read_bytes()
    data.write_bytes(b'changed generic rule')
    other = list(args)
    other[other.index('--case')+1] = 'another-case'
    with pytest.raises(ValueError, match='Frozen artifact changed'):
        mod.main(other+['summary'])
    assert (work/'source-run.json').read_bytes() == before


def test_start_checkpoint_io_error_fails_before_child_and_closes_known_spans(tmp_path, monkeypatch):
    mod, args, work, _ = fixture(tmp_path)
    original = mod.write
    def deny_checkpoint(path, value):
        if Path(path).name.endswith('.started.json'):
            raise PermissionError('synthetic intent publication failure')
        return original(path, value)
    monkeypatch.setattr(mod, 'write', deny_checkpoint)
    try:
        result = mod.main(args+['run', '--phase', 'startup-io', '--', sys.executable, '-c',
                                'from pathlib import Path; Path("must-not-exist").write_text("unexpected")'])
    except OSError:
        result = 'unhandled_checkpoint_io'
    assert result == 2
    state = assert_failed_closed(mod, work)
    assert not (work/'must-not-exist').exists()
    row = state['commands'][0]
    assert row['child_pid'] is None and row['exit_code'] is None
    assert 'synthetic intent publication' in row['execution_error']['message']


def test_final_receipt_io_error_keeps_child_result_without_retry(tmp_path, monkeypatch):
    mod, args, work, _ = fixture(tmp_path)
    original_write, original_launch = mod.write, mod.subprocess.Popen
    launches = []
    def launch(*positional, **keywords):
        launches.append(True)
        return original_launch(*positional, **keywords)
    def deny_final_receipt(path, value):
        path = Path(path)
        if path.parent == work/'commands' and path.name.count('.') == 1:
            raise PermissionError('synthetic final receipt publication failure')
        return original_write(path, value)
    monkeypatch.setattr(mod.subprocess, 'Popen', launch)
    monkeypatch.setattr(mod, 'write', deny_final_receipt)
    try:
        result = mod.main(args+['run', '--phase', 'receipt-io', '--', sys.executable, '-u', '-c',
                                'print("finished exactly once",flush=True)'])
    except OSError:
        result = 'unhandled_receipt_io'
    assert result == 2
    state = assert_failed_closed(mod, work)
    row = state['commands'][0]
    assert len(launches) == 1 and row['exit_code'] == 0
    assert row['status'] == 'failed' and 'publication failure' in row['receipt_persistence_error']
    assert Path(row['fallback_receipt']).is_file()
    assert 'exactly once' in Path(row['stdout']).read_text(encoding='utf-8')


def test_monitor_write_failure_retains_gap_and_does_not_repeat_command(tmp_path, monkeypatch):
    from dwg_semantic import run_monitor
    mod, args, work, _ = fixture(tmp_path)
    original_end, original_launch = run_monitor.end, mod.subprocess.Popen
    launches, failed_span = [], []
    def launch(*positional, **keywords):
        launches.append(True)
        return original_launch(*positional, **keywords)
    def deny_first_end(directory, identity, **keywords):
        if not failed_span:
            failed_span.append(identity)
            raise PermissionError('synthetic monitor end failure')
        return original_end(directory, identity, **keywords)
    monkeypatch.setattr(mod.subprocess, 'Popen', launch)
    monkeypatch.setattr(run_monitor, 'end', deny_first_end)
    try:
        result = mod.main(args+['run', '--phase', 'monitor-io', '--', sys.executable, '-c', 'print("once")'])
    except OSError:
        result = 'unhandled_monitor_io'
    assert result == 2
    state = mod.read(work/'source-run.json')
    assert state['status'] == 'failed' and len(launches) == 1
    row = state['commands'][0]
    assert row['exit_code'] == 0 and row['status'] == 'failed'
    assert 'synthetic monitor end' in str(row['cleanup_errors'])
    report = run_monitor.summarize(work/'events')
    assert [r['span_id'] for r in report['incomplete_spans']] == failed_span


def test_state_publication_error_keeps_previous_bytes_and_partial_temp(tmp_path, monkeypatch):
    mod, _, work, _ = fixture(tmp_path)
    path = work/'source-run.json'
    before = path.read_bytes()
    def deny_publish(*positional, **keywords):
        raise PermissionError('synthetic atomic publication failure')
    monkeypatch.setattr(mod.os, 'replace', deny_publish)
    with pytest.raises(OSError, match='atomic publication'):
        mod.write(path, {'status': 'must-not-replace-original'})
    assert path.read_bytes() == before
    assert list(work.glob('source-run.json.*.tmp'))


def test_published_intent_without_state_checkpoint_still_blocks_retry(tmp_path):
    mod, args, work, _ = fixture(tmp_path)
    (work/'commands').mkdir()
    mod.write(work/'commands'/'orphan.started.json', {'id': 'orphan', 'status': 'starting'})
    with pytest.raises(ValueError, match='unfinished command'):
        mod.main(args+['run', '--phase', 'forbidden', '--', sys.executable, '-c',
                       'from pathlib import Path; Path("must-not-exist").write_text("unexpected")'])
    assert not (work/'must-not-exist').exists()

"""Observable stream truth and result transparency, not implementation mirrors."""
import importlib.util
import io
import json
from pathlib import Path
import sys
import time

import pytest
from test_change_impact import native_boundary

spec = importlib.util.spec_from_file_location(
    'workflow_cost_probe', Path(__file__).resolve().parents[1] / 'tools/workflow_cost_probe.py')
probe_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe_module)
CostProbe = probe_module.CostProbe


def test_repeated_reads_unchanged_write_and_actual_payload_counts(tmp_path):
    from dwg_semantic.workflow_io import _read, _write
    path = tmp_path / 'sample.json'
    data = {'中文': ['same', 4]}
    _write(path, data)
    actual = path.read_bytes()
    stamp = path.stat().st_mtime_ns
    with CostProbe() as probe:
        assert _read(path) == data
        assert _read(path) == data
        assert _write(path, data) is None
    report = probe.report()
    reads = [r for r in report['files'] if r['operation'] == 'read']
    assert sum(r['binary_bytes'] for r in reads) == len(actual)
    assert sum(r['text_characters'] for r in reads) == 2 * len(actual.decode('utf-8'))
    assert sum(r['text_utf8_payload_bytes'] for r in reads) == 2 * len(actual)
    assert not [r for r in report['files'] if r['operation'] == 'write']
    assert report['functions']['json.loads']['calls'] == 2
    assert report['functions']['json.dumps']['calls'] == 1
    assert report['functions']['dwg_semantic.workflow_io._read']['calls'] == 2
    assert path.read_bytes() == actual
    assert path.stat().st_mtime_ns == stamp


def test_nested_union_counts_child_once_and_restores_all_hooks(tmp_path):
    original = (io.open, open, sys.getprofile())
    with CostProbe() as probe:
        with probe.span('outer'):
            with probe.span('inner'):
                time.sleep(.005)
                (tmp_path / 'bytes').write_bytes(b'abc')
            json.loads('{"ok": true}')
    report = probe.report()
    total_self = sum(row['self_seconds'] for row in report['functions'].values())
    total_self += sum(row['self_seconds'] for row in report['files'])
    assert report['observed_union_seconds'] == pytest.approx(total_self)
    assert report['observed_union_seconds'] == pytest.approx(
        report['functions']['outer']['inclusive_seconds'], abs=.001)
    assert report['functions']['inner']['inclusive_seconds'] >= .005
    assert report['unclosed_observation_spans'] == 0
    assert (io.open, open, sys.getprofile()) == original


def test_fdopen_streaming_and_exception_remain_real_operations(tmp_path):
    import os
    path = tmp_path / 'stream.json'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with CostProbe() as probe:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'x': [1, '中文']}, stream, ensure_ascii=False)
        with pytest.raises(FileNotFoundError):
            (tmp_path / 'missing').read_bytes()
    report = probe.report()
    writes = [r for r in report['files'] if r['operation'] == 'write']
    assert sum(r['text_utf8_payload_bytes'] for r in writes) == len(path.read_bytes())
    assert sum(r['text_characters'] for r in writes) == len(path.read_text(encoding='utf-8'))
    assert report['functions']['json.dump']['calls'] == 1
    assert sum(r['failures'] for r in report['files'] if r['operation'] == 'open') == 1
    assert json.loads(path.read_bytes()) == {'x': [1, '中文']}


def test_windows_subprocess_pipe_readers_do_not_share_profile_stack():
    import subprocess
    with CostProbe() as probe:
        result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c',
                                 'import sys; print("hello"); sys.stderr.write("diagnostic")'],
                                capture_output=True, check=True)
    assert result.stdout.strip() == b'hello'
    assert result.stderr == b'diagnostic'
    assert probe.report()['unclosed_observation_spans'] == 0


def test_light_path_buffers_count_actual_bytes_without_stream_or_profile_hooks(tmp_path):
    path = tmp_path/'light.json'
    value = {'中文': [1, 2]}
    from dwg_semantic.workflow_io import _write
    _write(path, value)
    content = path.read_bytes()
    before = path.stat().st_mtime_ns
    with probe_module.FunctionCostProbe(path_io=True) as probe:
        assert sys.getprofile() is None
        assert path.read_bytes() == content
        assert json.loads(path.read_text(encoding='utf-8')) == value
        _write(path, value)
    result = probe.report()
    reads = [r for r in result['files'] if r['path'] == str(path) and r['operation'] == 'read']
    assert sum(row['binary_bytes'] for row in reads) == 2*len(content)
    assert sum(row['text_utf8_payload_bytes'] for row in reads) == len(content)
    assert not [r for r in result['files'] if r['path'] == str(path) and r['operation'] == 'write']
    assert path.read_bytes() == content and path.stat().st_mtime_ns == before


@pytest.mark.parametrize('probe_type', [CostProbe, probe_module.FunctionCostProbe])
def test_fixed_l3_prepare_review_observation_preserves_complete_payload(tmp_path, native_boundary, probe_type):
    import shutil
    from test_opening_height_local import fixture
    from dwg_semantic.base_assembly import prepare_base_job
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.workflow_io import _read
    seed, _ = fixture(tmp_path / 'source')
    plain, observed = tmp_path/'plain', tmp_path/'observed'
    for destination in (plain, observed):
        shutil.copytree(seed, destination)
    assert prepare_base_job(plain, plain/'prepared-building-base.plan.json')['status'] == 'ready_for_review'
    assert review_job(plain, force_full=True)['status'] == 'ready_for_confirmation'
    with probe_type() as probe:
        assert prepare_base_job(observed, observed/'prepared-building-base.plan.json')['status'] == 'ready_for_review'
        assert review_job(observed, force_full=True)['status'] == 'ready_for_confirmation'
    assert _read(plain/'model.plan.json') == _read(observed/'model.plan.json')
    assert _read(plain/'prepared-building-base.plan.json') == _read(observed/'prepared-building-base.plan.json')
    report = probe.report()
    assert report['unclosed_observation_spans'] == 0
    assert report['functions']['dwg_semantic.plan_geometry.SourceIndex.__init__']['calls'] > 0
    (tmp_path/'l3-costs.json').write_text(json.dumps(report, indent=2), encoding='utf-8')

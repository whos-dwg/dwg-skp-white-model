"""Preparation never accesses data paths or overwrites an earlier attempt."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

TOOL = Path(__file__).resolve().parents[1] / 'tools/prepare_frozen_test.py'
spec = importlib.util.spec_from_file_location('prepare_subject', TOOL)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize('suffix', ['.dwg', '.DXF', '.skp'])
def test_data_path_rejected_before_filesystem_resolution(monkeypatch, suffix):
    def forbidden(*args, **kwargs):
        raise AssertionError('Data path resolution/stat must not occur')
    monkeypatch.setattr(Path, 'resolve', forbidden)
    with pytest.raises(ValueError, match='Source/model paths are forbidden'):
        module.safe_path('never-opened-original' + suffix)


def invoke(*args):
    result = subprocess.run([sys._base_executable, '-I', '-S', '-B', str(TOOL), *map(str, args)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result, json.loads(result.stderr.decode('utf-8').splitlines()[-1])


def test_existing_output_is_preserved_with_explicit_unsaved_failure(tmp_path):
    output = tmp_path / 'first-attempt'
    output.mkdir()
    sentinel = output / 'result.json'
    sentinel.write_bytes(b'original attempt evidence')
    process, compact = invoke('--output', output)
    assert process.returncode == 2
    assert sentinel.read_bytes() == b'original attempt evidence'
    assert len(list(output.iterdir())) == 1
    assert compact['persistence'].startswith('not_saved_or_partial')
    assert compact['source_run_created'] is False


def test_output_inside_kit_is_rejected_before_creation(tmp_path):
    kit = tmp_path / 'immutable-kit'
    output = kit / 'not-allowed'
    process, compact = invoke('--kit', kit, '--output', output)
    assert process.returncode == 2 and not kit.exists()
    assert 'immutable input' in compact['error']['message']


def test_argument_failure_retains_started_raw_and_result(tmp_path):
    output = tmp_path / 'attempt'
    process, compact = invoke('--output', output, '--unknown-option')
    assert process.returncode == 2
    report = json.loads((output / 'result.json').read_bytes())
    assert report['status'] == 'failed' and report['source_T0'] is None
    assert report['elapsed_seconds'] >= 0
    assert report['counts']['same_invocation_reruns'] == 0
    assert (output / 'started.json').is_file() and (output / 'stderr.bin').stat().st_size > 0
    assert compact['result_file'] == str(output.resolve() / 'result.json')


def test_prepare_frozen_test_disables_dotnet_global_tools_path_mutation(tmp_path, monkeypatch):
    kit = tmp_path / 'kit'
    kit.mkdir()
    deps = tmp_path / 'deps'
    deps.mkdir()
    engines_dir = tmp_path / 'engines'
    engines_dir.mkdir()
    autocad = engines_dir / 'accoreconsole.exe'
    dotnet = engines_dir / 'dotnet.exe'
    sketchup = engines_dir / 'SketchUpAPI.dll'
    for binary in (autocad, dotnet, sketchup):
        binary.write_bytes(b'binary')

    copied_tool = kit / 'tools/prepare_frozen_test.py'
    copied_tool.parent.mkdir(parents=True)
    copied_tool.write_bytes(TOOL.read_bytes())

    spec = importlib.util.spec_from_file_location('prepare_copied', copied_tool)
    copied = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copied)

    template = tmp_path / 'bootstrap.dwg'
    template.write_bytes(b'dwg')
    env_payload = {'bootstrap_template': str(template), 'dotnet_sdk_used': '10.0.403'}
    env_path = kit / 'public/external-environment.json'
    env_path.parent.mkdir(parents=True)
    env_bytes = json.dumps(env_payload).encode('utf-8')
    env_path.write_bytes(env_bytes)

    observer = SimpleNamespace = type('Observer', (), {'verify_kit': staticmethod(lambda *a, **k: {})})()
    engines = {'autocad_core': autocad, 'dotnet': dotnet, 'sketchup_api': sketchup}
    manifest = {'files': {}}
    output = tmp_path / 'prep-out'
    seen_envs = []

    def fake_execute(command, folder, env):
        folder.mkdir(parents=True, exist_ok=True)
        seen_envs.append((list(command), dict(env)))
        if '--worker' in command:
            worker_out = Path(command[command.index('--output') + 1])
            worker_out.mkdir(parents=True, exist_ok=True)
            (worker_out / 'result.json').write_text(json.dumps({'status': 'pass', 'actual': {}}), encoding='utf-8')
        else:
            (folder / 'stdout.bin').write_text('10.0.403 [sdk]\n', encoding='utf-8')
        return {'exit_code': 0}

    monkeypatch.setattr(copied.sys, 'addaudithook', lambda *_: None)
    monkeypatch.setattr(copied, 'checked_inputs', lambda *_: (kit, manifest, env_payload, deps, engines, observer))
    monkeypatch.setattr(copied, 'verify_environment_files', lambda env, deps_dir: {'ok': True})
    monkeypatch.setattr(copied, 'execute', fake_execute)
    monkeypatch.setattr(copied, 'sha', lambda path: 'deadbeef')
    monkeypatch.setattr(copied.os, 'environ', dict(os.environ))
    monkeypatch.setattr(sys, 'argv', [
        str(copied_tool),
        '--kit', str(kit),
        '--manifest-sha256', 'deadbeef',
        '--environment', str(env_path),
        '--environment-sha256', 'deadbeef',
        '--dependencies', str(deps),
        '--autocad-core', str(autocad),
        '--dotnet', str(dotnet),
        '--sketchup-api', str(sketchup),
        '--output', str(output),
    ])
    assert copied.main() == 0
    assert len(seen_envs) == 4
    for _, env in seen_envs:
        assert env['DOTNET_ADD_GLOBAL_TOOLS_TO_PATH'] == '0'
        assert env['DOTNET_ROOT'] == str(dotnet.parent)



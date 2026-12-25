"""Execute the production narrow observers with object substitutes, never apps."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('mode', ['normal', 'bedit', 'unknown'])
def test_readonly_cad_adapter_preserves_nonempty_selection_and_reports_unknown(tmp_path, mode):
    helper = ROOT / 'src/dwg_semantic/intake/adapters/ReadCadContext2026.ps1'
    tail = helper.read_text(encoding='utf-8').split('$captured=Get-CadReadDocument', 1)[1]
    tail = '$captured=Get-CadReadDocument' + tail
    worker = tmp_path / 'context-substitute.ps1'
    worker.write_text(r'''
param([string]$Library,[string]$SourcePath,[string]$Mode)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
. $Library
$HandlesJson='["H1","H2"]'
$doc=[pscustomobject]@{Name=[IO.Path]::GetFileName($SourcePath);FullName=$SourcePath;ActiveSpace=[int]1;
 PickfirstSelectionSet=[pscustomobject]@{Count=[int]2};FailVariable='';
 Values=@{DWGPREFIX=([IO.Path]::GetDirectoryName($SourcePath)+[IO.Path]::DirectorySeparatorChar);
 DWGNAME=[IO.Path]::GetFileName($SourcePath);DWGTITLED=[int]1;BLOCKEDITOR=[int]0;REFEDITNAME='';CMDACTIVE=[int]0}}
$doc|Add-Member ScriptMethod GetVariable {param($name)if($this.FailVariable -eq $name){throw 'unreadable native state'};return $this.Values[$name]}
$doc|Add-Member ScriptMethod HandleToObject {param($handle)return [pscustomobject]@{OwnerID=$(if($handle -eq 'H1'){11}else{12})}}
$doc|Add-Member ScriptMethod ObjectIDToObject {param($id)return [pscustomobject]@{Name=$(if($id -eq 11){'*Model_Space'}else{'SharedDefinition'})}}
$application=[pscustomobject]@{HWND=[int64]123;Version='25.1 substitute';ActiveDocument=$doc}
if($Mode -eq 'bedit'){$doc.Values.BLOCKEDITOR=[int]1}
if($Mode -eq 'unknown'){$doc.FailVariable='BLOCKEDITOR'}
$actual=& {
''' + tail + r'''
}
@{observation=($actual|ConvertFrom-Json);preserved_selection_count=$doc.PickfirstSelectionSet.Count}|ConvertTo-Json -Depth 14
''', encoding='utf-8')
    p = subprocess.run([shutil.which('pwsh'), '-NoProfile', '-File', str(worker), '-Library',
        str(helper.with_name('CadReadIdentity2026.ps1')), '-SourcePath', str(tmp_path / 'source.dwg'), '-Mode', mode],
        capture_output=True, encoding='utf-8', timeout=15)
    assert p.returncode == 0, p.stderr
    value = json.loads(p.stdout); observed = value['observation']
    assert value['preserved_selection_count'] == observed['selection_count'] == 2
    assert not observed['selection_geometry_read']
    assert observed['placements'][0]['owner_block'] == '*Model_Space'
    assert observed['placements'][1]['owner_block'] == 'SharedDefinition'
    if mode == 'unknown':
        assert 'block_editor' not in observed['context']
        assert observed['read_errors']['block_editor']['success'] is False
    else:
        assert observed['context']['block_editor'] == (mode == 'bedit')
    assert observed['context']['active_space_code'] == 1


@pytest.mark.parametrize('editing', [False, True])
def test_production_ruby_context_reads_identity_modified_binding_without_mesh(tmp_path, editing):
    install = Path(os.environ.get('DWG_AUDIT_RUBY_HOME', 'C:/Program Files/SketchUp/SketchUp 2025/SketchUp'))
    if not list(install.glob('*ruby*.dll')):
        pytest.skip('No existing isolated Ruby runtime; native environment not built for this task')
    from test_live_repair import snapshot
    state = snapshot(); state['root']['decision_context'] = {'decisions_sha256': 'synthetic-intent'}
    request = {'snapshot': state, 'plan': {}, 'mode': 'context_only', 'editing': editing}
    request_path = tmp_path / 'request.json'; request_path.write_text(json.dumps(request), encoding='utf-8')
    adapter = ROOT / 'tests/native_safety/ruby_bridge_adapter.rb'
    code = adapter.read_text(encoding='utf-8')
    injection = r'''
  elsif request['mode']=='context_only'
    root.set_attribute(DWGLiveRepair::DICTIONARY, 'decision_context', JSON.generate(snapshot['root']['decision_context']))
    leaf=Object.new
    def leaf.get_attribute(*_args); 'source-leaf'; end
    edit=request['editing']
    model.define_singleton_method(:active_path) { edit ? [leaf] : [] }
    bridge.define_singleton_method(:traverse_groups) { |*_args| raise 'No mesh allowed in context read' }
    result={'accepted'=>true,'inspection'=>bridge.send(:inspect_white_model_context),
            'health'=>bridge.send(:health), 'capabilities'=>bridge.send(:capabilities),
            'operations'=>model.operations}
'''
    code = code.replace("  elsif request['mode']=='inspect'", injection + "  elsif request['mode']=='inspect'", 1)
    script = tmp_path / 'context-adapter.rb'; script.write_text(code, encoding='utf-8')
    env = {**os.environ, 'DWG_AUDIT_RUBY_HOME': str(install),
        'DWG_AUDIT_REQUEST_FILE': str(request_path), 'PYTHONIOENCODING': 'utf-8',
        'DWG_AUDIT_BRIDGE': str(ROOT / 'skills/dwg-layered-skp/scripts/sketchup/dwg_live_repair_bridge.rb')}
    p = subprocess.run([sys.executable, '-B', str(adapter.with_name('embedded_ruby.py')), str(script)],
        env=env, capture_output=True, encoding='utf-8', errors='replace', timeout=20)
    assert p.returncode == 0, p.stdout + p.stderr
    result = json.loads(p.stdout.strip().splitlines()[-1]); assert result['accepted'], result
    inspected = result['inspection']
    assert inspected['model']['guid'] == state['model']['guid'] and inspected['model']['modified'] is True
    assert inspected['root']['decision_context'] == state['root']['decision_context']
    assert inspected['source_leaf_edit_open'] is editing and inspected['geometry_read'] is False
    assert result['operations'] == [] and inspected['entities'] == []
    assert 'inspect_white_model_context' in result['health']['supported_operations']
    assert result['health']['auth_required'] is True
    assert 'observed_at_utc' not in result['health']
    assert result['capabilities']['observed_at_utc']

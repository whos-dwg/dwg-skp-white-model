"""Six identity cases with PowerShell object substitutes; no native COM/apps."""
import json,shutil,subprocess
from pathlib import Path
from dwg_semantic import cad_model

WORKER=r'''
param([string]$Library,[string]$SourcePath,[string]$Mode)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
. $Library
$doc=[pscustomobject]@{Name=[IO.Path]::GetFileName($SourcePath);FullName=$SourcePath;
 PickfirstSelectionSet=[pscustomobject]@{Count=[int32]0};FailVariable='';
 Values=@{DWGPREFIX=([IO.Path]::GetDirectoryName($SourcePath)+[IO.Path]::DirectorySeparatorChar);DWGNAME=[IO.Path]::GetFileName($SourcePath);DWGTITLED=[int16]1}}
$doc|Add-Member ScriptMethod GetVariable {param($name)if($this.FailVariable -eq $name){throw 'fixture native identity read failure'};return $this.Values[$name]}
$app=[pscustomobject]@{HWND=[int64]123;Version='25.1 test substitute';ActiveDocument=$doc}
switch($Mode) {
 'empty_full' {$doc.FullName=''}
 'null_full' {$doc.FullName=$null}
 'missing_prefix' {$doc.FullName='';$doc.Values.DWGPREFIX=''}
 'invalid_prefix_type' {$doc.FullName='';$doc.Values.DWGPREFIX=7}
 'conflict_full' {$doc.FullName=[IO.Path]::Combine([IO.Path]::GetDirectoryName($SourcePath),'foreign.dwg')}
 'conflict_native' {$doc.FullName='';$doc.Values.DWGPREFIX=[IO.Path]::Combine([IO.Path]::GetDirectoryName($SourcePath),'other-folder')}
 'untitled' {$doc.FullName='';$doc.Values.DWGTITLED=[int16]0}
 'missing_count' {$doc.PickfirstSelectionSet.Count=$null}
 'nonzero_count' {$doc.PickfirstSelectionSet.Count=1}
 'bool_count' {$doc.PickfirstSelectionSet.Count=$false}
 'identity_error' {$doc.FailVariable='DWGNAME'}
 'missing_document' {$app.ActiveDocument=$null}
}
$observed=Get-CadReadDocument $app
try {$proof=Confirm-CadReadIdentity $observed.Context $SourcePath;$result=@{accepted=$true;proof=$proof;context=$observed.Context}}
catch {$result=@{accepted=$false;error=$_.Exception.Message;context=$observed.Context}}
$result|ConvertTo-Json -Depth 12
'''

def probe(root,mode,*,name='bound.dwg'):
    root.mkdir(parents=True,exist_ok=True)
    source=root/name;source.write_bytes(b'Identity substitute only, not native DWG')
    worker=root/'identity-substitute.ps1';worker.write_text(WORKER,encoding='utf-8')
    library=Path(cad_model.__file__).with_name('adapters')/'CadReadIdentity2026.ps1'
    command=[shutil.which('pwsh'),'-NoProfile','-File',str(worker),'-Library',str(library),'-SourcePath',str(source),'-Mode',mode]
    result=subprocess.run(command,capture_output=True,encoding='utf-8',timeout=10)
    assert result.returncode==0,result.stderr
    value=json.loads(result.stdout)
    (root/'actual-result.json').write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    return value,source

def test_saved_named_drawing1_is_valid_without_a_filename_heuristic(tmp_path):
    value,source=probe(tmp_path,'valid',name='Drawing1.dwg')
    assert value['accepted']and Path(value['proof']['actual_source_path'])==source

def test_empty_fullname_requires_and_accepts_same_document_native_named_path(tmp_path):
    for mode in ('empty_full','null_full'):
        value,source=probe(tmp_path/mode,mode)
        assert value['accepted']and value['proof']['full_name_empty']
        assert Path(value['proof']['actual_source_path'])==source

def test_empty_fullname_does_not_supply_missing_or_wrong_typed_native_prefix(tmp_path):
    for mode in ('missing_prefix','invalid_prefix_type'):
        value,_=probe(tmp_path/mode,mode)
        assert not value['accepted']and'dwgprefix'in value['error']

def test_nonempty_fullname_conflict_and_same_basename_wrong_native_path_refuse(tmp_path):
    for mode in ('conflict_full','conflict_native'):
        value,_=probe(tmp_path/mode,mode)
        assert not value['accepted']and('conflicts'in value['error']or'differs'in value['error'])

def test_untitled_and_unknown_nonzero_or_boolean_selection_count_refuse(tmp_path):
    for mode in ('untitled','missing_count','nonzero_count','bool_count'):
        value,_=probe(tmp_path/mode,mode)
        assert not value['accepted']and('DWGTITLED'in value['error']or'Pickfirst'in value['error'])

def test_identity_read_error_or_missing_active_document_is_not_repaired_from_source(tmp_path):
    for mode in ('identity_error','missing_document'):
        value,_=probe(tmp_path/mode,mode)
        assert not value['accepted']
        if mode=='identity_error':
            assert value['context']['dwgname']['success']is False and'fixture native identity read failure'in value['context']['dwgname']['error']
        else:assert value['context']['active_document_present']is False

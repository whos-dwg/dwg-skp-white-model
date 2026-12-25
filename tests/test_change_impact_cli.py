"""Formal CLI evidence using product src and an explicit native boundary substitute."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from dwg_semantic.workflow_io import _read, _write, digest_file
from test_change_impact import make_job, patch_file, physical_result

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'tests/fixtures/change_impact_cli_probe.py'


def test_formal_commands_record_actual_calls_equivalence_and_preview_versions(tmp_path):
    root = tmp_path / '固定合成 命令'
    root.mkdir()
    job, stair = make_job(root / 'source')
    env = dict(os.environ)
    env['DWG_SKP_DEPENDENCIES'] = os.pathsep.join(
        path for path in sys.path if Path(path).name == 'site-packages'
    )
    authority = root / 'authority-outside-jobs'
    authority.mkdir()
    env['DWG_SKP_AUTHORITY_DIR'] = str(authority)
    env['MPLCONFIGDIR'] = str(root / 'matplotlib-cache')
    records = []
    def cli(label, *arguments, pure=False):
        directory = root / 'commands' / label
        directory.mkdir(parents=True)
        command = [sys.executable,'-I','-S','-B','-X','utf8',str(PROBE),str(ROOT / 'src'),
                   str(directory / 'calls.json'), *map(str, arguments)]
        started = datetime.now(timezone.utc).isoformat()
        output = subprocess.run(command,cwd=directory,env={**env,'ADJ003_FORBID_PHYSICAL':'1' if pure else '0'},
                                capture_output=True,check=False)
        (directory / 'stdout.json').write_bytes(output.stdout)
        (directory / 'stderr.txt').write_bytes(output.stderr)
        record = {'command':command,'started_utc':started,'exit_code':output.returncode,
                  'finished_utc':datetime.now(timezone.utc).isoformat(),'label':label,'pure':pure}
        _write(directory / 'command.json', record)
        records.append(record)
        assert output.returncode == 0, output.stderr.decode('utf-8')
        calls = _read(directory / 'calls.json')
        assert calls['isolated'] == calls['no_site'] == 1
        assert all(Path(name).is_relative_to(ROOT / 'src') for name in calls['modules'].values())
        assert not calls['independent_calls']['native_sdk_construction']
        if pure:
            assert all(number == 0 for number in calls['independent_calls'].values())
        return json.loads(output.stdout), calls

    previous, calls = cli('00-full-baseline','review',job,'--force-full','--summary')
    assert previous['status'] == 'ready_for_confirmation'
    assert calls['independent_calls']['recognize_plan'] > 0
    assert calls['independent_calls']['prepare_slabs'] > 0
    assert calls['independent_calls']['native_preflight_boundary'] == 1
    notes_patch = patch_file(job,root / 'notes.json',['notes'],'CLI explanation version')
    stair_patch = patch_file(job,root / 'stair.json',['slabs','stair_opening_bindings',stair,'reason'],'CLI stair scope explanation')
    results = {}
    for name, file in (('notes', notes_patch), ('stair', stair_patch)):
        fast_job, full_job = root / name, root / (name + '-full')
        fast, _ = cli(name + '-fast','revise',job,'--to',fast_job,'--decisions-patch',file,'--summary',pure=True)
        full, _ = cli(name + '-full','revise',job,'--to',full_job,'--decisions-patch',file,'--force-full','--summary')
        assert fast['status'] == full['status'] == 'ready_for_confirmation'
        assert fast['change_impact']['mode'] == 'authenticated_physical_reuse'
        assert fast['review_sha256'] != previous['review_sha256']
        assert not (fast_job / 'approval.json').exists()
        assert physical_result(fast_job) == physical_result(full_job)
        results[name] = {'physical_equal':True,'fast_calls':fast['change_impact']['actual_calls'],
                         'full_calls':full['change_impact']['actual_calls']}
    notes = root / 'notes'
    physical = physical_result(notes)
    plan_before = digest_file(notes / 'model.plan.json')
    (notes / 'preview.html').write_text('<p>本輪新預覽</p>',encoding='utf-8')
    _write(notes / 'presentation-files.json',{'files':['preview.html']})
    extra, _ = cli('extra-preview','review-presentation',notes,'--summary',pure=True)
    _write(root / 'display.json',{'schema':'dwg-review-display-v1','title':'正式圖文新版本','caption':'固定合成展示'})
    display, _ = cli('official-preview','review-presentation',notes,'--display-json',root / 'display.json','--summary',pure=True)
    assert digest_file(notes / 'model.plan.json') == plan_before
    assert extra['change_impact']['actual_calls']['presentation_coordinate_draw'] == 0
    assert display['change_impact']['actual_calls']['presentation_coordinate_draw'] == 1
    assert extra['review_sha256'] != display['review_sha256']
    assert '正式圖文新版本' in (notes / 'review.md').read_text(encoding='utf-8')
    full, _ = cli('preview-full','review',notes,'--force-full','--summary')
    assert full['status'] == 'ready_for_confirmation'
    assert physical == physical_result(notes)
    query, _ = cli('impact-query','change-impact',notes,'--summary',pure=True)
    native, _ = cli('native-change-query','change-impact',notes,'--native-state-changed','--summary',pure=True)
    matrix, _ = cli('impact-matrix','change-impact-matrix',pure=True)
    assert query['reuse_eligibility']['eligible']
    assert not native['reuse_eligibility']['eligible']
    assert matrix['local_physical_paths_implemented'] is True
    assert set(matrix['implemented_local_paths']) == {'opening_height', 'source_junction', 'slab_change'}
    _write(root / 'formal-results.json',{'scope':'L2 plus fixed synthetic L3; no actual SDK/live apps/SKP',
        'commands':records,'equivalence':results,'extra_preview_calls':extra['change_impact']['actual_calls'],
        'official_preview_calls':display['change_impact']['actual_calls'],'preview_physical_equal':True,
        'native_state_query':native,'matrix':matrix})

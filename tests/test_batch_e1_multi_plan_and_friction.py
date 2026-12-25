"""Source-bound multi-action and post-assembly workflow regressions."""

import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from shapely.geometry import box

from dwg_semantic.core.primitives import encode_polygon
from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.geometry.data_contract import check_inputs
from dwg_semantic.geometry.geometry import prepare_model
from dwg_semantic.geometry.slabs.roof_inputs import check_roof_inputs
from dwg_semantic.geometry.source_accounting import final_source_accounting
from dwg_semantic.recognition.source_composites import inherited_leaf_dispositions
from dwg_semantic.recognition.source_entities import entity_key, model_entities
from dwg_semantic.recognition.plan_geometry import shape_of
from dwg_semantic.workflow.source_review import source_report
from test_batch_d3b_triage_and_batch_cli import REASON, cli, clusters
from test_candidate_decision_draft import case as candidate_case
from test_source_queries import bind_saved
from test_underside_preflight import case as underside_case


def line(key, layer, y=10):
    return {'entity_id': key, 'type': 'LINE', 'layer': layer, 'owner_block': '*Model_Space',
            'start': {'x': 0, 'y': y, 'z': 0}, 'end': {'x': 10, 'y': y, 'z': 0}}


def batch_case(tmp_path):
    job, document, decisions, classification = candidate_case(tmp_path)
    document['entities'] += [line('untyped', 'notes'), line('unclosed', 'lines'), line('door-leaf', 'marks')]
    door = {'id': 'door-geometry', 'category': 'opening', 'source_entity_ids': ['door-leaf'],
            'source_layer': 'marks', 'clearance_footprint': encode_polygon(box(0, 0, 10, 2))}
    classification['automatic_plan']['door_assemblies'] = [door]
    decisions['object_overrides'][door['id']] = {'category': 'opening', 'footprint_confirmed': True,
                                                 'height_mm': 2000, 'base_z_mm': 0}
    _write(job / 'document.json', document)
    _write(job / 'classification.json', classification)
    _write(job / 'decisions.json', decisions)
    bind_saved(job, {'groups': []}, blockers=[
        {'code': 'missing_or_invalid_category', 'entity_id': 'untyped'},
        {'code': 'unresolved_footprint', 'entity_id': 'unclosed'},
        {'code': 'opening_jambs_or_lintel_ambiguous', 'entity_id': door['id']},
        {'code': 'candidate_form_requires_semantic_review', 'candidate_id': 'form-A'},
        {'code': 'overlapping_solid_components', 'categories': ['structural_wall', 'column']},
    ])
    return job, decisions


def test_multi_plan_uses_exact_blockers_deduplicates_and_applies_once(tmp_path, capsys):
    job, before = batch_case(tmp_path)
    triage = cli(capsys, 'triage', job)['triage']
    blockers = {row['code']: row for row in clusters(_read(Path(triage)), 'blocker')}
    height = blockers['opening_jambs_or_lintel_ambiguous']
    assert height['candidate_ids'] == ['door-geometry'] and height['linked_candidate_cluster_ids']
    overlap = blockers['overlapping_solid_components']
    assert overlap['category_pairs'] == [{'categories': ['column', 'structural_wall'], 'count': 1}]
    assert 'schema material_partition' in overlap['hint']
    operations = [
        {'action': 'dispose-blockers', 'role': 'exclude', 'clusters': [
            blockers[code]['cluster_id'] for code in ('missing_or_invalid_category', 'unresolved_footprint')]},
        {'action': 'set-opening-height', 'clusters': [height['cluster_id']], 'sill_mm': 100, 'head_mm': 2200,
         'lintel_primary_source_layer': 'host-material'},
        {'action': 'set-material-partition', 'priority_categories': ['column', 'structural_wall']},
        {'action': 'mark-reference', 'clusters': [blockers['candidate_form_requires_semantic_review']['cluster_id']]},
    ]
    plan_file = tmp_path / 'decision-plan.json'
    plan = {'reason': 'User confirmed these exact source roles and ownership', 'operations': [*operations, operations[0]]}
    _write(plan_file, plan)
    exported = tmp_path / 'e1.patch.json'
    args = ('batch-decide', job, '--triage', triage, '--plan', plan_file)
    result = cli(capsys, *args, '--dry-run', '--output-patch', exported, '--summary')
    patch = _read(exported)
    assert result['target_count'] == 5
    assert len({tuple(row['path']) for row in patch['edits']}) == len(patch['edits'])
    assert _read(job / 'decisions.json') == before
    assert not (job / 'decision-edits').exists()
    plan['operations'].append({**operations[0], 'role': 'reference'})
    _write(plan_file, plan)
    assert '互相衝突' in cli(capsys, *args, '--apply', code=2)['message']
    assert _read(job / 'decisions.json') == before
    plan['operations'].pop()
    _write(plan_file, plan)
    receipt = cli(capsys, *args, '--apply', '--summary')
    audit = _read(Path(receipt['audit_file']))
    assert audit['batch_operations'] == patch['batch_operations']
    assert len(list((job / 'decision-edits').glob('*.json'))) == 1
    assert not receipt['approval_granted']
    current = _read(job / 'decisions.json')
    assert current['material_partition'] == {
        'enabled': True, 'priority_categories': ['column', 'structural_wall'], 'reason': plan['reason']}
    assert {k: v['category'] for k, v in current['object_overrides'].items()} == {
        'door-geometry': 'opening', 'form-A': 'reference', 'untyped': 'exclude', 'unclosed': 'exclude'}
    assert current['object_overrides']['door-geometry']['lintel_primary_source_layer'] == 'host-material'


def test_source_report_selectors_and_partition_require_explicit_parameters(tmp_path, capsys):
    job, _ = batch_case(tmp_path)
    report = source_report(job, tmp_path / 'source')
    plan = tmp_path / 'plan.json'
    _write(plan, [{'action': 'mark-reference', 'selector': {'candidate_ids': ['form-A']}},
                  {'action': 'set-opening-height', 'family': 'opening', 'head_mm': 2000, 'sill_mm': 100}])
    result = cli(capsys, 'batch-decide', job, '--from-report', report['report'], '--plan', plan, '--dry-run')
    assert result['target_ids'] == ['door-geometry', 'form-A']
    args = ('batch-decide', job, '--action', 'set-material-partition', '--dry-run', '--priority-categories')
    cli(capsys, *args, 'column', code=2)
    cli(capsys, *args, 'column', 'column', *REASON, code=2)
    assert cli(capsys, *args, 'column', *REASON)['target_count'] == 1


def test_unresolved_opening_blocker_accepts_role_with_lintel_layer(tmp_path, capsys):
    job, decisions = batch_case(tmp_path)
    decisions['object_overrides'].clear()
    _write(job / 'decisions.json', decisions)
    bind_saved(job, {'groups': []}, blockers=[{'code': 'opening_source_role_unresolved',
                                              'candidate_id': 'door-geometry', 'source_entity_ids': ['door-leaf']}])
    path = Path(cli(capsys, 'triage', job)['triage'])
    blocker, = clusters(_read(path), 'blocker')
    assert blocker['linked_candidate_cluster_ids']
    cli(capsys, 'batch-decide', job, '--triage', path, '--cluster', blocker['cluster_id'],
        '--action', 'set-role', '--role', 'opening', '--base-z-mm', 0, '--height-mm', 2200,
        '--lintel-primary-source-layer', 'bound-host-layer', '--apply', *REASON)
    assert _read(job / 'decisions.json')['object_overrides']['door-geometry']['lintel_primary_source_layer'] == 'bound-host-layer'


@pytest.mark.parametrize('artifact', ['review.json', 'model.plan.json', '.blocked-diagnostics'])
def test_direct_underside_uses_existing_gaps_and_actual_roof_cells(tmp_path, capsys, monkeypatch, artifact):
    from dwg_semantic.workflow import triage

    job, document, decisions = underside_case(tmp_path)
    checked, packet = check_roof_inputs(document, {}, decisions, required=True)
    assert not checked['issues']
    groups = packet['payload']['groups']
    gap = encode_polygon(box(900, 0, 1800, 175))
    original = {'id': 'assembled-lintel', 'category': 'lintel', 'source_entity_ids': ['material:a']}
    payload = {'groups': groups, 'wall_under_roof_audit': {
        'original_groups': [original], 'changes': [{'original_component_id': original['id'],
            'cap_regions': [{'coverage': 'uncovered', 'footprint': gap}]}]}}
    bind_saved(job, payload, blockers=[{'code': 'fixed_standard_underside_coverage_required',
                                        'component_id': original['id']}])
    (job / '.blocked-diagnostics').mkdir()

    def no_reassembly(*args, **kwargs):
        pytest.fail('Existing review projection must not build diagnostic geometry')

    monkeypatch.setattr('dwg_semantic.geometry.underside_preflight.report_diagnostics', no_reassembly)
    patch = tmp_path / 'projection.json'
    args = ('underside-project', job, '--from-review', job / artifact, '--group-ids', original['id'],
            '--target-slab-system', 'upper', *REASON)
    cli(capsys, *args, '--output-patch', patch)
    projection, = _read(patch)['edits'][-1]['value']
    assert shape_of(projection['footprint']).equals(shape_of(gap))
    assert projection['cap_z_mm'] == 3237 and projection['roof_component_ids'][0]['kind'] == 'region'
    context = triage.load_report_context(job)
    assert triage.locate_underside(context)[0] == job / 'review.json'
    decisions['notes'] = 'A different draft'
    _write(job / 'decisions.json', decisions)
    cli(capsys, *args, '--dry-run', code=2)


def test_only_exclusive_disposed_leaves_inherit_and_orphans_still_block(tmp_path):
    _, document, decisions, _ = candidate_case(tmp_path)
    dispositions = {f'door-{i}': 'reference' for i in range(54)} | {'excluded': 'exclude'}
    leaves = [*dispositions, 'shared', 'standalone', 'explicit']
    document['entities'] = [line(key, 'opening-marks', i) for i, key in enumerate(leaves)]
    parent = {'id': 'door-parent', 'category': 'opening', 'source_entity_ids': [*list(dispositions)[:-1],
                'shared', 'explicit']}
    other = {'id': 'active-parent', 'category': 'opening', 'source_entity_ids': ['shared'],
             'clearance_footprint': encode_polygon(box(0, 0, 10, 2))}
    classification = {'automatic_plan': {'door_assemblies': [parent, other], 'facade_systems': [{
        'id': 'alternative', 'instance_path': 'alternate/one', 'sections': [], 'source_entity_ids': ['excluded'],
        'unresolved_faces': [{'id': 'excluded-parent', 'category': 'curtain_accessory',
                                                  'source_entity_ids': ['excluded']}]}]}}
    decisions.update(layer_mapping={'opening-marks': {'category': 'opening'}}, source_dispositions={},
                     object_overrides={key: {'category': role, 'reason': 'Reviewed exact role'} for key, role in (
                         ('door-parent', 'reference'), ('excluded-parent', 'exclude'), ('explicit', 'opening'))})
    checked = check_inputs(document, decisions, classification)
    pending = {key for row in checked['issues'] if row['code'] == 'height_requires_decision'
               for key in row.get('source_entity_ids', [row.get('candidate_id')])}
    assert pending == {'shared', 'standalone', 'explicit'}
    payload = prepare_model(document, classification, decisions)
    assert not set(dispositions) & {row.get('entity_id') for row in payload['blockers'] if isinstance(row, dict)}
    assert {'standalone', 'explicit'} <= {row.get('entity_id') for row in payload['blockers'] if isinstance(row, dict)}
    accounting = final_source_accounting(document, payload, decisions, classification)
    actual = {row['source_entity_id']: row['status'] for row in accounting['records']}
    assert all(actual[key] == 'reference' for key in dispositions if key != 'excluded')
    assert actual['excluded'] == 'excluded'
    assert all(actual[key] == 'pending' for key in ('standalone', 'shared', 'explicit'))


@pytest.mark.parametrize('issue,identities', [
    ({'code': 'opening_jambs_or_lintel_ambiguous', 'entity_id': 'form-A'}, {'form-A'}),
    ({'code': 'overlapping_solid_components', 'component_ids': ['solid-a', 'solid-b']}, {'solid-a', 'solid-b'}),
])
def test_first_issue_map_locates_named_geometry(tmp_path, issue, identities, monkeypatch):
    job, document, _, _ = candidate_case(tmp_path)
    document['entities'].append(line('far-away', 'other-layer', 80000))
    _write(job / 'document.json', document)
    groups = [{'id': key, 'category': 'column', 'base_z_mm': 0, 'height_mm': 3000,
               'source_entity_ids': ['material:a'], **encode_polygon(box(x, 0, x + 40, 50))}
              for x, key in enumerate(('solid-a', 'solid-b'))]
    bind_saved(job, {'groups': groups}, blockers=[issue])
    monkeypatch.setattr('dwg_semantic.recognition.source_map.png_map', lambda *args: None)
    output = tmp_path / 'map'
    source_report(job, output, issue_indices=[0], evidence_map=True)
    meta = _read(output / 'evidence-map.json')
    assert meta['status'] == 'ready'
    assert identities <= {row['id'] for row in meta['entries']}
    assert meta['bounds_mm'][3] < 4000


def test_sandbox_fallback_temp_and_reader_cache(tmp_path, monkeypatch, capsys):
    from dwg_semantic.core import workflow_io
    from dwg_semantic.intake import cad_environment, cad_reader

    job, _ = batch_case(tmp_path)
    monkeypatch.delenv('DWG_SKP_TMP_DIR', raising=False)
    if os.name == 'nt':
        def denied_temp():
            raise PermissionError('OS temp denied')

        monkeypatch.setattr(workflow_io.tempfile, 'gettempdir', denied_temp)
    else:
        create = workflow_io.tempfile.TemporaryDirectory

        def denied_temp(*args, dir=None, **kwargs):
            if dir is None:
                raise PermissionError('OS temp denied')
            return create(*args, dir=dir, **kwargs)

        monkeypatch.setattr(workflow_io.tempfile, 'TemporaryDirectory', denied_temp)
    assert cli(capsys, 'triage', job, '--summary')['status'] == 'triage_ready'
    assert (job / '.tmp').is_dir() and not list((job / '.tmp').iterdir())

    core = tmp_path / 'accoreconsole.exe'
    for name in ('accoremgd.dll', 'acdbmgd.dll', 'acmgd.dll'):
        (tmp_path / name).write_bytes(b'reference')
    denied = tmp_path / 'appdata'
    denied.mkdir()
    tempfile_open = cad_reader.tempfile.TemporaryFile

    def deny_appdata(*args, dir, **kwargs):
        if dir == denied:
            raise PermissionError('AppData write denied')
        return tempfile_open(*args, dir=dir, **kwargs)

    cache = job / '.reader-cache'
    for name in ('DWG_SKP_READER_CACHE', 'NUGET_PACKAGES', 'NUGET_SCRATCH', 'NUGET_HTTP_CACHE_PATH', 'DOTNET_CLI_HOME'):
        monkeypatch.delenv(name, raising=False)
    explicit = tmp_path / 'existing-packages'
    monkeypatch.setenv('NUGET_PACKAGES', str(explicit))
    monkeypatch.setattr(cad_reader, '_reader_cache_directory', lambda directory: denied)
    monkeypatch.setattr(cad_reader.tempfile, 'TemporaryFile', deny_appdata)
    monkeypatch.setattr(cad_environment, '_find_autocad', lambda: core)
    monkeypatch.setattr(cad_reader.shutil, 'which', lambda _: str(tmp_path / 'dotnet'))
    monkeypatch.setattr(cad_reader, '_reader_sdk', lambda *args: ('net8.0-windows', '8.0.100'))

    def compile_reader(command, *, directory, env, **kwargs):
        assert env['NUGET_PACKAGES'] == str(explicit)
        for name in ('NUGET_SCRATCH', 'NUGET_HTTP_CACHE_PATH', 'DOTNET_CLI_HOME', 'TEMP'):
            assert Path(env[name]).parent == cache and Path(env[name]).is_dir()
        name = re.search(r'<AssemblyName>(.*?)</AssemblyName>', Path(command[2]).read_text()).group(1)
        output = directory / 'bin/Release/net8.0-windows' / (name + '.dll')
        output.parent.mkdir(parents=True)
        output.write_bytes(b'fixture compiler output')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cad_environment, '_run', compile_reader)
    observed = {}
    assert cache in cad_reader.build_reader(fallback_directory=cache, observation=observed).parents
    assert observed['reader_cache_fallback']
    monkeypatch.setenv('DWG_SKP_READER_CACHE', str(denied))
    with pytest.raises(PermissionError, match='AppData'):
        cad_reader.build_reader(fallback_directory=cache)


def test_inspect_fresh_job_guard_ignores_unrelated_scratch(tmp_path, monkeypatch):
    from dwg_semantic.core.issues import WorkflowError
    from dwg_semantic.intake import intake
    from dwg_semantic.workflow.pipeline import inspect_source

    job = tmp_path / 'new-job'
    (job / '.tmp').mkdir(parents=True)
    (job / 'operator-notes.txt').write_text('Unrelated notes', encoding='utf-8')
    calls = []

    def extract(source, **kwargs):
        calls.append(kwargs['output_dir'])
        raise OSError('fixture reached extraction')

    monkeypatch.setattr(intake, 'extract_document', extract)
    with pytest.raises(OSError, match='reached extraction'):
        inspect_source(tmp_path / 'source.dwg', job)
    assert calls == [job / 'extract']
    _write(job / 'decisions.json', {})
    with pytest.raises(WorkflowError, match=r'decisions\.json'):
        inspect_source(tmp_path / 'source.dwg', job)
    assert calls == [job / 'extract']

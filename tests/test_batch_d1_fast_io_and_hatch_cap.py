import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, source_plane
from dwg_semantic.core.workflow_io import _read, _write, _write_compact
from dwg_semantic.core.workflow_observation import record_work, workflow_scope
from dwg_semantic.geometry.source_report_reuse import load_report_sources
from dwg_semantic.intake import cad_environment, cad_reader
from dwg_semantic.intake.intake import extract_document
from dwg_semantic.recognition.plan_geometry import SourceIndex, active_plan_ids, hatch_profiles
from dwg_semantic.workflow.pipeline import main
from dwg_semantic.workflow.source_review import source_report
from test_shared_job_workflow import source_report_fixture


@pytest.mark.integration
def test_hatch_adapter_compiles_offline(tmp_path_factory, monkeypatch):
    if cad_environment._find_autocad() is None or not cad_reader.probe_dotnet_sdk(cad_environment._find_autocad())['available']:
        pytest.skip('AutoCAD managed references and offline .NET SDK are required')
    scratch = tmp_path_factory.mktemp('cad')
    for name, child in (('NUGET_SCRATCH', 's'), ('NUGET_PACKAGES', 'p'), ('NUGET_HTTP_CACHE_PATH', 'h'),
                        ('DOTNET_CLI_HOME', 'd')):
        directory = scratch / child
        directory.mkdir()
        monkeypatch.setenv(name, str(directory))
    monkeypatch.setenv('DOTNET_ADD_GLOBAL_TOOLS_TO_PATH', '0')
    reader = cad_reader.build_reader(scratch / 'r')
    assert reader.is_file()


def test_native_hatch_cap_checks_flags_before_loading_curves():
    adapter = Path(cad_reader.__file__).with_name('adapters') / 'AutoCadExtract.cs'
    code = adapter.read_text(encoding='utf-8')
    assert 'const int MaxHatchLoops = 256;' in code
    assert 'DWG_LAYERED_MAX_HATCH_LOOPS' in code and 'limit > 0' in code
    hatch = code.split('case Hatch hatch:', 1)[1].split('default:', 1)[0]
    assert 'loopCount > maxHatchLoops' in hatch
    assert 'attemptedLoops < maxHatchLoops' in hatch
    assert 'HatchLoopTypes.External | HatchLoopTypes.Outermost' in hatch
    assert hatch.index('(loopType & outerFlags) == 0') < hatch.index('hatch.GetLoopAt(hi)')
    assert hatch.count('warnings.Add("hatch_boundary_truncated ') == 1
    assert hatch.count('warnings.Add("hatch_boundary_curve_type_unavailable ') == 1
    assert 'unsupportedLoops + " loops"' in hatch


def test_capped_hatch_keeps_native_extents_and_provenance(tmp_path):
    loop = {'loop_index': 3, 'loop_type': 'External', 'supported': True, 'closed': True,
            'vertices_world': [[0, 0, 50], [8, 0, 50], [8, 8, 50], [0, 8, 50]]}
    normal = {'type': 'HATCH', 'handle': 'A', 'layer': 'COLUMN', 'pattern_name': 'SOLID',
              'solid_fill': True, 'boundary_loops': [loop]}
    capped = {**normal, 'handle': 'B', 'layer': '0', 'pattern_name': 'ANGLE', 'solid_fill': False,
              'boundary_truncated': True, 'loop_count': 123840, 'extracted_loop_count': 0,
              'boundary_loops': [],
              'world_extents': {'min': {'x': -10, 'y': -20, 'z': 50}, 'max': {'x': 20, 'y': 25, 'z': 50}}}
    source = tmp_path / 'native-sample.json'
    _write(source, {'units': 'mm', 'entities': [normal, capped]})
    directory = tmp_path / 'extract'
    doc = extract_document(source, output_dir=directory)
    normalized = directory / 'normalized.json'
    assert _read(normalized) == doc
    assert len(normalized.read_bytes().splitlines()) == 1
    column, hatch = doc['entities']
    assert column['boundary_loops'][0]['vertices_world'][2] == {'x': 8.0, 'y': 8.0, 'z': 50.0}
    profiles, failures = hatch_profiles(column)
    assert len(profiles) == 1 and not failures
    assert hatch['world_extents'] == capped['world_extents']
    assert hatch['entity_id'].endswith(':B')
    classification = {'audits': {'plan_domains': [{'bbox': {'min': {'x': -12, 'y': -22},
                                                            'max': {'x': -8, 'y': -18}}}]}}
    assert hatch['entity_id'] in active_plan_ids(SourceIndex(doc), classification)
    assert source_plane(hatch)['plane_z_mm'] == 50
    for retained in ([], column['boundary_loops']):
        partial = {**hatch, 'boundary_loops': retained, 'extracted_loop_count': len(retained)}
        profiles, failures = hatch_profiles(partial)
        assert profiles == []
        assert failures == [{'reason': 'native_hatch_boundary_truncated',
                             'loop_count': 123840, 'extracted_loop_count': len(retained)}]


def test_compact_json_preserves_bytes_and_timestamp_on_rewrite(tmp_path):
    compact, pretty = tmp_path / 'compact.json', tmp_path / 'pretty.json'
    payload = {'entities': [{'handle': str(i), 'layer': '柱', 'vertices': [[1.25, 2, 3]]}
                            for i in range(1000)]}
    _write_compact(compact, payload)
    _write(pretty, payload)
    assert _read(compact) == _read(pretty) == payload
    assert len(compact.read_bytes().splitlines()) == 1
    assert compact.stat().st_size < pretty.stat().st_size / 2
    before = compact.stat().st_mtime_ns
    _write_compact(compact, payload)
    assert compact.stat().st_mtime_ns == before


def test_source_report_reference_filter_and_cli_embedding(tmp_path):
    job, _ = source_report_fixture(tmp_path / 'fixture')
    document = _read(job / 'document.json')
    document['entities'][0]['text'] = '柱標註'
    document['entities'][0]['extra_native_evidence'] = 'x' * 10000
    document['entities'][1]['extra_native_evidence'] = 'y' * 10000
    _write(job / 'document.json', document)

    ref_dir = tmp_path / 'referenced'
    source_report(job, ref_dir)
    ref_path = ref_dir / 'sources.json'
    ref = _read(ref_path)
    assert ref['schema'] == 'dwg-source-ref-v1'
    assert ref['mode'] == 'job_document_ref'
    assert ref['document'] == 'document.json'
    assert ref['document_sha256'] == digest_file(job / 'document.json')
    assert ref['source_count'] == len(document['entities'])
    assert ref['annotations'] == [document['entities'][0]]
    assert ref['dependency_sources'] == []
    assert 'sources' not in ref
    assert load_report_sources(ref_dir) == document['entities']
    assert load_report_sources(ref_dir, job_dir=job) == document['entities']

    filtered = tmp_path / 'filtered'
    source_report(job, filtered, source_ids=['source:beta'])
    assert load_report_sources(filtered) == [document['entities'][1]]
    assert 'sources' in _read(filtered / 'sources.json')

    embedded = tmp_path / 'embedded'
    assert main(['source-report', str(job), '--output', str(embedded), '--include-sources']) == 0
    assert load_report_sources(embedded) == document['entities']
    assert ref_path.stat().st_size < (embedded / 'sources.json').stat().st_size
    assert len((embedded / 'sources.json').read_bytes().splitlines()) == 1
    assert source_report(job, tmp_path / 'reused', from_report=ref_dir)['analysis_reused']

    _write(job / 'document.json', {**document, 'changed': True})
    with pytest.raises(WorkflowError, match='SHA-256'):
        load_report_sources(ref_dir)
    assert load_report_sources(embedded) == document['entities']


def test_performance_summary_preserves_counts_and_opt_in_details(tmp_path, monkeypatch):
    @workflow_scope('initial', 'prepare_base')
    def calculate(job):
        for i in range(7413):
            record_work('geometry' if i < 7000 else 'height', i)

    monkeypatch.delenv('DWG_SKP_DETAILED_PERF', raising=False)
    calculate(tmp_path)
    path, = (tmp_path / 'performance').glob('*.json')
    summary = json.loads(path.read_bytes())
    assert summary['component_calculation_counts'] == {'geometry': 7000, 'height': 413}
    assert 'component_calculations' not in summary
    assert len(path.read_bytes().splitlines()) < 100

    monkeypatch.setenv('DWG_SKP_DETAILED_PERF', '1')
    calculate(tmp_path)
    detail_path, = set((tmp_path / 'performance').glob('*.json')) - {path}
    detail = _read(detail_path)
    assert detail['component_calculation_counts'] == summary['component_calculation_counts']
    assert len(detail['component_calculations']) == 7413


@pytest.mark.parametrize('failure', ['missing', 'denied'])
def test_reader_falls_back_when_default_has_no_readable_prebuilt(tmp_path, monkeypatch, failure):
    shared = tmp_path / 'default-cache'
    local = tmp_path / 'job/extract/.reader-cache'
    monkeypatch.delenv('DWG_SKP_READER_CACHE', raising=False)
    cache_directory = cad_reader._reader_cache_directory
    monkeypatch.setattr(cad_reader, '_reader_cache_directory',
                        lambda directory: shared if directory is None and 'DWG_SKP_READER_CACHE' not in cad_reader.os.environ
                        else cache_directory(directory))
    core = tmp_path / 'accoreconsole.exe'
    for name in ('accoremgd.dll', 'acdbmgd.dll', 'acmgd.dll'):
        (tmp_path / name).write_bytes(name.encode())
    monkeypatch.setattr(cad_environment, '_find_autocad', lambda: core)
    monkeypatch.setattr(cad_reader.shutil, 'which', lambda _: str(tmp_path / 'dotnet'))
    target = 'net10.0-windows'
    monkeypatch.setattr(cad_reader, '_reader_sdk', lambda *args: (target, '10.0.100'))

    def compile_reader(command, *, directory, **kwargs):
        name = 'WholeCadReader_' + directory.name.removeprefix('cad-reader-')
        assembly = directory / 'bin' / 'Release' / target / (name + '.dll')
        assembly.parent.mkdir(parents=True)
        assembly.write_bytes(b'compiled fixture')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cad_environment, '_run', compile_reader)
    if failure == 'denied':
        read_text = Path.read_text

        def deny_receipt(path, *args, **kwargs):
            if shared in path.parents:
                raise PermissionError('default receipt read denied')
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'read_text', deny_receipt)
    stats = {}
    assembly = cad_reader.build_reader(fallback_directory=local, observation=stats)
    assert local in assembly.parents and assembly.is_file()
    assert stats['reader_cache_fallback'] is True
    assert ('denied' in stats['reader_cache_fallback_reason']) == (failure == 'denied')
    assert not shared.exists()
    assert cad_reader.build_reader(fallback_directory=local) == assembly
    if failure == 'denied':
        with pytest.raises(PermissionError):
            cad_reader.build_reader(shared, fallback_directory=local)
        monkeypatch.setenv('DWG_SKP_READER_CACHE', str(shared))
        with pytest.raises(PermissionError):
            cad_reader.build_reader(fallback_directory=local)

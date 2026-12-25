import json
import os
from pathlib import Path
from time import perf_counter

import pytest
from shapely import set_precision, snap, wkt
from shapely.geometry import LineString, MultiLineString, MultiPoint, box
from shapely.ops import unary_union

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.workflow_io import _write_compact, compact_json_bytes
from dwg_semantic.recognition.job_snapshot import JobSnapshot
from dwg_semantic.recognition.plan_geometry import SourceIndex, _linework_displacement, node_linework
from dwg_semantic.recognition.source_map import render_source_map
from dwg_semantic.recognition.rules import default_rules_path
from dwg_semantic.workflow.source_review import source_report
from dwg_semantic.workflow.triage import triage_job


def line(identity, start, end, layer='Drawn'):
    return {'entity_id': identity, 'handle': identity, 'type': 'LINE', 'layer': layer,
            'owner_block': '*Model_Space', 'start': {'x': start[0], 'y': start[1]},
            'end': {'x': end[0], 'y': end[1]}}


def test_evidence_map_retains_selection_and_exact_viewport_clip(tmp_path, monkeypatch):
    axes = pytest.importorskip('matplotlib.axes')
    image = pytest.importorskip('PIL.Image')

    def individual_plot(*args, **kwargs):
        pytest.fail('Evidence lines must use collections')

    monkeypatch.setattr(axes.Axes, 'plot', individual_plot)
    index = SourceIndex({'entities': [line('crossing', (-5, 4), (15, 4)),
                                      line('outside', (14, 1), (15, 3)),
                                      line('context', (2, -1), (2, 2), 'Other')]})
    selected = {'direct_source_ids': ['crossing', 'outside']}
    candidates = [{'id': 'room', 'footprint': {'outer': [[1, 1], [8, 1], [8, 8], [1, 8]],
                                              'holes': [[[3, 3], [5, 3], [5, 5], [3, 5]]]}}]
    result = render_source_map(tmp_path, index, selected, candidates, None, {'state': 'unverified'},
                               [], [], [], bounds=[0, 0, 10, 10], source_sha256='source-sha',
                               input_file_hashes={'document.json': 'document-sha'})
    metadata = json.loads(Path(result['files']['metadata']).read_bytes())
    assert metadata['bounds_mm'] == [0, 0, 10, 10]
    assert metadata['automatic_local_crop'] is False
    assert metadata['source_focus_ids'] == ['crossing', 'outside']
    assert metadata['source_sha256'] == 'source-sha'
    assert metadata['input_file_hashes'] == {'document.json': 'document-sha'}
    assert metadata['counts'] == {'context': 1, 'source': 1, 'candidate': 1}
    entries = metadata['entries']
    assert [(entry['kind'], entry['id'], entry['geometry_wkt']) for entry in entries[:2]] == [
        ('context', 'context', 'LINESTRING (2 0, 2 2)'),
        ('source', 'crossing', 'LINESTRING (0 4, 10 4)'),
    ]
    assert entries[2]['evidence'] == {'artifact': 'candidates', 'pointer': '/candidates/0'}
    assert len(wkt.loads(entries[2]['geometry_wkt']).interiors) == 1
    assert all(box(0, 0, 10, 10).covers(wkt.loads(entry['geometry_wkt'])) for entry in entries)
    assert metadata['png_status'] == 'ready'
    with image.open(result['files']['png']) as png:
        assert png.format == 'PNG' and png.size == (1650, 1012)
        png.verify()


@pytest.mark.parametrize('change_size', [False, True])
def test_job_snapshot_handoff_is_owned_and_rejects_disk_drift(tmp_path, monkeypatch, change_size):
    path = tmp_path / 'document.json'
    snapshot = JobSnapshot(tmp_path)
    value = {'entities': [{'layer': 'Before'}]}
    snapshot.write_compact(path.name, value)
    original_read = Path.read_bytes
    reads = []

    def counted_read(file):
        reads.append(file)
        return original_read(file)

    monkeypatch.setattr(Path, 'read_bytes', counted_read)
    received = snapshot.take(path)
    assert received is value and not reads
    received['entities'][0]['layer'] = 'Caller edit'
    assert snapshot.take(path) == {'entities': [{'layer': 'Before'}]}
    assert reads == [path]
    snapshot.read(path)
    original = path.stat()
    path.write_bytes(compact_json_bytes({'entities': [{'layer': 'Longer layer' if change_size else 'Change'}]}))
    if change_size:
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    else:
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))
        assert path.stat().st_size == original.st_size
    with pytest.raises(WorkflowError, match='已變更'):
        snapshot.take(path)
    assert JobSnapshot(tmp_path).take(path)['entities'][0]['layer'] in {'Longer layer', 'Change'}


def test_indexed_displacement_matches_discrete_geos_metric():
    raw = MultiLineString([[(i * 2, 0), (i * 2 + 1, 1)] for i in range(600)])
    snapped = MultiLineString([[(i * 2, .005), (i * 2 + 1, 1.005)] for i in range(600)])
    assert _linework_displacement(raw, snapped) == pytest.approx(raw.hausdorff_distance(snapped), abs=1e-12)


def test_local_snap_retains_tolerance_chains_and_shared_endpoint_nodes():
    lines = [LineString([(i * 5, .006), (i * 5 + 4, .006)]) for i in range(750)]
    lines.extend(LineString([(x, y), (x, 1)]) for x, y in [(0, .02), (0, .03), (2, 0), (2, .019)])
    precision = .01
    targets = sorted({(round(x / precision) * precision, round(y / precision) * precision)
                      for line in lines for x, y in line.coords})
    reference = snap(MultiLineString(lines), MultiPoint(targets), precision * 1.01)
    reference = unary_union(set_precision(unary_union(reference), precision))
    assert node_linework(lines, precision).wkb == reference.wkb


def _large_job(job, count):
    job.mkdir()
    source = job / 'source.dwg'
    source.write_bytes(b'synthetic source identity')
    sha = digest_file(source)
    entities = [line(f'leaf-{i}', (i, 1), (i, 2)) for i in range(count)]
    _write_compact(job / 'document.json', {'entities': entities, 'intake': {
        'source_path': str(source), 'source_sha256': sha, 'units': 'mm'}})
    (job / 'rules.json').write_bytes(default_rules_path().read_bytes())
    _write_compact(job / 'classification.json', {'components': {}, 'automatic_plan': {}})
    _write_compact(job / 'decisions.json', {'source_sha256': sha})
    _write_compact(job / 'review.json', {'status': 'blocked', 'preflight_only': True,
        'blockers': [{'code': 'missing_or_invalid_category', 'field': 'test', 'source_entity_id': row['entity_id']}
                     for row in entities]})


def test_large_triage_and_evidence_map_scale(tmp_path):
    pytest.importorskip('matplotlib')
    timings = []
    for count in (4_000, 12_000):
        job = tmp_path / f'job-{count}'
        _large_job(job, count)
        start = perf_counter()
        triage = triage_job(job, output=job / 'triage')
        triage_seconds = perf_counter() - start
        data = json.loads((job / 'triage/triage.json').read_bytes())
        assert data['blocker_count'] == count
        assert len(data['clusters'][0]['disposition_target_ids']) == count
        assert data['approval_granted'] is False
        start = perf_counter()
        result = source_report(job, job / 'map', layers=['Drawn'], from_report=triage['source_report'],
                               evidence_map=True, map_bounds=[-.5, .5, count / 2 - .5, 2.5])
        map_seconds = perf_counter() - start
        assert result['selected_source_count'] == count
        assert result['evidence_map']['counts'] == {'source': count // 2}
        assert result['evidence_map']['png_status'] == 'ready'
        timings.append((triage_seconds, map_seconds))
    # Allow scheduler/CI jitter while guarding repeated per-blocker scans.
    for smaller, larger in zip(*timings):
        assert larger < 6 * smaller + .5, timings

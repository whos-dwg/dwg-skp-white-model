"""Strong content boundaries, preserved external edits and real no-write output."""
from copy import deepcopy
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic import pipeline, presentation_review, publication, review_cache
from dwg_semantic.workflow_io import WorkflowError, _read, _write
from test_change_impact import native_boundary, no_physical_calls, patch_file
from test_prepared_opening_height_local import prepared_baseline


def replace_same_stamp(path, content):
    before = path.stat()
    assert len(content) == len(path.read_bytes())
    path.write_bytes(content)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.parametrize('kind', ['source', 'xref', 'input', 'deleted', 'added', 'runtime', 'kernel'])
def test_rebind_strong_boundary_rejects_content_roster_and_identity_drift(tmp_path, native_boundary, monkeypatch, kind):
    job, _, _ = prepared_baseline(tmp_path/'source')
    document = _read(job/'document.json')
    review_before = (job/'review.json').read_bytes()
    receipt = job/'.validation-receipts/full-review.json'
    receipt_before = receipt.read_bytes()
    changed = []
    state = {'changed': False}
    runtime = review_cache.runtime_fingerprint
    if kind == 'runtime':
        monkeypatch.setattr(review_cache, 'runtime_fingerprint', lambda: 'changed-runtime' if state['changed'] else runtime())
    if kind == 'kernel':
        previous_kernel = deepcopy(_read(job/'review.json')['reuse_binding']['native_kernel'])
        monkeypatch.setattr('dwg_semantic.change_impact.native_identity', lambda:
                            {'available': True, 'library_sha256': 'changed-kernel'} if state['changed'] else deepcopy(previous_kernel))
    render = pipeline.render_review
    def drift(*args, **kwargs):
        result = render(*args, **kwargs)
        state['changed'] = True
        if kind in ('source', 'xref', 'input'):
            target = (Path(document['intake']['source_path']) if kind == 'source' else
                      Path(document['intake']['dependencies'][0]['path']) if kind == 'xref' else job/'rules.json')
            value = target.read_bytes()
            content = b'X' + value[1:] if kind != 'input' else value.replace(b' ', b'\t', 1)
            assert content != value
            replace_same_stamp(target, content)
            changed.append((target, content))
        elif kind == 'deleted':
            (job/'layers.json').unlink()
        elif kind == 'added':
            target = job/'external.json'
            target.write_bytes(b'{"external": true}\n')
            changed.append((target, target.read_bytes()))
        return result
    monkeypatch.setattr(pipeline, 'render_review', drift)
    with no_physical_calls(), patch.object(presentation_review, 'certify_review') as certify:
        with pytest.raises(WorkflowError, match='已改變'):
            presentation_review.review_presentation(job, render=True)
    assert not certify.called
    assert state['changed']
    assert (job/'review.json').read_bytes() == review_before
    assert receipt.read_bytes() == receipt_before
    assert all(path.read_bytes() == value for path, value in changed)
    if kind == 'deleted':
        assert not (job/'layers.json').exists()
    assert not (job/'approval.json').exists()


@pytest.mark.parametrize('target', ['decisions.json', 'model.plan.json'])
def test_batch_does_not_overwrite_an_external_next_target(tmp_path, native_boundary, monkeypatch, target):
    job, opening, _ = prepared_baseline(tmp_path/'source')
    before_review = (job/'review.json').read_bytes()
    before_receipt = (job/'.validation-receipts/full-review.json').read_bytes()
    patch_path = patch_file(job, tmp_path/'height.json', ['object_overrides', opening, 'height_mm'], 1600)
    from dwg_semantic.source_review import edit_decisions
    edit_decisions(job, patch_path)
    original = publication.atomic_bytes
    external = []
    def during_batch(path, value, **options):
        original(path, value, **options)
        if path == job/'prepared-building-base.plan.json' and not external:
            content = (job/target).read_bytes().replace(b' ', b'\t', 1)
            replace_same_stamp(job/target, content)
            external.append(content)
    monkeypatch.setattr(publication, 'atomic_bytes', during_batch)
    with patch.object(presentation_review, 'certify_review') as certify:
        with pytest.raises(WorkflowError, match=target):
            pipeline.review_job(job)
    assert external and (job/target).read_bytes() == external[0]
    assert not certify.called and not (job/'approval.json').exists()
    assert (job/'review.json').read_bytes() == before_review
    assert (job/'.validation-receipts/full-review.json').read_bytes() == before_receipt


@pytest.mark.parametrize('force_full', [False, True])
def test_parent_drift_during_child_render_cannot_certify_source_revision(tmp_path, native_boundary, monkeypatch, force_full):
    from test_source_revision_local import baseline, observe
    from dwg_semantic.source_revision import revise_source_job
    parent = baseline(tmp_path/'source', 'detach', True)
    source, current = observe(parent, 'detach')
    destination = tmp_path/'local'
    render = pipeline.render_review
    external = []
    def drift(*args, **kwargs):
        result = render(*args, **kwargs)
        value = (parent/'rules.json').read_bytes().replace(b' ', b'\t', 1)
        replace_same_stamp(parent/'rules.json', value)
        external.append(value)
        return result
    monkeypatch.setattr(pipeline, 'render_review', drift)
    with (patch('dwg_semantic.intake.extract_document', return_value=deepcopy(current)),
          patch.object(presentation_review, 'certify_review') as certify,
          pytest.raises(WorkflowError, match='rules.json')):
        revise_source_job(parent, destination, source, force_full=force_full)
    assert external and (parent/'rules.json').read_bytes() == external[0]
    assert not certify.called and not (destination/'.validation-receipts/full-review.json').exists()
    assert not (destination/'approval.json').exists()


def test_unchanged_unicode_previews_keep_real_bytes_mtime_and_zero_writes(tmp_path, native_boundary, monkeypatch):
    job, _, _ = prepared_baseline(tmp_path/'source')
    targets = {job/'review.md', job/'review.svg'}
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in targets}
    writes = []
    original = Path.write_bytes
    def counted(path, value):
        if path in targets:
            writes.append(path)
        return original(path, value)
    monkeypatch.setattr(Path, 'write_bytes', counted)
    with no_physical_calls():
        result = presentation_review.review_presentation(job, render=True)
    assert result['status'] == 'ready_for_confirmation'
    assert not writes
    assert all((path.read_bytes(), path.stat().st_mtime_ns) == saved for path, saved in before.items())
    assert not (job/'approval.json').exists()


@pytest.mark.parametrize('physical_update', [False, True])
def test_post_certification_drift_preserves_external_content_and_previous_receipts(
        tmp_path, native_boundary, monkeypatch, physical_update):
    job, target, _ = prepared_baseline(tmp_path/'source')
    receipts = {p.name: p.read_bytes() for p in (job/'.validation-receipts').glob('*.json')}
    if physical_update:
        from dwg_semantic.source_review import edit_decisions
        path = patch_file(job, tmp_path/'height.json', ['object_overrides', target, 'height_mm'], 1600)
        edit_decisions(job, path)
    original = presentation_review.certify_review
    external = []
    def drift(*args, **kwargs):
        original(*args, **kwargs)
        value = _read(job/'model.plan.json')
        value['groups'][0]['height_mm'] = 4444
        _write(job/'model.plan.json', value)
        external.append((job/'model.plan.json').read_bytes())
    monkeypatch.setattr(presentation_review, 'certify_review', drift)
    with pytest.raises(WorkflowError, match='model.plan.json'):
        if physical_update:
            pipeline.review_job(job)
        else:
            presentation_review.review_presentation(job, render=True)
    assert external and (job/'model.plan.json').read_bytes() == external[0]
    assert {p.name: p.read_bytes() for p in (job/'.validation-receipts').glob('*.json')} == receipts
    assert not (job/'approval.json').exists()

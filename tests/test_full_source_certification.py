"""L3: real full source engines; source extraction and SDK are explicit substitutes."""
from copy import deepcopy
import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic import presentation_review
from dwg_semantic.source_revision import revise_source_job
from dwg_semantic.workflow_io import WorkflowError, _read, digest_file
from dwg_semantic.validation_receipts import valid
from test_change_impact import native_boundary
from test_publication_boundaries import replace_same_stamp
from test_source_revision_local import baseline, observe


@pytest.mark.parametrize('external_receipt', [False, True])
def test_full_source_parent_drift_after_real_certification_revokes_only_own_receipt(
        tmp_path, native_boundary, monkeypatch, external_receipt):
    parent = baseline(tmp_path/'source', 'detach', True)
    source, current = observe(parent, 'detach')
    child = tmp_path/'full'
    original = presentation_review.certify_review
    parent_receipt = (parent/'.validation-receipts/full-review.json').read_bytes()
    injected = []
    def after_certification(job, review, **kwargs):
        original(job, review, **kwargs)
        if Path(job) == child:
            assert valid(child, 'full-review', presentation_review._proof(child, review))
            rules = parent/'rules.json'
            before = rules.read_bytes()
            numeric = re.search(rb'"[^"]+":\s*(?P<value>\d+(?:\.\d+)?)', before)
            assert numeric is not None, 'Fixture must contain an actual numeric rule to change'
            start = numeric.start('value')
            changed = before[:start] + (b'9' if before[start:start+1] != b'9' else b'8') + before[start+1:]
            replace_same_stamp(rules, changed)
            if external_receipt:
                (child/'.validation-receipts/full-review.json').write_bytes(parent_receipt)
            injected.append(changed)
    monkeypatch.setattr(presentation_review, 'certify_review', after_certification)
    with (patch('dwg_semantic.intake.extract_document', return_value=deepcopy(current)),
          pytest.raises(WorkflowError, match='rules.json') as error):
        revise_source_job(parent, child, source, force_full=True)
    review = _read(child/'review.json')
    receipt = child/'.validation-receipts/full-review.json'
    retained_authority = valid(child, 'full-review', presentation_review._proof(child, review))
    facts = {'source_and_native': 'explicit L3 substitutes; real full source/geometry/review engines',
             'error': str(error.value), 'injected_after_actual_certification': bool(injected),
             'new_full_review_receipt_exists': receipt.exists(), 'new_full_review_still_authenticated': retained_authority,
             'external_parent_preserved': bool(injected) and (parent/'rules.json').read_bytes() == injected[0],
             'external_receipt_preserved': receipt.read_bytes() == parent_receipt if external_receipt and receipt.exists() else None,
             'approval_exists': (child/'approval.json').exists()}
    (tmp_path/'outcome.json').write_text(json.dumps(facts, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    assert injected and facts['external_parent_preserved']
    assert not facts['approval_exists']
    assert not retained_authority, 'Reported failure retained this run\'s usable full-review authentication'
    if external_receipt:
        assert facts['external_receipt_preserved']
    else:
        assert not receipt.exists()


def test_full_source_normal_path_authenticates_unchanged_parent_and_complete_recipe(tmp_path, native_boundary):
    from dwg_semantic.base_assembly import verify_assembly_recipe
    parent = baseline(tmp_path/'source', 'detach', True)
    before = {p.relative_to(parent).as_posix(): p.read_bytes() for p in parent.rglob('*') if p.is_file()}
    source, current = observe(parent, 'detach')
    child = tmp_path/'full'
    with patch('dwg_semantic.intake.extract_document', return_value=deepcopy(current)):
        result = revise_source_job(parent, child, source, force_full=True)
    assert result['status'] == 'ready_for_confirmation'
    assert before == {p.relative_to(parent).as_posix(): p.read_bytes() for p in parent.rglob('*') if p.is_file()}
    review = _read(child/'review.json')
    assert valid(child, 'full-review', presentation_review._proof(child, review))
    assert all(digest_file(child/name) == expected for name, expected in review['input_hashes'].items())
    replay = verify_assembly_recipe(*[_read(child/name) for name in
        ('prepared-building-base.plan.json', 'document.json', 'classification.json', 'decisions.json')], job=None)
    assert replay['status'] == 'independently_replayed' and replay['geometry_replayed']
    assert not (child/'approval.json').exists()

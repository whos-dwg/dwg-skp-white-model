"""Record verified review receipts."""
from __future__ import annotations

from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.validation_receipts import record


class ReviewCertificationError(WorkflowError):
    def __init__(self, status):
        self.status = status
        super().__init__(status['code'] + '。' + status['next_action'])


def _proof(job, review):
    return {'review_file_sha256': digest_file(job / 'review.json'),
            'review_sha256': review['review_sha256'], 'runtime_sha256': review['runtime_sha256'],
            'input_hashes': review['input_hashes']}


def certify_review(job, review, *, _expected_file_sha256=None, _rollback=None):
    job = Path(job)
    if _expected_file_sha256 is None:
        proof = _proof(job, review)
    else:
        if digest_file(job / 'review.json') != _expected_file_sha256:
            raise WorkflowError('審閱自身發布版本已改變：review.json')
        proof = {'review_file_sha256': _expected_file_sha256,
                 'review_sha256': review['review_sha256'], 'runtime_sha256': review['runtime_sha256'],
                 'input_hashes': review['input_hashes']}
    status = record(job, 'full-review', proof, _rollback=_rollback)
    if not status['valid']:
        raise ReviewCertificationError(status)
    return status

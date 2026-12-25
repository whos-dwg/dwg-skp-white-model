"""Verify the recorded review and approved parent artifacts."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as digest_data
from dwg_semantic.core import runtime_hashes
from dwg_semantic.core.workflow_io import _read, _source_freshness
from dwg_semantic.recognition.source_profiles import load_job_rules


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _verify_review(job: Path, review: dict) -> None:
    load_job_rules(job)
    check = {k: v for k, v in review.items() if k not in {"created_utc", "review_sha256"}}
    if digest_data(check) != review.get("review_sha256"):
        raise WorkflowError("核定預覽紀錄已改變；請重新 review。")
    for name, expected in {**review["input_hashes"], **review.get("presentation_hashes", {})}.items():
        candidate = (job / name).resolve()
        if candidate.parent != job or not candidate.is_file() or digest_file(candidate) != expected:
            raise WorkflowError(f"{name} 與預覽版本不一致；請重新 review 並取得確認。")
    if runtime_hashes._runtime_digest() != review.get("runtime_sha256"):
        raise WorkflowError("解析或建模程式已變更；請重新 review 並取得確認。")
    if review.get('reuse_binding'):
        from dwg_semantic.modeling.reuse_binding import native_identity
        from dwg_semantic.recognition.decision_binding import runtime_identity
        binding = review['reuse_binding']
        if (binding.get('native_kernel') != native_identity() or
            binding.get('sync_generator_sha256') != runtime_identity()):
            raise WorkflowError('native kernel 或相依產生器已變更；請重新 review 並取得確認。')
    freshness = _source_freshness(_read(job / "document.json"))
    if freshness:
        raise WorkflowError("；".join(freshness))
    if (job / "base-model.plan.json").is_file():
        verify_base_snapshot(job)
    if (job / 'opening-base-model.plan.json').is_file():
        verify_opening_base_snapshot(job)


def verified_approved_parent(parent):
    """Use an approved, unchanged current parent, never merely existing files."""
    parent=Path(parent).resolve()
    if not (parent/'review.json').is_file() or not (parent/'approval.json').is_file():
        raise WorkflowError('父工作尚未完成來源綁定的預覽核定。')
    review,approval=_read(parent/'review.json'),_read(parent/'approval.json')
    _verify_review(parent,review)
    if (review.get('status')!='ready_for_confirmation' or review.get('blockers') or
            approval.get('review_sha256')!=review.get('review_sha256') or
            approval.get('input_hashes')!=review.get('input_hashes') or
            approval.get('runtime_sha256')!=review.get('runtime_sha256') or
            not str(approval.get('confirmation')or'').strip()):
        raise WorkflowError('父工作沒有與目前預覽／來源完全相符的核定。')
    payload=_read(parent/'model.plan.json')
    if payload.get('blockers') or not payload.get('groups'):
        raise WorkflowError('父工作沒有可用的完整建模方案。')
    return review,approval,payload


def verify_opening_base_snapshot(job):
    job=Path(job).resolve()
    origin=_read(job/'opening-base-origin.json')
    parent=Path(origin['parent_job']).resolve()
    review,_,base=verified_approved_parent(parent)
    if review['review_sha256']!=origin['parent_review_sha256'] or digest_file(job/'opening-base-model.plan.json')!=origin['base_plan_file_sha256']:
        raise WorkflowError('開口修訂的原核定宿主快照已改變。')
    prior=_read(parent/'decisions.json');current=_read(job/'decisions.json')
    permitted={'opening_patches','opening_selection_reviews'}
    from dwg_semantic.geometry.intent_impact import decision_projection
    prior_physical, _ = decision_projection(prior)
    current_physical, _ = decision_projection(current)
    if {k:v for k,v in prior_physical.items()if k not in permitted}!={k:v for k,v in current_physical.items()if k not in permitted}:
        raise WorkflowError('選取開口修訂只增加來源綁定開口；其他尺寸／範圍變更須另建完整修訂方案。')
    for key in permitted:
        old=prior.get(key,[]);new=current.get(key,[])
        if not isinstance(new,list) or new[:len(old)]!=old:
            raise WorkflowError('原核定開口不能在追加修訂中被靜默刪除或改寫。')
    for name in ('document.json','rules.json'):
        if digest_file(job/name)!=digest_file(parent/name):
            raise WorkflowError('選取開口修訂的來源／規則與原核定方案不一致。')
    return base


def verify_base_snapshot(job):
    from dwg_semantic.core.workflow_io import _read
    from dwg_semantic.core.primitives import digest_file
    job=Path(job)
    origin=_read(job/'base-origin.json')
    parent=Path(origin['parent_job'])
    for name,digest in origin['parent_input_hashes'].items():
        path=(parent/name).resolve()
        if path.parent!=parent.resolve() or not path.is_file() or digest_file(path)!=digest:
            raise ValueError(f'Original approved base input changed: {name}')
    if digest_file(job/'base-model.plan.json')!=origin['base_plan_file_sha256']:
        raise ValueError('The copied approved base plan changed; preserve base geometry and revise only slab decisions')
    if origin.get('saved_model'):
        saved=Path(origin['saved_model'])
        if not saved.is_file() or digest_file(saved)!=origin.get('saved_model_sha256'):
            raise ValueError('The original delivered model no longer matches the base snapshot')

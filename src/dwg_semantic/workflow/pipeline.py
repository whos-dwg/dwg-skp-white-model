"""DWG -> review -> explicit approval -> source-layer SKP.

An approval is a record of a human decision, not a command that an agent may
invent. The exact reviewed inputs and prepared geometry are hashed and checked
again before the native writer is called.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import math
import os
import sys
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dwg_semantic.core.primitives import json_sha256 as digest_data
from dwg_semantic.core import runtime_hashes
from dwg_semantic.geometry.modeling_standard import enforce_standard_payload
from dwg_semantic.geometry.standard_defaults import _fixed_stair_source_defaults
from dwg_semantic.modeling.prepared import standard_validation_signature
from dwg_semantic.modeling.review_binding import (
    _now,
    _verify_review,
    verified_approved_parent,
    verify_opening_base_snapshot,
)
from dwg_semantic.modeling.source_inventory import inventory_layers
from dwg_semantic.recognition.classifier import classify_document
from dwg_semantic.recognition.profile_schema import PROFILE_SCHEMA
from dwg_semantic.recognition.rules import default_rules_path, load_rules
from dwg_semantic.recognition.source_profiles import (
    FROZEN_FILES,
    copy_job_rule_snapshots,
    freeze_job_rules,
    profile_review_blockers,
    profile_review_requests,
    select_profile,
)
from dwg_semantic.workflow.shared_cli import (
    COMMON_COMMANDS,
    add_common_commands,
    run_common_command,
)
from dwg_semantic.workflow.slab_attachment import attach_slab_job as _attach_slab_job
from dwg_semantic.workflow.source_revision_workflow import revise_source_job as _revise_source_job

SCHEMA = "dwg-skp-review-v2"
INPUT_FILES = ("document.json", "classification.json", "decisions.json", "rules.json", "model.plan.json")
CATEGORIES = ("architectural_wall", "structural_wall", "column", "curtain", "curtain_accessory", "slab", "opening", "reference", "exclude")


from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.workflow_io import _read, _write, _write_bytes_if_changed, _write_compact, _source_freshness, compact_json_bytes
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.review_cache import review_scope
from dwg_semantic.core.workflow_observation import measured, workflow_scope
from dwg_semantic.core.issues import issue_summary
from dwg_semantic.core.operation_guard import blocked_diagnostic_guard


def _profile_defaults(profile: Path | dict | None) -> dict:
    if not profile:
        return {}
    data = profile if isinstance(profile, dict) else _read(profile)
    if data.get("schema") == PROFILE_SCHEMA:
        return {}  # Reusable source conventions never propose physical dimensions.
    defaults = dict(data.get("modeling", data.get("model_defaults", {})))
    if "wall_height_mm" in defaults and "default_height_mm" not in defaults:
        defaults["default_height_mm"] = defaults["wall_height_mm"]
    return defaults


@workflow_scope('initial', 'inspect', source_first=True)
def inspect_source(source: Path | str, job: Path | str, *, rules: Path | None = None, profile: Path | None = None, unit: str | None = None, backend: str = "auto", recognition_decisions: Path | None = None, source_profile: str | None = None, profile_library: Path | None = None) -> dict:
    from dwg_semantic.intake.intake import extract_document
    from dwg_semantic.recognition.source_profiles import _read_json
    if profile is not None and source_profile is not None:
        raise WorkflowError("--profile 與 --source-profile 只能明確選用其中一個。")
    if profile_library is not None and source_profile is None:
        raise WorkflowError("--profile-library 需搭配明確的 --source-profile organization/profile@version。")
    profile_data = select_profile(source_profile, profile_library) if source_profile is not None else _read_json(Path(profile)) if profile else None
    base_rules = _read_json(rules or default_rules_path())
    # Validate before creating a job or reading CAD. Use these same in-memory
    # snapshots after extraction, even if an external library/file changes.
    load_rules(base_rules, profile=profile_data)
    job = Path(job).resolve()
    from dwg_semantic.recognition.job_context import REPORT_INPUT_FILES
    from dwg_semantic.recognition.job_snapshot import JobSnapshot
    artifacts = (*REPORT_INPUT_FILES, *FROZEN_FILES, 'extract', 'layers.json', 'review.svg', 'review.md',
                 'recognition.json', 'prepared-plan.json', 'base-model.plan.json', 'opening-base-model.plan.json')
    occupied = sorted({name for name in artifacts if (job / name).exists() or (job / name).is_symlink()})
    if occupied:
        raise WorkflowError('工作資料夾已有工作產物，請使用新目錄：' + ', '.join(occupied))
    job.mkdir(parents=True, exist_ok=True)
    normalized_bytes = None

    def save_normalized(path, value):
        nonlocal normalized_bytes
        content = compact_json_bytes(value)
        _write_bytes_if_changed(path, content)
        if profile_data is None and 'source_profile_binding' not in value:
            normalized_bytes = content

    document = dict(measured('source_extraction', extract_document, source, output_dir=job / 'extract',
                             backend=backend, unit=unit, _save_normalized=save_normalized))
    document.pop("source_profile_binding", None)  # A new job binds only its explicit selection.
    resolved_rules, rules_pin = freeze_job_rules(job, base_rules, profile_data,
        mode="library" if source_profile is not None else "explicit_file" if profile is not None else "unprofiled",
        source_sha256=document.get("intake", {}).get("source_sha256"))
    recognition = _read(recognition_decisions) if recognition_decisions else None
    if document.get("intake", {}).get("blockers"):
        classification = {"schema": "dwg-semantic-classification-blocked", "source_name": Path(source).name, "components": {}, "audits": {}, "counts": {}, "validation": {"status": "fail", "failures": [{"rule": "intake_complete_before_classification", "details": document["intake"]["blockers"]}], "warnings": []}}
    else:
        from dwg_semantic.core.review_cache import ReviewCache
        classification = measured('classification',classify_document,document, resolved_rules, source_name=Path(source).name,
            recognition_decisions=recognition,review_cache=ReviewCache(job / '.review-cache'))
    inventory = inventory_layers(document, classification)
    intake = document.get("intake", {})
    decisions = {"schema": "dwg-skp-decisions-v2", "source_sha256": intake.get("source_sha256"), "default_height_mm": None, "opening_height_mm": None, "source_tag_policy": "effective", "layer_mapping": {}, "object_overrides": {}, "notes": "候選方案；需由使用者確認用途、範圍、尺寸及輪廓後核定。"}
    if recognition:
        decisions["recognition"] = recognition
    for item in inventory:
        options = item["suggested_categories"]
        decisions["layer_mapping"][item["layer"]] = {"category": options[0] if len(options) == 1 else None, "height_mm": None, "base_z_mm": 0, "footprint_confirmed": False}
        if options == ["exclude"]:
            decisions["layer_mapping"][item["layer"]]["reason"] = "explicit_profile_scope_exclusion"
    defaults = _profile_defaults(profile_data)
    case_hash = defaults.get("source_sha256") or (profile_data or {}).get("source_sha256")
    case_matched = bool(case_hash) and case_hash == intake.get("source_sha256")
    skipped_case_fields = []
    for key in ("default_height_mm", "opening_height_mm", "floor_datum_m", "layer_mapping"):
        if key in defaults:
            if key == "floor_datum_m" and not case_matched:
                skipped_case_fields.append(key)
                continue
            if key == "layer_mapping":
                for layer, config in defaults[key].items():
                    if layer in decisions["layer_mapping"]:
                        # Legacy --profile remains explicit, but an unrelated
                        # project's coordinates/confirmed contours never seed
                        # a new source just because its layer names match.
                        applicable = config if case_matched else {k: v for k, v in config.items() if k == "category"}
                        if applicable != config:
                            skipped_case_fields.append(f"layer_mapping.{layer}")
                        decisions["layer_mapping"][layer].update(applicable)
            else:
                decisions[key] = defaults[key]
    if skipped_case_fields:
        decisions["profile_case_defaults_status"] = {"applied": False, "reason": "case_source_not_matched",
            "expected_source_sha256": case_hash, "skipped_fields": skipped_case_fields}
    slab_defaults = defaults.get("slabs")
    if isinstance(slab_defaults, dict):
        expected = slab_defaults.get("source_sha256") or case_hash
        matched = not expected or expected == intake.get("source_sha256")
        # A case profile may propose known interpretations, never approve a new
        # slab scope. Entity-specific exceptions must stay bound to their DWG.
        if not expected and set(slab_defaults) - {"enabled", "assembly_mode", "default_thickness_mm", "thickness_mm"}:
            matched = False
        decisions["profile_slab_defaults_status"] = {
            "applied": matched,
            "reason": "source_matched" if matched else "case_source_not_matched",
            "expected_source_sha256": expected,
        }
        if matched:
            decisions["slabs"] = slab_defaults
    from dwg_semantic.geometry.modeling_standard import seed_standard
    seed_standard(decisions)
    snapshot = JobSnapshot(job)
    snapshot.write_compact('classification.json', classification)
    _write(job / "layers.json", inventory)
    _write(job / "decisions.json", decisions)
    _write(job / "job.json", {"schema": SCHEMA, "source": str(Path(source).resolve()), "profile": str(profile.resolve()) if profile else None, "profile_sha256": digest_file(profile) if profile else None, "created_utc": _now(), "modeling_standard": decisions['modeling_standard'], "rules_binding": rules_pin, "rules_binding_required": True})
    from dwg_semantic.recognition.source_profiles import load_job_rule_context
    _, profile_identity = load_job_rule_context(
        job, reader=lambda path: document if path == job / "document.json" else _read(path))
    if profile_identity is not None:
        document["source_profile_binding"] = profile_identity
    snapshot.write_compact('document.json', document, _serialized=normalized_bytes if profile_identity is None else None)
    normalized_bytes = None
    return measured('review',review_job,job,_snapshot=snapshot)


def recognition_check_job(job,reference_path,output):
    from dwg_semantic.recognition.recognition_review import check_recognition, write_regression
    job=Path(job).resolve();output=Path(output).resolve()
    if output.exists():
        raise WorkflowError("回歸檢查檔已存在；請選擇新的輸出檔案。")
    document=_read(job/"document.json")
    freshness=_source_freshness(document)
    if freshness:
        raise WorkflowError("；".join(freshness))
    report=check_recognition(_read(job/"recognition.json"),_read(Path(reference_path)),document)
    write_regression(report,output)
    return {"status":"pass"if report["all_pass"]else"fail","passed":report["passed"],"total":report["total"],"output":str(output)}


def _draft_payload(document: dict, classification: dict, decisions: dict, *, _prepared_slabs=None) -> dict:
    from dwg_semantic.core.review_cache import current_cache
    cache=current_cache()
    if cache is None:return _compute_draft_payload(document,classification,decisions, _prepared_slabs=_prepared_slabs)
    def compute():
        payload=_compute_draft_payload(document,classification,decisions, _prepared_slabs=_prepared_slabs)
        return {'payload':payload,'effective_decisions':deepcopy(decisions)}
    result=cache.run('building_recipe',{'document':document,'classification':classification,'decisions':decisions},compute)
    decisions.clear();decisions.update(result['effective_decisions'])
    return result['payload']


def _compute_draft_payload(document: dict, classification: dict, decisions: dict, *, _prepared_slabs=None) -> dict:
    from dwg_semantic.geometry.geometry import prepare_model
    try:
        from dwg_semantic.geometry.fixed_rules import active
        from dwg_semantic.geometry.modeling_standard import finish_composition
        from dwg_semantic.geometry.slabs.roof_height import roof_height_seed
        base = prepare_model(document, classification, roof_height_seed(document, decisions, slab_groups=_prepared_slabs['payload']['groups'] if _prepared_slabs else None),_source_replay_decisions=decisions)
        if active(decisions) and decisions.get('slabs', {}).get('enabled'):
            from dwg_semantic.modeling.slab_workflow import compose_slab_payload
            return finish_composition(compose_slab_payload(base, document, classification, decisions, _prepared_slabs=_prepared_slabs), decisions)
        return base
    except (ValueError, KeyError, TypeError, IndexError, OverflowError) as error:
        return {"schema": "dwg-skp-model-v2", "units": "mm", "groups": [], "blockers": [f"建模方案不完整：{error}"], "warnings": []}


def _refresh_review_classification(job, context, document, classification, decisions, rules, review_cache):
    recognition_files = []
    if classification.get("automatic_plan") is not None:
        from dwg_semantic.recognition.classifier import attach_automatic_plan
        from dwg_semantic.recognition.recognition_review import write_recognition_review
        measured("recognition", attach_automatic_plan,classification,document,rules,decisions.get("recognition"),
                              slab_decisions=decisions.get("slabs"),review_cache=review_cache)
        recognition_files = measured("recognition_presentation", write_recognition_review,classification["automatic_plan"], job)
    else:
        requests = profile_review_requests(document, rules)
        audits = classification.get("audits", {})
        if requests or "source_profile_conventions" in rules or "source_profile_review_requests" in audits:
            classification.setdefault("audits", {})["source_profile_review_requests"] = requests
    from dwg_semantic.recognition.source_composites import attach_job_composites
    attach_job_composites(job, document, classification)
    for name,sha in context['view']['file_hashes'].items():
        if not(job/name).is_file()or digest_file(job/name)!=sha:
            raise WorkflowError('工作資料在審查期間已改變：'+name)
    # Recognition candidates must remain queryable after a late data blocker.
    # The original inputs were checked immediately above; publish only this
    # command's classification and bind the blocked review to its actual bytes.
    _write_compact(job/'classification.json', classification)
    context = {**context, 'view': {**context['view'], 'file_hashes': {
        **context['view']['file_hashes'], 'classification.json': digest_file(job/'classification.json')}}}
    return context, recognition_files


def _validate_review_geometry(payload, document, classification, decisions, review_cache, standard_validation, standard_issues, rules=None):
    from dwg_semantic.geometry.material_conditioning import prepare_review_geometry
    from dwg_semantic.native.native_preflight import probe_native_geometry
    from dwg_semantic.modeling.reference_validation import validate_references
    from dwg_semantic.modeling.slab_workflow import audit_penetrations
    measured("slab_penetration_accounting", audit_penetrations, payload, document, classification, decisions, rules)
    skipped = []
    if not payload.get('blockers'):
        payload = measured('geometry_preparation', prepare_review_geometry, payload)
    else:
        skipped.append('geometry_preparation')
    if not payload.get('blockers'):
        unchanged = ('signature' in standard_validation
                     and standard_validation['signature'] == standard_validation_signature(payload, decisions))
        if not unchanged:
            payload = measured('standard_geometry_validation', enforce_standard_payload, document, payload, decisions, classification)
        from dwg_semantic.recognition.source_evidence import symbol_disposition_audit
        payload['source_symbol_dispositions'] = measured('source_symbol_accounting',symbol_disposition_audit,classification,payload,decisions)
        payload['blockers'].extend(payload['source_symbol_dispositions']['blockers'])
        from dwg_semantic.geometry.fixed_standard_validation import validate_fixed_payload
        if not unchanged:
            payload['blockers'].extend(validate_fixed_payload(payload))
        payload['blockers'].extend(standard_issues)
    else:
        skipped.extend(['standard_geometry_validation', 'source_symbol_accounting', 'fixed_geometry_validation'])
    for issue in validate_references(payload):
        if issue not in payload["blockers"]:
            payload["blockers"].append(issue)
    if not payload.get('blockers'):
        from dwg_semantic.modeling.additive_revision import attach as attach_additive
        payload=attach_additive(payload,document,decisions)
        payload['native_preflight'] = measured('native_preflight', probe_native_geometry,payload, review_cache)
        from dwg_semantic.modeling.reuse_binding import native_identity
        kernel = measured('native_identity_read', native_identity)
        if (kernel.get('available') != payload['native_preflight'].get('available') or
            (kernel.get('available') and kernel.get('library_sha256') != payload['native_preflight'].get('native_library_sha256'))):
            payload['blockers'].append({'code':'native_kernel_changed_during_review'})
    else:
        skipped.append('native_preflight')
        payload['native_preflight'] = {'schema': 'dwg-native-preflight-v1', 'available': None,
            'status': 'skipped_existing_blockers', 'checks': [],
            'reason': 'existing blockers cannot be resolved by SDK probing'}
        kernel = {'available': None, 'status': 'not_probed_existing_blockers'}
    if skipped:
        payload['skipped_review_stages'] = skipped
    return payload, kernel


def _publish_review(job, document, decisions, payload, prepared_file, prepared_base_file, base_file, opening_base, recognition_files, review_cache, kernel, assessment, context, make_binding, write_report, render_review, runtime_before, fallback_generated_base, expected_generated_base, _publication_guard):
    _write(job / 'decisions.json', decisions)
    blockers = list(document.get("intake", {}).get("blockers", [])) + _source_freshness(document) + list(payload.get("blockers", []))
    if decisions.get("source_sha256") != document.get("intake", {}).get("source_sha256"):
        blockers.append("決策資料與來源檔雜湊不一致。")
    if not payload.get("groups"):
        blockers.append("沒有可生成的立體構件；不能核定空模型。")
    if document.get("intake", {}).get("units") != "mm":
        blockers.append("抽取資料尚未確認並正規化為 mm。")
    payload["blockers"] = blockers
    from dwg_semantic.sync.sync_decisions import bind_review_payload
    bind_review_payload(job, document, decisions, payload)
    from dwg_semantic.modeling.replay_base import REPLAY_BASE_FILE
    from dwg_semantic.core.workflow_io import evidence_hashes
    from dwg_semantic.modeling.model_plan_io import publish_model_plan
    model_evidence = publish_model_plan(payload, job)
    hashes = {name: digest_file(job / name) for name in INPUT_FILES}
    hashes.update(model_evidence)
    if (job / REPLAY_BASE_FILE).is_file():
        hashes[REPLAY_BASE_FILE] = digest_file(job / REPLAY_BASE_FILE)
        if ('building_replay_base_ref' in payload
            and hashes[REPLAY_BASE_FILE] != payload['building_replay_base_ref']['sha256']):
            raise WorkflowError('發布樓板重算基底參照已改變。')
    for name in FROZEN_FILES:
        if (job / name).is_file():
            hashes[name] = digest_file(job / name)
    if (job / 'job.json').is_file():
        hashes['job.json'] = digest_file(job / 'job.json')
    if (job/'source-composites.json').is_file():
        hashes['source-composites.json'] = digest_file(job/'source-composites.json')
    if (job/'decision-edit.json').is_file():
        hashes['decision-edit.json'] = digest_file(job/'decision-edit.json')
    if (job/'source-revision.json').is_file():hashes['source-revision.json']=digest_file(job/'source-revision.json')
    if prepared_file.is_file():
        hashes["prepared-plan.json"] = digest_file(prepared_file)
    if prepared_base_file.is_file():
        hashes["prepared-building-base.plan.json"] = digest_file(prepared_base_file)
    if base_file.is_file():
        hashes["base-model.plan.json"] = digest_file(base_file)
        hashes["base-origin.json"] = digest_file(job / "base-origin.json")
        hashes.update(evidence_hashes(base_file))
    if opening_base.is_file():
        hashes['opening-base-model.plan.json']=digest_file(opening_base)
        hashes['opening-base-origin.json']=digest_file(job/'opening-base-origin.json')
        hashes.update(evidence_hashes(opening_base))
    selection_file = job / "opening-selection.json"
    if selection_file.is_file():
        hashes["opening-selection.json"] = digest_file(selection_file)
    presentation_file = job / "presentation-files.json"
    extra_presentations = []
    if presentation_file.is_file():
        presentation = _read(presentation_file)
        for name in presentation.get("files", []):
            candidate = (job / name).resolve()
            if candidate.parent != job or not candidate.is_file():
                raise WorkflowError("額外審閱檔案必須存在於本次工作資料夾根目錄：" + str(name))
            extra_presentations.append(name)
        hashes["presentation-files.json"] = digest_file(presentation_file)
    intake = document.get("intake", {})
    review = {"schema": SCHEMA, "status": "blocked" if blockers else "ready_for_confirmation", "created_utc": _now(), "input_hashes": hashes, "runtime_sha256": runtime_hashes._runtime_digest(), "source_sha256": intake.get("source_sha256"), "blockers": blockers, "warnings": [*intake.get("warnings", []), *payload.get("warnings", [])], "unsupported": intake.get("unsupported", []), "references": payload.get("references", []), "excluded": payload.get("excluded", []), "group_count": len(payload.get("groups", [])), "review_files": ["review.md", "review.svg", "layers.json", "decisions.json", "model.plan.json", *recognition_files]}
    profile_identity = payload['decision_context']['profile']
    if profile_identity is not None:
        review["source_profile"] = profile_identity
    if (job/'source-composites.json').is_file():review['review_files'].append('source-composites.json')
    review['diagnostics'] = issue_summary(blockers)
    measured('review_presentation',render_review,job, document, decisions, payload, review)
    review["presentation_hashes"] = {name: digest_file(job / name) for name in ("review.md", "review.svg", "layers.json", *extra_presentations, *recognition_files)}
    from dwg_semantic.modeling.review_display import DISPLAY_FILE, read_display
    if (job / DISPLAY_FILE).is_file():
        read_display(job / DISPLAY_FILE)
        review['presentation_hashes'][DISPLAY_FILE] = digest_file(job / DISPLAY_FILE)
    review['reuse_binding'] = make_binding(job, decisions, native_kernel=kernel,
                                           sync_generator=payload['decision_context']['runtime_sha256'])
    write_report(job, review, assessment, cache=review_cache)
    review["review_sha256"] = digest_data({k: v for k, v in review.items() if k != "created_utc"})
    if _publication_guard is not None:_publication_guard()
    _write(job / "review.json", review)
    if fallback_generated_base and ((expected_generated_base is None and prepared_base_file.exists())or
        (expected_generated_base is not None and(not prepared_base_file.is_file()or digest_file(prepared_base_file)!=expected_generated_base))):
        raise WorkflowError('完整失敗處理自身發布基底已改變。')
    certification_status = None
    if not blockers:
        from dwg_semantic.modeling.review_proof import ReviewCertificationError, certify_review
        if _publication_guard is None:
            try:
                certification_status = certify_review(job, review)
            except ReviewCertificationError as error:
                # A standalone full review can return its calculation with an
                # explicit unavailable receipt. It cannot authenticate reuse.
                if error.status['code'] not in {
                    'authority_key_create_unavailable', 'authority_key_read_unavailable',
                    'receipt_record_write_unavailable',
                }:
                    raise
                import warnings
                warnings.warn(str(error), RuntimeWarning)
                certification_status = error.status
        else:
            receipts=[]
            try:
                _publication_guard()
                certification_status = certify_review(job,review,_rollback=receipts)
                _publication_guard()
            except BaseException:
                # The ending source/parent check belongs to this certification
                # boundary: revoke only our own exact bytes, never an external
                # receipt or any external input/model version.
                for path,before,intended in reversed(receipts):
                    if path.is_file()and path.read_bytes()==intended:
                        if before is None:path.unlink()
                        else:path.write_bytes(before)
                raise
    # Operational failure metadata is returned, never added to the signed review.
    return review, certification_status


@workflow_scope("initial", "review")
@blocked_diagnostic_guard('review')
@review_scope
def review_job(job: Path | str, prepared_plan: Path | str | None = None, *, prepared_base_plan: Path | str | None = None,
               rerun_reason=None, force_full=False, _reuse_parent=None, _prior_stage_counts=None,
               _parent_assessment=None, _prior_work_items=None, _publication_guard=None, _snapshot=None) -> dict:
    from dwg_semantic.modeling.review_rendering import render_review
    job = Path(job).resolve()
    from dwg_semantic.core.review_cache import current_cache
    review_cache = current_cache()
    runtime_before=review_cache.runtime
    if (job / "approval.json").exists():
        raise WorkflowError("此版本已核定；請使用 revise 建立新工作版本。")
    from dwg_semantic.modeling.change_impact import assess_reuse
    from dwg_semantic.modeling.reuse_binding import make_binding
    from dwg_semantic.modeling.reuse_report import write_report
    assessment, previous = measured('change_assessment', assess_reuse, job, parent=_reuse_parent,
                                    allow_explanations=True, allow_opening_height=True,allow_slab_changes=True)
    assessment['prior_stage_counts'] = _prior_stage_counts or {}
    assessment['prior_work_items'] = _prior_work_items or []
    if _parent_assessment is not None:
        assessment['parent_assessment'] = _parent_assessment
        assessment['reasons'] = list(dict.fromkeys(_parent_assessment['reasons'] + assessment['reasons']))
        assessment['changes'] = _parent_assessment['changes'] + assessment['changes']
    authenticated_local_scope=assessment['eligible']
    if force_full or prepared_plan is not None or prepared_base_plan is not None:
        assessment['eligible'] = False
        assessment['reasons'].append('explicit_full_calculation_or_prepared_input_requested')
    from dwg_semantic.recognition.job_context import load_job_context
    context = measured('job_context', load_job_context, job, require_decisions=True, include_classification=True,
                       _snapshot=_snapshot)
    rules, document = context['rules'], context['document']
    classification, decisions = context['classification'], context['decisions']
    from dwg_semantic.modeling.additive_revision import check_job as check_additive_job
    check_additive_job(job,document,decisions)
    if decisions.get('additive_revision'):
        assessment['eligible']=False
        authenticated_local_scope=False
        assessment['reasons'].append('explicit_additive_revision_requires_preservation_review')
    from dwg_semantic.geometry.data_contract import check_context
    info = _read(job / 'job.json') if (job / 'job.json').is_file() else {}
    marker_removed = bool(info.get('modeling_standard')) and not isinstance(decisions.get('modeling_standard'), dict)
    existing_base = next((job / name for name in ('opening-base-model.plan.json',
        'base-model.plan.json', 'prepared-building-base.plan.json', 'prepared-plan.json')
        if (job / name).is_file()), None)
    existing_base_payload = _read(existing_base) if existing_base else None
    basic = check_context(context, payload=existing_base_payload)
    if marker_removed:
        basic['issues'].insert(0, {'code': 'fixed_modeling_standard_cannot_be_removed_from_job',
            'field': 'decisions.modeling_standard', 'state': 'error', 'blocks': 'model'})
    source_issues = [*document['intake'].get('blockers', []), *_source_freshness(document)]
    if source_issues:
        basic['issues'].extend({'code': 'source_preflight_failed', 'field': 'document.intake',
            'state': 'error', 'blocks': 'model', 'detail': str(issue)} for issue in source_issues)
    if basic['issues']:
        return _preflight_review(job, context, basic, assessment, restore_fixed_marker=marker_removed)
    if assessment.get('slab_change')and previous and not decisions.get('additive_revision'):
        from dwg_semantic.modeling.slab_local import refresh_stair_owner_mirrors
        historical=deepcopy(decisions)
        historical['slabs']=deepcopy(_read(job/'model.plan.json')['slab_replay_recipe']['config'])
        rebound=refresh_stair_owner_mirrors(historical,decisions,classification,document=document)
        if rebound is not decisions:
            decisions.clear();decisions.update(rebound)
    fallback_generated_base=False
    if force_full and authenticated_local_scope and assessment.get('opening_height',{}).get('rc_cut_replay')and previous:
        from dwg_semantic.modeling.opening_height import prepare_full_cut_targets
        prepare_full_cut_targets(document,classification,decisions,_read(job/'model.plan.json'),assessment['opening_height'])
        fallback_generated_base=bool(assessment['opening_height'].get('prepared_base'))
    if assessment['eligible']:
        from dwg_semantic.modeling.presentation_review import rebind_review
        if assessment.get('reuse_scope')=='slab_change':
            from dwg_semantic.modeling.slab_local import recalculate
            local_decisions=deepcopy(decisions)
            local_payload,new_base,fallback=measured('local_slab_revision',recalculate,job,document,classification,
                local_decisions,_read(job/'model.plan.json'),assessment['slab_change'],review_cache)
            if local_payload is not None:
                return rebind_review(job,previous,assessment,render=True,physical_update=(local_decisions,local_payload),prepared_base=new_base)
            assessment['eligible']=False;assessment['reasons'].append(fallback)
            fallback_generated_base=bool(assessment['slab_change'].get('prepared_base'))
        elif assessment.get('reuse_scope') == 'opening_height':
            new_base=None
            if assessment['opening_height'].get('prepared_base'):
                from dwg_semantic.modeling.prepared_opening_height import recalculate
                local_payload,new_base,fallback=measured('local_prepared_opening_height',recalculate,job,
                    document,classification,decisions,_read(job/'model.plan.json'),assessment['opening_height'],review_cache)
            else:
                from dwg_semantic.modeling.opening_height import recalculate
                local_payload, fallback = measured('local_opening_height', recalculate, document, classification,
                    decisions, _read(job / 'model.plan.json'), assessment['opening_height'], review_cache, job_dir=job)
            if local_payload is not None:
                return rebind_review(job, previous, assessment, render=True, physical_update=(decisions, local_payload),
                                     prepared_base=new_base)
            assessment['eligible'] = False
            assessment['reasons'].append(fallback)
        else:
            return rebind_review(job, previous, assessment, explanations=True, render=True)
    context, recognition_files = _refresh_review_classification(job, context, document, classification, decisions, rules, review_cache)
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions, enforce_standard_payload, finish_composition, seed_standard
    standard_issues = []
    _fixed_stair_source_defaults(document,classification,decisions)
    standard_issues.extend(measured('standard_decisions', apply_standard_decisions, decisions, classification, document=document))
    standard_issues.extend(profile_review_blockers(classification.get("audits", {}).get("source_profile_review_requests", []), decisions))
    late_basic = check_context({**context, 'document': document, 'decisions': decisions,
                                'classification': classification}, payload=existing_base_payload)
    from dwg_semantic.recognition.mixed_roles import CODE as MIXED_ROLE_CODE
    for item in standard_issues:
        issue = {'code':item.get('code','standard_decision_unresolved'), 'field':'decisions.modeling_standard',
                 'state':'pending', 'blocks':'model', 'detail':item}
        if item.get('code') == MIXED_ROLE_CODE:
            issue.update(field='decisions.object_overrides',source_entity_ids=item['source_entity_ids'])
        late_basic['issues'].append(issue)
    if late_basic['issues']:
        return _preflight_review(job, context, late_basic, assessment)
    from dwg_semantic.geometry.slabs.roof_inputs import check_roof_inputs
    checked_roofs, prepared_slabs = check_roof_inputs(document, classification, decisions)
    if checked_roofs and checked_roofs['issues']:
        return _preflight_review(job, context, checked_roofs, assessment)
    if prepared_plan is not None:
        candidate = _read(Path(prepared_plan))
        if Path(prepared_plan).resolve()!=job/'prepared-plan.json':
            _write_compact(job / "prepared-plan.json", candidate)
    prepared_file = job / "prepared-plan.json"
    if prepared_base_plan is not None:
        if Path(prepared_base_plan).resolve()!=job/'prepared-building-base.plan.json':
            _write_compact(job / "prepared-building-base.plan.json", _read(Path(prepared_base_plan)))
    prepared_base_file = job / "prepared-building-base.plan.json"
    new_generated_base=None
    prepared_base_active=prepared_base_file.is_file()
    if fallback_generated_base:
        # A copied historical recipe cannot validate changed slab inputs. Keep
        # its exact file bound while calculating the ordinary full replacement.
        if digest_file(prepared_base_file)!=assessment['observed_files'].get(prepared_base_file.name):
            raise WorkflowError('局部失敗後的歷史基底已改變。')
        prepared_base_active=False
        if not standard_issues:
            from dwg_semantic.geometry.building_geometry import assemble_building_base
            from dwg_semantic.modeling.prepared import validate_prepared_building_base
            candidate,effective=measured('full_slab_failure_base_rebuild',assemble_building_base,document,classification,decisions,
                _slab_groups=prepared_slabs['payload']['groups'] if prepared_slabs else None)
            checked=measured('base_validation',validate_prepared_building_base,candidate,document,classification,effective)
            if not checked['blockers']:
                new_generated_base=candidate;decisions.clear();decisions.update(effective);prepared_base_active=True
    base_file = job / "base-model.plan.json"
    opening_base=job/'opening-base-model.plan.json'
    standard_validation = {}
    from dwg_semantic.modeling.prepared import validate_prepared, standard_validation_signature
    from dwg_semantic.modeling.slab_workflow import compose_slab_payload

    def validate_composition(base_payload):
        calculation = {}
        composed = measured('rc_composition', lambda: finish_composition(
            compose_slab_payload(base_payload, document, classification, decisions,
                                 _prepared_slabs=prepared_slabs, _calculation=calculation), decisions))
        return measured('prepared_validation', validate_prepared, composed, document, classification, decisions,
                        base_payload=base_payload, _standard_validation=standard_validation, **calculation)

    if opening_base.is_file():
        if prepared_file.is_file() or prepared_base_file.is_file() or base_file.is_file():
            raise WorkflowError('選取開口快照不能同時接受另一份宿主 prepared／RC base 方案。')
        from dwg_semantic.core.primitives import json_sha256 as _json_hash
        payload=deepcopy(verify_opening_base_snapshot(job))
        payload.update(document_digest=_json_hash(document),classification_digest=_json_hash(classification),
                       decisions_digest=_json_hash(decisions))
        parent=Path(_read(job/'opening-base-origin.json')['parent_job'])
        delivery=_read(parent/'delivery_qa.json')if(parent/'delivery_qa.json').is_file()else{}
        if delivery.get('status')=='pass' and delivery.get('output'):
            path=Path(delivery['output'])
            if not path.is_file()or digest_file(path)!=delivery.get('output_sha256'):
                raise WorkflowError('原核定交付 SKP 與保存雜湊不同。')
            payload['native_base']={'path':str(path),'sha256':delivery['output_sha256'],
                                    'payload_sha256':_json_hash(_read(opening_base))}
    elif base_file.is_file():
        from dwg_semantic.modeling.review_binding import verify_base_snapshot
        if prepared_file.is_file() or prepared_base_file.is_file():
            raise WorkflowError("RC 修訂使用 base-model.plan.json 與 decisions.slabs，不同時接受另一份 prepared-plan。")
        verify_base_snapshot(job)
        base_payload = _read(base_file)
        payload = validate_composition(base_payload)
        origin=_read(job / "base-origin.json")
        if origin.get("saved_model"):
            from dwg_semantic.core.primitives import json_sha256 as _json_hash
            payload["native_base"]={"path":origin["saved_model"],"sha256":origin["saved_model_sha256"],
                                    "payload_sha256":_json_hash(base_payload)}
    elif prepared_base_active:
        if prepared_file.is_file():
            raise WorkflowError("新案 building base 與完整 prepared-plan 不可混用；提供收高前的 --prepared-base-plan。")
        from dwg_semantic.modeling.prepared import validate_prepared_building_base
        from dwg_semantic.core.primitives import json_sha256 as _json_hash
        source_base = new_generated_base if new_generated_base is not None else _read(prepared_base_file)
        from dwg_semantic.modeling.base_assembly import verify_assembly_recipe
        verify_assembly_recipe(source_base, document, classification, decisions, job=job,
                               _slab_groups=prepared_slabs['payload']['groups'] if prepared_slabs else None)
        base_payload = measured('base_validation', validate_prepared_building_base,source_base, document, classification, decisions)
        payload = validate_composition(base_payload)
        import hashlib
        payload['prepared_base_binding'] = {
            'schema': 'dwg-prepared-building-base-binding-v1',
            'file': prepared_base_file.name,
            'file_sha256': hashlib.sha256(compact_json_bytes(new_generated_base)).hexdigest()if new_generated_base is not None else digest_file(prepared_base_file),
            'validated_base_digest': _json_hash(base_payload),
            'validation': base_payload['prepared_base_validation'],
        }
    elif prepared_file.is_file():
        payload = measured('prepared_validation', validate_prepared, _read(prepared_file), document, classification, decisions,
                           _prepared_slabs=prepared_slabs, _standard_validation=standard_validation)
    else:
        payload = measured('building_and_slab_recipe', _draft_payload,document, classification, decisions, _prepared_slabs=prepared_slabs)
    if decisions.get("opening_patches") or decisions.get("opening_selection_reviews"):
        from dwg_semantic.geometry.geometry import apply_selection_opening_patches
        patches=decisions
        if opening_base.is_file():
            existing={row['id']for row in payload.get('selection_opening_audit',[])}
            patches={**decisions,'opening_patches':[row for row in decisions.get('opening_patches',[])if row.get('id')not in existing]}
        payload = apply_selection_opening_patches(payload, patches)
    if opening_base.is_file():
        from dwg_semantic.geometry.source_accounting import attach_final_source_accounting
        payload['blockers'].extend(attach_final_source_accounting(document,payload,decisions,classification))
    payload, kernel = _validate_review_geometry(payload, document, classification, decisions, review_cache, standard_validation, standard_issues, rules)
    _write(job / 'review-performance.json', review_cache.report())
    for name,sha in context['view']['file_hashes'].items():
        if name=='classification.json':continue
        if not(job/name).is_file()or digest_file(job/name)!=sha:
            raise WorkflowError('工作資料在審查期間已改變：'+name)
    if runtime_hashes._runtime_digest()!=runtime_before:
        raise WorkflowError('程式在審查期間已改變；請重新審查。')
    expected_generated_base=None
    if fallback_generated_base:
        if digest_file(prepared_base_file)!=assessment['observed_files'].get(prepared_base_file.name):
            raise WorkflowError('完整失敗處理期間歷史基底已改變。')
        if new_generated_base is None:
            prepared_base_file.unlink()
        else:
            import hashlib
            expected_generated_base=hashlib.sha256(compact_json_bytes(new_generated_base)).hexdigest()
            _write_compact(prepared_base_file,new_generated_base)
            if digest_file(prepared_base_file)!=expected_generated_base:raise WorkflowError('完整失敗處理自身發布基底已改變。')
    review, certification_status = _publish_review(job, document, decisions, payload, prepared_file, prepared_base_file, base_file, opening_base, recognition_files, review_cache, kernel, assessment, context, make_binding, write_report, render_review, runtime_before, fallback_generated_base, expected_generated_base, _publication_guard)
    return {**review, 'validation_receipt':certification_status} if certification_status and not certification_status['valid'] else review


def _preflight_review(job, context, basic, assessment, *, restore_fixed_marker=False):
    """Retain the existing blocked-review artifacts without computing a recipe."""
    from dwg_semantic.core.issues import issue_records
    for name, expected in context['view']['file_hashes'].items():
        if not (job/name).is_file() or digest_file(job/name) != expected:
            raise WorkflowError('前置檢查期間工作資料已改變：' + name)
    if restore_fixed_marker:
        # Restore the existing fixed policy only after checking the input snapshot.
        # This remains a blocked review, never an approval or legacy downgrade.
        from dwg_semantic.geometry.fixed_rules import FIXED
        context['decisions']['modeling_standard'] = deepcopy(FIXED)
        _write(job/'decisions.json', context['decisions'])
        context['view']['file_hashes']['decisions.json'] = digest_file(job/'decisions.json')
    blockers = basic['issues']
    basic = {**basic, 'status': 'blocked', 'summary': issue_summary(blockers),
             'issue_records': issue_records(blockers)}
    payload = {'schema': 'dwg-skp-model-v2', 'units': 'mm', 'groups': [], 'references': [],
        'excluded': [], 'tag_mapping': [], 'blockers': blockers, 'warnings': [], 'preflight': basic,
        'native_preflight': {'schema': 'dwg-native-preflight-v1', 'available': None,
                             'status': 'skipped_basic_preflight', 'checks': []}}
    _write_compact(job/'model.plan.json', payload)
    source_profile = context['profile']
    profile_summary = ''
    if source_profile is not None:
        profile_summary = '\n來源規則：' + (source_profile.get('selector') or source_profile['version']) + '\n'
    (job/'review.md').write_text('# 基本前置檢查未通過\n\n尚未計算建模幾何；不能核定此版本。'
        + profile_summary + '\n來源查詢可使用 source-report。\n\n' + '\n'.join(
            '- ' + row['field'] + ': ' + row['code'] for row in blockers) + '\n', encoding='utf-8')
    (job/'review.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="640" height="80">'
        '<text x="16" y="40">Basic preflight blocked. No model geometry computed.</text></svg>\n', encoding='utf-8')
    hashes = {name: digest_file(job/name) for name in INPUT_FILES}
    hashes.update(context['view']['file_hashes'])
    # Prior review/approval files are observations, never inputs to a new review.
    for name in ('review.json', 'approval.json'):
        hashes.pop(name, None)
    review = {'schema': SCHEMA, 'status': 'blocked', 'created_utc': _now(),
        'input_hashes': hashes, 'runtime_sha256': runtime_hashes._runtime_digest(),
        'source_sha256': context['document']['intake'].get('source_sha256'),
        'blockers': blockers, 'issue_records': issue_records(blockers), 'diagnostics': basic['summary'],
        'summary': basic['summary'], 'warnings': [], 'unsupported': [], 'references': [], 'excluded': [],
        'group_count': 0, 'preflight': basic, 'preflight_only': True,
        'decision_state': basic['decision_state'], 'geometry_recomputed': False,
        'approval_granted': False, 'review_files': ['review.md', 'review.svg', 'layers.json',
                                                    'decisions.json', 'model.plan.json']}
    if source_profile is not None:
        review['source_profile'] = source_profile
    review['presentation_hashes'] = {name: digest_file(job/name) for name in ('review.md', 'review.svg', 'layers.json')}
    from dwg_semantic.modeling.reuse_report import write_report
    write_report(job, review, assessment)
    review['review_sha256'] = digest_data({k: v for k, v in review.items() if k != 'created_utc'})
    _write(job/'review.json', review)
    return review


def approve_job(job: Path | str, *, confirmation: str, expected_review: str, approved_by: str = "user") -> dict:
    job = Path(job).resolve()
    if (job / "approval.json").exists():
        raise WorkflowError("此版本已有核定紀錄，不能覆寫。")
    review = _read(job / "review.json")
    _verify_review(job, review)
    if review.get("status") != "ready_for_confirmation" or review.get("blockers"):
        raise WorkflowError("尚有阻擋項目，不能核定。")
    if expected_review != review["review_sha256"]:
        raise WorkflowError("指定的核定預覽雜湊不一致。")
    if not confirmation.strip() or not approved_by.strip():
        raise WorkflowError("需保存使用者明確確認的原話及核定者。")
    approval = {"schema": "dwg-skp-approval-v2", "review_sha256": review["review_sha256"], "approved_utc": _now(), "approved_by": approved_by, "confirmation": confirmation.strip(), "input_hashes": review["input_hashes"], "runtime_sha256": review["runtime_sha256"]}
    _write(job / "approval.json", approval)
    return approval


@workflow_scope("initial", "build_save_reopen_qa")
def build_job(job: Path | str, output: Path | str | None = None) -> dict:
    from dwg_semantic.modeling.modeling import NativeVerificationError, write_model
    from dwg_semantic.recognition.source_profiles import load_job_rules
    job = Path(job).resolve()
    if not (job / "approval.json").is_file():
        raise WorkflowError("尚未取得使用者核定，不能生成交付 SKP。")
    review, approval = _read(job / "review.json"), _read(job / "approval.json")
    _verify_review(job, review)
    if approval.get("schema") != "dwg-skp-approval-v2" or approval.get("review_sha256") != review.get("review_sha256") or approval.get("input_hashes") != review.get("input_hashes") or approval.get("runtime_sha256") != review.get("runtime_sha256") or not approval.get("confirmation", "").strip():
        raise WorkflowError("核定紀錄與目前方案不一致。")
    if review.get("status") != "ready_for_confirmation" or review.get("blockers"):
        raise WorkflowError("方案仍有阻擋項目。")
    destination = Path(output).resolve() if output else job / "delivery/model.skp"
    if destination.exists():
        raise WorkflowError("交付檔已存在；請指定新版本路徑。")
    payload = _read(job / "model.plan.json")
    source_overlay = (_read(job / "document.json"), _read(job / "classification.json"),
                      _read(job / "decisions.json"), load_job_rules(job))
    try:
        qa = measured('native_write_save_reopen_qa', write_model, payload, destination, source_overlay=source_overlay)
    except NativeVerificationError as error:
        qa = error.qa
    freshness = measured('post_write_source_freshness',_source_freshness,_read(job / "document.json"))
    delivery = {"schema": "dwg-skp-delivery-v2", "status": "pass" if qa.get("all_pass") and not freshness else "fail",
                "source_freshness_issues": freshness, "review_sha256": review["review_sha256"],
                "approval_sha256": digest_file(job / "approval.json"), "output": str(destination),
                "output_sha256": digest_file(destination) if destination.exists() else None, "qa": qa}
    if "delivery_overlay" in qa:
        delivery["delivery_overlay"] = qa["delivery_overlay"]["path"]
    _write(job / "delivery_qa.json", delivery)
    if not qa.get("all_pass"):
        raise WorkflowError("SKP 重新讀入檢查未通過；請查看 delivery_qa.json。")
    if freshness:
        raise WorkflowError("來源在生成期間改變；本次交付需重新檢查：" + "；".join(freshness))
    return qa


@workflow_scope('initial', 'revise')
def revise_job(job: Path | str, destination: Path | str, *, decisions_patch=None, force_full=False, additive_scope=None, draft_only=False) -> dict:
    import shutil
    job, destination = Path(job).resolve(), Path(destination).resolve()
    if destination.exists():
        raise WorkflowError("新版本資料夾已存在。")
    if destination==job or destination in job.parents or job in destination.parents:
        raise WorkflowError('修訂須使用獨立且不互相包含的工作資料夾。')
    if draft_only and (force_full or additive_scope is not None or any((job/name).is_file() for name in
            ('base-model.plan.json','opening-base-model.plan.json'))):
        raise WorkflowError('draft-only只建立一般配方草稿；不可合併force-full／additive或已綁定的原生／開口基底修訂。')
    original_hashes={p.name:digest_file(p) for p in job.glob('*.json') if p.is_file()}
    edited = None
    patch_changes = []
    if decisions_patch is not None:
        from dwg_semantic.core.decision_edit import prepare_patch
        patch_document=_read(Path(decisions_patch))
        from dwg_semantic.recognition.job_context import job_input_binding, load_report_context
        patch_context=load_report_context(job,require_decisions=True)
        if patch_document.get('schema') == 'dwg-underside-decision-draft-v1':
            from dwg_semantic.geometry.underside_preflight import draft_patch
            patch_document=draft_patch(patch_context,patch_document)
        elif patch_document.get('schema') == 'dwg-source-decision-draft-v1':
            from dwg_semantic.recognition.candidate_review import draft_patch
            patch_document=draft_patch(patch_context,patch_document)
        edited,patch_changes = prepare_patch(patch_context['decisions'],patch_document,
            source_sha256=patch_context['document']['intake']['source_sha256'],
            decisions_file_sha256=patch_context['view']['file_hashes']['decisions.json'],
            job_input_binding=job_input_binding(patch_context) if 'job_input_binding' in patch_document else None)
        from dwg_semantic.recognition.job_context import load_job_context
        from dwg_semantic.geometry.data_contract import check_context, require_ready
        patch_context=load_job_context(job,require_decisions=True,include_classification=True)
        checked=check_context({**patch_context,'decisions':edited},
            payload=_read(job/'model.plan.json')if(job/'model.plan.json').is_file()else None)
        require_ready({**checked,'issues':[r for r in checked['issues']if r['state']=='error']})
        if _source_freshness(patch_context['document']):raise WorkflowError('修訂來源已變更。')
        from dwg_semantic.modeling.slab_local import changed_stair_targets, refresh_stair_owner_mirrors
        historical=_read(job/'decisions.json')
        if not draft_only and changed_stair_targets(historical,edited):
            from dwg_semantic.modeling.change_impact import assess_reuse
            authenticated,_=measured('stair_owner_history_authentication',assess_reuse,job)
            if authenticated['eligible']:
                edited=refresh_stair_owner_mirrors(historical,edited,patch_context['classification'],document=patch_context['document'])
    if additive_scope is not None:
        from dwg_semantic.modeling.additive_revision import prepare_scope
        if edited is None:edited=_read(job/'decisions.json')
        edited['additive_revision']=prepare_scope(job,_read(Path(additive_scope)),_read(job/'document.json'))
        force_full=True
    from dwg_semantic.modeling.change_impact import assess_reuse
    from dwg_semantic.geometry.intent_impact import patch_impact
    prior_decisions=_read(job/'decisions.json')
    impact=patch_impact(job,prior_decisions,edited if edited is not None else prior_decisions,patch_changes)
    if draft_only:
        if _source_freshness(_read(job/'document.json')):raise WorkflowError('修訂來源已變更。')
        reuse={'eligible':False,'reasons':['explicit_draft_only_no_geometry_qualification'],'changes':[]}
        edited=deepcopy(edited if edited is not None else prior_decisions)
        from dwg_semantic.geometry.assembly_contract import DERIVED_FIELDS
        for name in (*DERIVED_FIELDS,'confirmation'):
            edited.pop(name,None)
    else:
        reuse, _ = measured('revision_change_assessment', assess_reuse, job,
            decisions=edited, allow_explanations=True, changes=patch_changes, allow_opening_height=True,allow_slab_changes=True)
    from dwg_semantic.geometry.fixed_rules import FIXED
    if (not (job / 'opening-base-model.plan.json').is_file() and
        (edited if edited is not None else _read(job / 'decisions.json')).get('modeling_standard') != FIXED):
        reuse['eligible'] = False
        reuse['reasons'].append('revision_fixed_standard_adoption_requires_full_review')
        reuse['changes'].append({'kind':'rules_precision_generator','field':'modeling_standard'})
    reuse_physical = reuse['eligible'] and not force_full
    full_cut_decisions=None
    if force_full and reuse['eligible']and reuse.get('opening_height',{}).get('rc_cut_replay'):
        from dwg_semantic.modeling.opening_height import prepare_full_cut_targets
        from dwg_semantic.recognition.job_context import load_job_context
        context_for_cut=patch_context if edited is not None else load_job_context(job,require_decisions=True,include_classification=True)
        full_cut_decisions=edited if edited is not None else deepcopy(context_for_cut['decisions'])
        prepare_full_cut_targets(context_for_cut['document'],context_for_cut['classification'],full_cut_decisions,
            _read(job/'model.plan.json'),reuse['opening_height'])
    import uuid
    final_destination=destination
    destination=destination.parent/('.'+destination.name+'.staging-'+uuid.uuid4().hex)
    destination.mkdir(parents=True)
    for name in ("document.json", "classification.json", "decisions.json", "rules.json", "layers.json", "job.json"):
        shutil.copy2(job / name, destination / name)
    if (job/'source-composites.json').is_file():
        shutil.copy2(job/'source-composites.json',destination/'source-composites.json')
    copy_job_rule_snapshots(job, destination)
    if edited is not None:
        _write(destination/'decisions.json', edited)
    if decisions_patch is not None:
        _write(destination/'decision-edit.json', patch_document)
    elif full_cut_decisions is not None:
        _write(destination/'decisions.json',full_cut_decisions)
    if reuse_physical:
        # Preserve authenticated artifacts, without copying approval or receipts.
        from dwg_semantic.modeling.replay_base import REPLAY_BASE_FILE
        from dwg_semantic.core.workflow_io import evidence_hashes
        previous = _read(job / 'review.json')
        sidecars = ({REPLAY_BASE_FILE} & previous['input_hashes'].keys()) | evidence_hashes(job / 'model.plan.json').keys()
        for name in {'model.plan.json', *sidecars, *previous.get('presentation_hashes', {})}:
            if Path(name).name != name or (job / name).resolve().parent != job:
                raise WorkflowError('認證產物路徑無效。')
            shutil.copy2(job / name, destination / name)
        if (job / 'presentation-files.json').is_file():
            shutil.copy2(job / 'presentation-files.json', destination / 'presentation-files.json')
    # These are disposable exact-input computations, never approval records.
    # Every entry includes the runtime and complete stage inputs in its key.
    if (job / '.review-cache').is_dir() and not force_full and not draft_only:
        shutil.copytree(job / '.review-cache', destination / '.review-cache')
    if (job / "prepared-plan.json").is_file() and not draft_only:
        shutil.copy2(job / "prepared-plan.json", destination / "prepared-plan.json")
    generated_base = ((job/'prepared-building-base.plan.json').is_file() and
                      _read(job/'prepared-building-base.plan.json').get('assembly_recipe') is not None)
    if (job / "prepared-building-base.plan.json").is_file() and (not generated_base or reuse_physical) and not draft_only:
        shutil.copy2(job / "prepared-building-base.plan.json", destination / "prepared-building-base.plan.json")
    if (job / "base-model.plan.json").is_file():
        from dwg_semantic.core.workflow_io import copy_model_evidence
        for name in ("base-model.plan.json", "base-origin.json"):
            shutil.copy2(job / name, destination / name)
        copy_model_evidence(job / "base-model.plan.json", destination)
    if (job/'opening-base-model.plan.json').is_file():
        from dwg_semantic.core.workflow_io import copy_model_evidence
        for name in ('opening-base-model.plan.json','opening-base-origin.json'):
            shutil.copy2(job/name,destination/name)
        copy_model_evidence(job / 'opening-base-model.plan.json', destination)
        from dwg_semantic.modeling.replay_base import REPLAY_BASE_FILE
        if (job/REPLAY_BASE_FILE).is_file() and not (destination/REPLAY_BASE_FILE).is_file():
            shutil.copy2(job/REPLAY_BASE_FILE,destination/REPLAY_BASE_FILE)
    elif not reuse_physical:
        from dwg_semantic.geometry.modeling_standard import seed_standard
        revised_decisions = _read(destination / 'decisions.json')
        seed_standard(revised_decisions)
        _write(destination / 'decisions.json', revised_decisions)
    info = _read(destination / "job.json")
    info.update(parent_job=str(job), created_utc=_now())
    if not (job/'opening-base-model.plan.json').is_file() and not reuse_physical:
        info['modeling_standard'] = revised_decisions['modeling_standard']
    _write(destination / "job.json", info)
    if decisions_patch is not None:
        from dwg_semantic.core.decision_audit import audit_record, begin_record
        revision_audit=audit_record(patch_document,patch_changes,
            prior_sha256=patch_document['expected_decisions_file_sha256'],
            result_sha256=digest_file(destination/'decisions.json'),operation='revise',parent_job=job)
        begin_record(destination,revision_audit)
    if original_hashes!={p.name:digest_file(p) for p in job.glob('*.json') if p.is_file()}:
        raise WorkflowError('原工作在修訂複製期間已改變；保留暫存，未發布新版本。')
    if edited is not None and _source_freshness(_read(job/'document.json')):raise WorkflowError('修訂發布前來源已變更。')
    destination.rename(final_destination)
    destination=final_destination
    if draft_only:
        result={'status':'draft_revision_created_review_required','job':str(destination),
            'draft_only':True,'patch_impact':impact,'approval_granted':False,'previous_approval_transferred':False,
            'base_written':False,'geometry_recomputed':False,'native_validation_performed':False,
            'next_step':'source-report --underside; edit-decisions until complete; prepare-base --output <new-job>/prepared-building-base.plan.json; review'}
        if decisions_patch is not None:
            from dwg_semantic.core.decision_audit import finish_record, record_path
            finish_record(record_path(destination,revision_audit),revision_audit)
            result.update(edit_id=revision_audit['edit_id'],audit_file=str(record_path(destination,revision_audit)))
        return result
    revision_error=None
    try:
        if generated_base and not reuse_physical:
            from dwg_semantic.modeling.base_assembly import prepare_base_job
            prepare_base_job(destination,destination/'prepared-building-base.plan.json')
        from dwg_semantic.core.workflow_observation import stage_counts, work_items
        result=review_job(destination, force_full=force_full,
            _reuse_parent=job if reuse_physical else None, _prior_stage_counts=stage_counts(),
            _parent_assessment=reuse if not reuse_physical else None, _prior_work_items=work_items())
    except BaseException as error:
        revision_error=error
        raise
    finally:
        if decisions_patch is not None:
            from dwg_semantic.core.decision_audit import finish_record, record_path
            from dwg_semantic.core.decision_edit import path_state
            final_decisions=_read(destination/'decisions.json')
            revision_audit['result_decisions_file_sha256']=digest_file(destination/'decisions.json')
            revision_audit['final_path_states']=[{'path':r['path'],'state':path_state(final_decisions,r['path'])}for r in patch_changes]
            finish_record(record_path(destination,revision_audit),revision_audit,
                publication='committed'if revision_error is None else'revision_failed',error=revision_error)
    if decisions_patch is not None:
        result.update(edit_id=revision_audit['edit_id'],audit_file=str(record_path(destination,revision_audit)),
                      approval_granted=False)
    result['patch_impact']=impact
    return result


def attach_selection_openings_job(parent: Path | str, destination: Path | str, selection_path: Path | str, *,
                                  height_mm: float, base_z_mm: float = 0,
                                  opening_type: str = "opening", host_tolerance_mm: float = 1.0) -> dict:
    """Create a new reviewed revision from the active AutoCAD selection snapshot."""
    import shutil
    from dwg_semantic.geometry.openings.selection_openings import propose_selection_openings

    parent, destination = Path(parent).resolve(), Path(destination).resolve()
    selection_path = Path(selection_path).resolve()
    if destination.exists():
        raise WorkflowError("新版本資料夾已存在。")
    if destination==parent or destination in parent.parents or parent in destination.parents:
        raise WorkflowError('開口修訂須使用獨立且不互相包含的工作資料夾。')
    required = [parent / name for name in ("document.json", "classification.json", "decisions.json",
                                            "rules.json", "layers.json", "job.json", "model.plan.json")]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise WorkflowError("父工作缺少可修訂檔案：" + "；".join(missing))
    parent_review,_,approved_plan=verified_approved_parent(parent)
    if not selection_path.is_file():
        raise WorkflowError("找不到 AutoCAD 選取快照：" + str(selection_path))
    document = _read(parent / "document.json")
    decisions = _read(parent / "decisions.json")
    selection = _read(selection_path)
    model_plan = approved_plan
    existing = {str(item.get("id")) for item in decisions.get("opening_patches", []) if item.get("id")}
    try:
        proposal = propose_selection_openings(
            document, model_plan, selection, height_mm=height_mm, base_z_mm=base_z_mm,
            opening_type=opening_type, host_tolerance_mm=host_tolerance_mm,
            existing_patch_ids=existing,
        )
    except ValueError as error:
        raise WorkflowError(str(error)) from error

    destination.mkdir(parents=True)
    for name in ("document.json", "classification.json", "rules.json", "layers.json", "job.json"):
        shutil.copy2(parent / name, destination / name)
    copy_job_rule_snapshots(parent, destination)
    from dwg_semantic.core.workflow_io import copy_model_evidence
    shutil.copy2(parent/'model.plan.json',destination/'opening-base-model.plan.json')
    copy_model_evidence(parent/'model.plan.json', destination)
    if 'building_replay_base_ref' in model_plan:
        from dwg_semantic.modeling.replay_base import REPLAY_BASE_FILE
        shutil.copy2(parent/REPLAY_BASE_FILE,destination/REPLAY_BASE_FILE)
    _write(destination/'opening-base-origin.json',{'schema':'dwg-approved-opening-base-v1','parent_job':str(parent),
        'parent_review_sha256':parent_review['review_sha256'],'base_plan_file_sha256':digest_file(parent/'model.plan.json')})
    decisions.setdefault("opening_patches", []).extend(proposal["patches"])
    decisions.setdefault("opening_selection_reviews", []).append({
        "proposal_sha256": proposal["proposal_sha256"],
        "selection_snapshot_sha256": proposal["selection_snapshot_sha256"],
        "source_sha256": proposal["source_sha256"],
        "status": proposal["status"],
        "selection_handles": [item.get("handle") for item in proposal["items"]],
        "blockers": proposal["blockers"],
    })
    _write(destination / "decisions.json", decisions)
    _write(destination / "opening-selection.json", proposal)
    info = _read(destination / "job.json")
    info.update(parent_job=str(parent), created_utc=_now(), revision_kind="cad_selection_openings",
                opening_selection_proposal_sha256=proposal["proposal_sha256"])
    _write(destination / "job.json", info)
    return review_job(destination)


def doctor() -> dict:
    from dwg_semantic.intake.cad_environment import _find_autocad
    from dwg_semantic.intake.cad_reader import probe_dotnet_sdk
    from dwg_semantic.native.skp_native import Native
    core = _find_autocad()
    dotnet_probe = probe_dotnet_sdk(core)
    try:
        import shapely
        geometry_dependency = shapely.__version__
    except ImportError as error:
        geometry_dependency = str(error)
    result = {"python": sys.version.split()[0], "shapely": geometry_dependency, "rules": str(default_rules_path()), "autocad": str(core) if core else None, "dotnet": dotnet_probe["dotnet"], "sketchup": None}
    from dwg_semantic.core.validation_receipts import authority_status
    result['readiness'] = {'authority': authority_status(),
        'dotnet_sdk': dotnet_probe,
        'native': {'available': False, 'validation_scope': 'SDK_load_initialize_terminate_only',
                   'geometry_probe_performed': False, 'save_performed': False, 'fresh_read_performed': False},
        'output_write_tested': False, 'modeling_ready': None,
        'next_action': 'select-base with explicit current/intent; review <job> --summary; build requires current approval and actual output QA'}
    try:
        with Native() as native:
            result["sketchup"] = str(native.library_path)
        result['readiness']['native']['available'] = True
    except (RuntimeError, OSError, FileNotFoundError, AttributeError) as error:
        result["sketchup"] = str(error)
        result['readiness']['native']['error'] = str(error)
        result['readiness']['native']['next_action'] = 'Resolve the reported SDK load/initialization/termination error, then doctor; do not infer geometry or save permission from file discovery'
    return result


def slab_review_job(job: Path | str, output: Path | str, *, document_path: Path | None = None,
                    elevation_unit: str | None = None, boundary_layers: tuple[str, ...] = ()) -> dict:
    from dwg_semantic.recognition.slabs import prepare_slab_review, write_slab_review
    job = Path(job).resolve()
    document = _read(document_path or job / "document.json")
    classification = _read(job / "classification.json")
    issues = _source_freshness(document)
    if issues:
        raise WorkflowError("；".join(issues))
    if document.get("intake", {}).get("blockers") or document.get("intake", {}).get("units") != "mm":
        raise WorkflowError("樓板判讀需要讀取完整且已正規化為 mm 的來源。")
    existing = _read(job / "document.json")
    if existing.get("intake", {}).get("source_sha256") != document.get("intake", {}).get("source_sha256"):
        raise WorkflowError("樓板註記與平面分類必須來自相同版本的來源。")
    slab_decisions = _read(job / "decisions.json").get("slabs", {})
    if slab_decisions.get("source_sha256") not in (None, document.get("intake", {}).get("source_sha256")):
        raise WorkflowError("樓板案例覆寫與目前 DWG 來源版本不同；請重新判讀，勿沿用舊物件 ID。")
    review = prepare_slab_review(document, classification, elevation_unit=elevation_unit,
                                 boundary_layers=boundary_layers, slab_decisions=slab_decisions)
    return write_slab_review(review, output)


# Compatibility imports: historical CLI/API calls use the same sync actions.
from dwg_semantic.sync.live_workflow import _live_bridge_source, live_repair_plan_job, live_repair_apply_job


def main(argv: list[str] | None = None) -> int:
    # Windows' legacy code page cannot represent all source layer names.
    # Keep the CLI JSON protocol UTF-8 without changing the machine locale.
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,"reconfigure"):
            stream.reconfigure(encoding="utf-8",errors="backslashreplace")
    parser = argparse.ArgumentParser(description="DWG → 原圖層判讀預覽 → 使用者核定 → 原生 SKP")
    sub = parser.add_subparsers(dest="command", required=True)
    add_common_commands(sub)
    from dwg_semantic.workflow.triage_cli import add_triage_commands, run_triage_command
    add_triage_commands(sub)
    sub.add_parser('prepare-authority', help='Explicitly prepare missing private authority only; never rotate a key or sign a review')
    evidence = sub.add_parser('evidence-proposals',help='Read-only source-supported junction, host and Tag proposals; no approval')
    evidence.add_argument('job',type=Path)
    evidence.add_argument('--maximum-junction-extension-mm',type=float)
    evidence.add_argument('--maximum-host-deviation-mm',type=float)
    presentation_parser=sub.add_parser('review-presentation',help='Bind new preview files to authenticated unchanged physical review; no geometry replay')
    presentation_parser.add_argument('job',type=Path)
    presentation_parser.add_argument('--render-review',action='store_true',help='Regenerate official drawings from certified geometry only')
    presentation_parser.add_argument('--display-json',type=Path,help='Strict title/caption display contract; no physical evidence')
    sub.add_parser('change-impact-matrix',help='Executable impact/invalidation and native-observation contract')
    impact_parser=sub.add_parser('change-impact',help='Read-only authenticated reuse eligibility; never approves or observes native state')
    impact_parser.add_argument('job',type=Path)
    impact_parser.add_argument('--patch-json',type=Path,help='Preview bound patch fields, stage impact and base invalidation without executing geometry')
    impact_parser.add_argument('--native-state-changed',action='store_true',help='Require fresh CAD/SKP observation instead of recipe reuse')
    monitor = sub.add_parser('monitor',help='Explicit intervention/check spans, attempt counts and timing summary')
    monitor.add_argument('monitor_args',nargs=argparse.REMAINDER)
    base = sub.add_parser('prepare-base', help='Assemble source-bound pre-RC building base through the existing engines; no approval')
    base.add_argument('job', type=Path)
    base.add_argument('--output', type=Path, required=True)
    base.add_argument('--composites-json', type=Path)
    base.add_argument('--rerun-reason',help='Explicit reason to recompute unchanged blocked inputs')
    slabs = sub.add_parser("slab-review", help="Review RC slab extent, annotations, openings and level changes without editing a saved model")
    slabs.add_argument("job", type=Path)
    slabs.add_argument("--output", type=Path, required=True)
    slabs.add_argument("--document", type=Path, help="Optional fresh annotation extraction from the same source version")
    slabs.add_argument("--elevation-unit", choices=["mm", "cm", "m"], help="Confirmed annotation unit; separate from CAD XY units")
    slabs.add_argument("--boundary-layer", action="append", default=[], help="Repeat for source layers interpreted as exterior boundary evidence")
    slabs.add_argument("--propose", action="store_true", help="Trace slab perimeters and write numbered draft decisions")
    proposal = sub.add_parser("propose-slab", help="Trace slab perimeters and inventory openings and drop zones")
    proposal.add_argument("job", type=Path)
    proposal.add_argument("--output", type=Path, required=True)
    previews = sub.add_parser("render-preview", help="Render draft plan overlay and optional 3D white model")
    previews.add_argument("job", type=Path)
    previews.add_argument("--output", type=Path, required=True)
    previews.add_argument("--3d", dest="white_3d", action="store_true", help="Render the current assembled plan in isometric view")
    previews.add_argument("--hide-overhead", action="store_true", help="Omit overhead slabs from the 3D preview")
    attach = sub.add_parser("slab-attach", help="Prepare a separate RC slab revision from an approved building base; does not approve or write SKP")
    attach.add_argument("parent_job", type=Path)
    attach.add_argument("--to", type=Path, required=True)
    attach.add_argument("--slab-decisions", type=Path, required=True)
    attach.add_argument("--document", type=Path, help="Fresh annotations from exactly the same DWG version")
    intake = sub.add_parser("inspect", help="Read DWG/DXF/normalized JSON and prepare a review")
    intake.add_argument("source", type=Path)
    intake.add_argument("--job", type=Path, required=True)
    intake.add_argument("--rules", type=Path)
    intake.add_argument("--profile", type=Path)
    intake.add_argument("--source-profile", help="Explicit immutable organization/profile@version from the source convention library")
    intake.add_argument("--profile-library", type=Path, help="Library directory; requires --source-profile")
    intake.add_argument("--unit")
    intake.add_argument("--backend", default="auto")
    intake.add_argument("--recognition-decisions", type=Path, help="Previously accepted source-bound semantic system choices and bounded repair settings")
    profiles = sub.add_parser("profiles", help="List/add/show immutable source profiles or verify frozen job rules")
    profiles.add_argument("profile_args", nargs=argparse.REMAINDER)
    regression=sub.add_parser("recognition-check",help="Compare automatic recognition with a source-bound reviewed case reference")
    regression.add_argument("job",type=Path)
    regression.add_argument("--reference",type=Path,required=True)
    regression.add_argument("--output",type=Path,required=True)
    source_revision=sub.add_parser('revise-source',help='Extract current source and revise authenticated historical source domains')
    source_revision.add_argument('job',type=Path)
    source_revision.add_argument('--to',type=Path,required=True)
    source_revision.add_argument('--source',type=Path,required=True)
    source_revision.add_argument('--backend',choices=['auto','autocad','json'],default='auto')
    source_revision.add_argument('--unit')
    source_revision.add_argument('--force-full',action='store_true')
    review = sub.add_parser("review", help="Rebuild candidate geometry and preview after decision edits")
    review.add_argument("job", type=Path)
    review.add_argument("--prepared-plan", type=Path, help="Source-bound assembled contours from a measured geometry solver")
    review.add_argument("--prepared-base-plan", type=Path, help="Source-bound building contours before slab fitting; compose current RC decisions and independently validate")
    review.add_argument('--rerun-reason',help='Explicit reason to recompute unchanged blocked inputs')
    review.add_argument('--force-full',action='store_true',help='Calculate the complete review for a physical equivalence comparison')
    approve = sub.add_parser("approve", help="Record the user's actual explicit confirmation of one review")
    approve.add_argument("job", type=Path)
    approve.add_argument("--confirmation", required=True)
    approve.add_argument("--review-sha256", required=True)
    approve.add_argument("--approved-by", default="user")
    build = sub.add_parser("build", help="Write and reopen the exact approved geometry")
    build.add_argument("job", type=Path)
    build.add_argument("--output", type=Path)
    revise = sub.add_parser("revise", help="Copy inputs to a new version without carrying old approval")
    revise.add_argument("job", type=Path)
    revise.add_argument("--to", type=Path, required=True)
    revise.add_argument('--decisions-patch',type=Path,help='Source/version-bound structured edits applied before base preparation and review')
    revise.add_argument('--patch-json',type=Path,dest='decisions_patch',help='Alias for --decisions-patch; accepts a bound decision draft')
    revise.add_argument('--draft-only',action='store_true',help='Publish only an unapproved input revision; no base, review, receipt or native work')
    revise.add_argument('--force-full',action='store_true',help='Use the full revision path instead of authenticated explanation reuse')
    revise.add_argument('--additive-scope-json',type=Path,help='Explicit adopted saved-copy base, protected originals and added material candidates; never live apply')
    openings = sub.add_parser("opening-selection-attach", help="Create a reviewed opening revision from a read-only AutoCAD Pickfirst snapshot")
    openings.add_argument("parent_job", type=Path)
    openings.add_argument("--selection-json", type=Path, required=True)
    openings.add_argument("--to", type=Path, required=True)
    openings.add_argument("--height-mm", type=float, required=True)
    openings.add_argument("--base-z-mm", type=float, default=0)
    openings.add_argument("--opening-type", choices=["opening", "door", "window"], default="opening")
    openings.add_argument("--host-tolerance-mm", type=float, default=1.0)
    live_install = sub.add_parser("live-install", help="Install the narrow active-model repair bridge; takes effect after SketchUp restarts")
    live_install.add_argument("--sketchup-version", help="Install only one detected version, for example 2021")
    live_status_parser = sub.add_parser("live-status", help="Check the purpose-built active-model repair bridge")
    live_status_parser.add_argument("--port", type=int, default=51236)
    live_plan = sub.add_parser("live-repair-plan", help="Plan a bounded repair against the active SketchUp model without writing it")
    live_plan.add_argument("job", type=Path)
    live_plan.add_argument("--selection-json", type=Path)
    live_plan.add_argument("--action", choices=["cut_opening", "add_missing", "replace_from_cad", "remove_wrong"], required=True)
    live_plan.add_argument("--output", type=Path, required=True)
    live_plan.add_argument("--height-mm", type=float)
    live_plan.add_argument("--base-z-mm", type=float)
    live_plan.add_argument("--category", choices=["architectural_wall", "structural_wall", "column", "curtain", "curtain_accessory"])
    live_plan.add_argument("--tag")
    live_plan.add_argument("--opening-type", choices=["opening", "door", "window"], default="opening")
    live_plan.add_argument("--target-entity-id", action="append", default=[])
    live_plan.add_argument("--port", type=int, default=51236)
    live_plan.add_argument('--live-cad-geometry',action='store_true')
    live_plan.add_argument('--auto-match-position',action='store_true')
    live_plan.add_argument('--wall-system-scope-json',type=Path,help='Explicit per-handle wall/cavity/opening/reference roles and user scope quote')
    live_apply = sub.add_parser("live-repair-apply", help="Apply one hash-confirmed repair to the active model as a single Undo operation")
    live_apply.add_argument("plan", type=Path)
    live_apply.add_argument("--confirm-sha256", required=True)
    live_apply.add_argument("--receipt", type=Path)
    live_apply.add_argument("--port", type=int, default=51236)
    live_apply.add_argument('--current-selection-json',type=Path)
    for command_parser in sub.choices.values():
        command_parser.add_argument('--summary',action='store_true',help='Print compact metadata; retain complete result files')
    args = parser.parse_args(argv)
    try:
        if args.command in COMMON_COMMANDS:
            result = run_common_command(args, doctor=doctor, workflow="initial")
        elif args.command in ('triage', 'schema', 'batch-decide', 'underside-project', 'profile'):
            result = run_triage_command(args)
            if isinstance(result, str):
                print(result, end='')
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        elif args.command == 'prepare-authority':
            from dwg_semantic.core.validation_receipts import authority_status
            result = authority_status(prepare=True)
            if args.summary and result['status'] == 'blocked':
                result['recovery_command'] = result['authority'].pop('recovery_command')
        elif args.command == 'monitor':
            from dwg_semantic.core.run_monitor import main as monitor_main
            return monitor_main(args.monitor_args)
        elif args.command=='review-presentation':
            from dwg_semantic.modeling.presentation_review import review_presentation
            result=review_presentation(args.job,render=args.render_review,display_json=args.display_json)
        elif args.command=='change-impact-matrix':
            from dwg_semantic.geometry.intent_impact import impact_matrix
            result=impact_matrix()
        elif args.command=='change-impact':
            from dwg_semantic.modeling.change_impact import assess_reuse, preview_patch
            if args.patch_json is not None:
                if args.native_state_changed:raise WorkflowError('patch preview不可合併native-state-changed；請分別檢查。')
                result=preview_patch(args.job,args.patch_json)
            else:
                result,_=assess_reuse(args.job,allow_explanations=True,allow_preview=True,allow_opening_height=True,allow_slab_changes=True,
                                     native_state_changed=args.native_state_changed)
                result['status']='reuse_eligible_requires_new_review_binding'if result['eligible'] else 'review_required'
        elif args.command == 'evidence-proposals':
            from dwg_semantic.recognition.evidence_proposals import propose_job
            result = propose_job(args.job,maximum_junction_extension_mm=args.maximum_junction_extension_mm,
                maximum_host_deviation_mm=args.maximum_host_deviation_mm)
        elif args.command == 'prepare-base':
            from dwg_semantic.modeling.base_assembly import prepare_base_job
            result = prepare_base_job(args.job,args.output,composites=args.composites_json,**({'rerun_reason':args.rerun_reason}if args.rerun_reason is not None else{}))
        elif args.command == "propose-slab" or (args.command == "slab-review" and args.propose):
            from dwg_semantic.modeling.slab_proposal import propose_slab_job
            options = (dict(document_path=args.document, elevation_unit=args.elevation_unit, boundary_layers=args.boundary_layer)
                       if args.command == "slab-review" else {})
            result = propose_slab_job(args.job, args.output, **options)
        elif args.command == "render-preview":
            from dwg_semantic.modeling.plan_previews import render_preview_job
            result = render_preview_job(args.job, args.output, white_3d=args.white_3d, hide_overhead=args.hide_overhead)
        elif args.command == "slab-review":
            result = slab_review_job(args.job, args.output, document_path=args.document, elevation_unit=args.elevation_unit, boundary_layers=tuple(args.boundary_layer))
        elif args.command == "slab-attach":
            result = attach_slab_job(args.parent_job,args.to,args.slab_decisions,document_path=args.document)
        elif args.command == "inspect":
            result = inspect_source(args.source, args.job, rules=args.rules, profile=args.profile, unit=args.unit, backend=args.backend, recognition_decisions=args.recognition_decisions, source_profile=args.source_profile, profile_library=args.profile_library)
        elif args.command == "profiles":
            from dwg_semantic.recognition.source_profiles import main as profiles_main
            return profiles_main(args.profile_args)
        elif args.command == "recognition-check":
            result=recognition_check_job(args.job,args.reference,args.output)
        elif args.command == 'revise-source':
            result=revise_source_job(args.job,args.to,args.source,backend=args.backend,unit=args.unit,force_full=args.force_full)
        elif args.command == "review":
            result = review_job(args.job, prepared_plan=args.prepared_plan, prepared_base_plan=args.prepared_base_plan,
                                force_full=args.force_full,**({'rerun_reason':args.rerun_reason}if args.rerun_reason is not None else{}))
        elif args.command == "approve":
            result = approve_job(args.job, confirmation=args.confirmation, expected_review=args.review_sha256, approved_by=args.approved_by)
        elif args.command == "build":
            result = build_job(args.job, args.output)
        elif args.command == "revise":
            result = revise_job(args.job, args.to, decisions_patch=args.decisions_patch, force_full=args.force_full, additive_scope=args.additive_scope_json, draft_only=args.draft_only)
        elif args.command == "opening-selection-attach":
            result = attach_selection_openings_job(
                args.parent_job, args.to, args.selection_json,
                height_mm=args.height_mm, base_z_mm=args.base_z_mm,
                opening_type=args.opening_type, host_tolerance_mm=args.host_tolerance_mm,
            )
        elif args.command == "live-install":
            from dwg_semantic.native.sketchup_live import install_live_bridge
            result = install_live_bridge(_live_bridge_source(), sketchup_version=args.sketchup_version)
        elif args.command == "live-status":
            from dwg_semantic.native.sketchup_live import live_status
            result = live_status(port=args.port)
        elif args.command == "live-repair-plan":
            result = live_repair_plan_job(
                args.job, args.output, action=args.action,
                selection_path=args.selection_json,
                height_mm=args.height_mm, base_z_mm=args.base_z_mm,
                category=args.category, tag=args.tag, opening_type=args.opening_type,
                target_entity_ids=args.target_entity_id, port=args.port,
                live_cad_geometry=args.live_cad_geometry,auto_match_position=args.auto_match_position,
                wall_system_scope_path=args.wall_system_scope_json,
            )
        else:
            result = live_repair_apply_job(
                args.plan, confirmation_sha256=args.confirm_sha256,
                receipt_path=args.receipt, port=args.port,current_selection_path=args.current_selection_json,
            )
        from dwg_semantic.core.command_summary import summarize
        result_job = args.to if args.command in ('revise','revise-source') else getattr(args, 'job', None)
        if result_job and args.command in ('review', 'review-presentation', 'revise', 'revise-source') and result.get('review_sha256'):
            from dwg_semantic.modeling.review_proof import _proof
            from dwg_semantic.core.validation_receipts import validation_status
            actual_review = _read(Path(result_job) / 'review.json')
            status = result.get('validation_receipt') or validation_status(result_job, 'full-review', _proof(Path(result_job), actual_review))
            result = {**result, 'validation_receipt': status}
        compact_artifact_commands = {"dwg-slab-proposal-v1", "dwg-job-preview-v1"}
        if args.summary and result.get("schema") not in compact_artifact_commands:
            result = summarize(result, result_job)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get("status") in {"blocked","fail","error"} else 0
    except (WorkflowError, ValueError, RuntimeError, FileNotFoundError, ImportError, OSError) as error:
        if args.command == 'batch-decide' and args.summary:
            issues = error.issues if isinstance(error, WorkflowError) else None
            result = {'status': 'error', 'message': str(error)[:600], 'issue_count': len(issues or [])}
        else:
            result = error.as_dict() if isinstance(error, WorkflowError) else {'status': 'error', 'message': str(error)}
        print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
        return 2


def attach_slab_job(parent_job, destination, slab_decisions_path, *, document_path=None):
    return _attach_slab_job(parent_job, destination, slab_decisions_path, document_path=document_path, review_job=review_job)


def revise_source_job(job, destination, source, *, backend='auto', unit=None, force_full=False):
    return _revise_source_job(job, destination, source, backend=backend, unit=unit, force_full=force_full, review_job=review_job)

if __name__ == "__main__":
    raise SystemExit(main())

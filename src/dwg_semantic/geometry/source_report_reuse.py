"""Reuse diagnostic report bytes only with complete current dependencies.

This is not an approval/geometry receipt or a cache service. Legacy reports
without this binding remain inspectable but cannot drive this read path.
"""
import hashlib
import json
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as digest
from dwg_semantic.core.workflow_io import _read
from dwg_semantic.recognition.source_entities import entity_key, model_entities


def load_report_sources(report_dir, job_dir=None):
    """Load direct source rows in report order from an embedded or referenced inventory."""
    report_dir = Path(report_dir)
    payload = _read(report_dir / 'sources.json')
    if isinstance(payload.get('sources'), list):
        return payload['sources']
    if (payload.get('schema'), payload.get('mode'), payload.get('document')) != (
            'dwg-source-ref-v1', 'job_document_ref', 'document.json'):
        raise WorkflowError('來源報告圖元清單格式無效。')

    if job_dir is None:
        manifest = report_dir / 'source-report.json'
        document = _read(manifest).get('artifacts', {}).get('document') if manifest.is_file() else None
        job_dir = Path(document).parent if document else report_dir.parent
    path = Path(job_dir) / 'document.json'
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise WorkflowError(f'無法讀取來源報告所參照的工作文件：{path}') from error
    if hashlib.sha256(raw).hexdigest() != payload.get('document_sha256'):
        raise WorkflowError('來源報告的 document.json SHA-256 不符。')
    try:
        document = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise WorkflowError(f'來源報告所參照的工作文件格式無效：{path}') from error

    by_id = {entity_key(row): row for row in model_entities(document)}
    refs = payload.get('source_refs')
    if not isinstance(refs, list) or len(refs) != payload.get('source_count') or len(refs) != len(by_id):
        raise WorkflowError('來源報告的圖元識別清單與工作文件不符。')
    sources = []
    for index, ref in enumerate(refs):
        if not isinstance(ref, dict) or ref.get('record_index') != index:
            raise WorkflowError('來源報告的圖元索引無效。')
        source_id = ref.get('source_entity_id')
        if not isinstance(source_id, str) or source_id not in by_id:
            raise WorkflowError('來源報告的圖元識別無效。')
        sources.append(by_id.pop(source_id))
    return sources


def bind_report(report, context, output):
    from dwg_semantic.recognition.job_context import job_input_binding
    output=Path(output)
    report['reuse_binding']={'schema':'dwg-source-report-binding-v1',
        **job_input_binding(context),
        'artifact_hashes':{p.name:digest_file(p)for p in output.iterdir()if p.is_file() and p.name!='source-report.json'}}
    report['report_digest']=digest(report)


def read_report(context, path, *, _underside_only=False):
    from dwg_semantic.core.runtime_hashes import _runtime_digest
    path=Path(path).resolve()
    if path.is_dir():path=path/'source-report.json'
    report=_read(path)
    blocked=report.get('schema')=='dwg-underside-blocked-result-v1'
    binding=report.get('reuse_binding')
    def reject(reason):
        next_step=('請用 prepare-base 的必要精確檢查重新取得當版草案。' if blocked else '請用 source-report 另建當版報告。')
        raise WorkflowError('來源報告不可安全重用：'+reason+'；'+next_step,
            issues=[{'code':'source_report_reuse_invalid','state':'error','detail':reason}])
    if blocked and not _underside_only:reject('blocked_diagnostic_is_not_a_source_report')
    if not isinstance(binding,dict)or binding.get('schema')!='dwg-source-report-binding-v1':
        reject('missing_reliable_binding')
    if report.get('report_digest')!=digest({k:v for k,v in report.items()if k!='report_digest'}):reject('report_changed')
    if report.get('selection',{}).get('filtered'):
        reject('filtered_report_cannot_supply_whole_inventory')
    if binding.get('source_version_sha256')!=context['view']['source_version_sha256']:reject('source_version_changed')
    if binding.get('runtime_sha256')!=_runtime_digest():reject('runtime_changed')
    if binding.get('input_file_hashes')!=context['view']['file_hashes']:reject('job_inputs_changed')
    from dwg_semantic.recognition.job_context import verify_report_inputs
    try:
        verify_report_inputs(context)
    except WorkflowError:
        reject('job_inputs_changed')
    artifacts=binding.get('artifact_hashes')
    required={'underside-diagnostics.json','underside-draft.json'} if blocked else {'candidates.json','issues.json'}
    if not isinstance(artifacts,dict)or not required<=artifacts.keys():reject('artifact_binding_missing')
    for name,expected in artifacts.items():
        target=path.parent/name
        if Path(name).name!=name or not target.is_file()or digest_file(target)!=expected:reject('artifact_changed:'+name)
    if blocked:
        for name,expected in artifacts.items():
            if digest_file(path.parent/name)!=expected:reject('artifact_changed_during_read:'+name)
        if _read(path)!=report:reject('report_changed_during_read')
        return {'underside':_read(path.parent/'underside-diagnostics.json')}
    classification=context['classification']
    if 'queried-classification.json'in artifacts:classification=_read(path.parent/'queried-classification.json')
    base=_read(path.parent/'diagnostic-base.plan.json')if 'diagnostic-base.plan.json'in artifacts else None
    slabs=_read(path.parent/'diagnostic-slabs.json')if 'diagnostic-slabs.json'in artifacts else None
    # Current preflight is recalculated cheaply, not replayed as a historical issue.
    details=_read(path.parent/'issues.json')
    issues=[r for r,o in zip(details['raw_issues'],details['issue_origins'])if o.get('kind')!='current_preflight']
    for name,expected in artifacts.items():
        if not(path.parent/name).is_file()or digest_file(path.parent/name)!=expected:reject('artifact_changed_during_read:'+name)
    if _read(path)!=report:reject('report_changed_during_read')
    underside=_read(path.parent/'underside-diagnostics.json') if 'underside-diagnostics.json' in artifacts else None
    observation=(underside or {}).get('observed_base')
    if observation and (not Path(observation['path']).is_file() or digest_file(Path(observation['path']))!=observation['sha256']):
        reject('observed_building_base_changed')
    return {'report':report,'classification':classification,'base':base,'slabs':slabs,'issues':issues,'underside':underside}

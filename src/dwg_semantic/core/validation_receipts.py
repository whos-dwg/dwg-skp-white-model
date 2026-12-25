"""Local authenticated calculation receipts; never approval or native state.

The authority key stays outside a job and its portable source JSON. A copied,
forged, missing or stale receipt falls back to the real calculation. Receipts
do not bypass source freshness checks, review approval, or saved-file QA.
"""
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from dwg_semantic.core.workflow_io import _read, _write


_AUTHORITY_RECOVERY_COMMAND = (
    "$env:DWG_SKP_AUTHORITY_DIR = Join-Path $PWD.Path '.dwg-skp-validation-authority/recovery'; "
    "New-Item -ItemType Directory -Force -Path $env:DWG_SKP_AUTHORITY_DIR | Out-Null; "
    r".\.venv\Scripts\python.exe skills\dwg-layered-skp\scripts\dwg_to_skp.py prepare-authority --summary"
)


def _bytes(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')


def _authority_override():
    return os.environ.get('DWG_SKP_AUTHORITY_DIR') or os.environ.get('DWG_SKP_VALIDATION_AUTHORITY')


def authority_directory():
    """Preferred per-user state, or an explicitly configured private directory."""
    override = _authority_override()
    if override:
        path = Path(override)
        if not path.is_absolute():
            raise ValueError('authority override must be an absolute private directory')
        return path
    if os.name == 'nt':
        root = Path(os.environ['LOCALAPPDATA']) if os.environ.get('LOCALAPPDATA') else Path.home() / 'AppData' / 'Local'
    else:
        state = os.environ.get('XDG_STATE_HOME')
        root = Path(state) if state and Path(state).is_absolute() else Path.home() / '.local' / 'state'
    if not root.is_absolute():
        raise ValueError('user state directory must be absolute')
    return root / 'dwg-skp' / 'validation-authority'


def _workspace_authority(preferred):
    cwd = Path.cwd()
    workspace = next((path for path in (cwd, *cwd.parents) if (path / '.git').exists()), None)
    if workspace is None:
        job = next((path for path in (cwd, *cwd.parents) if (path / 'job.json').is_file()), None)
        workspace = job.parent if job is not None else cwd
    scope = hashlib.sha256(os.fsencode(os.path.normcase(preferred))).hexdigest()[:24]
    return workspace / '.dwg-skp-validation-authority' / scope


def _status(code, *, valid=False, error=None):
    result = {'valid': valid, 'code': code}
    if not valid:
        if code.startswith('authority_'):
            action = ('若既有金鑰的讀寫權限無法恢復，請在專案根目錄的 PowerShell 執行復原命令，'
                '透過 DWG_SKP_AUTHORITY_DIR 準備私有金鑰，再執行 review <job> --force-full --summary。')
            result['recovery_command'] = _AUTHORITY_RECOVERY_COMMAND
        elif code in ('receipt_record_read_unavailable', 'receipt_record_write_unavailable'):
            access = '讀取' if code == 'receipt_record_read_unavailable' else '寫入'
            action = ('先恢復 <job>/.validation-receipts 的' + access + '權限與位置可用性，'
                '再執行 review <job> --force-full --summary 重新驗證；不要在權限未修復時反覆全 review。')
        else:
            action = '先執行 review <job> --force-full --summary 重新驗證當版輸入；不要手改或重簽舊 receipt。'
        result['next_action'] = action
    if error is not None:
        result['errno'] = error.errno
    return result


def _key_at(directory, create, job, *, workspace=False):
    if job is not None and directory.resolve().is_relative_to(Path(job).resolve()):
        return None, _status('authority_inside_job_refused')
    path = directory / 'key-v1'
    if create:
        try:
            # Inherit the local workspace ACL on Windows so the sandbox
            # identity can read a key it created.
            mode = 0o777 if workspace and os.name == 'nt' else 0o700
            directory.mkdir(mode=mode, parents=True, exist_ok=True)
        except OSError as error:
            return None, _status('authority_key_create_unavailable', error=error)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(secrets.token_bytes(32))
        except FileExistsError:
            pass  # Never rotate/overwrite an existing or malformed key.
        except OSError as error:
            return None, _status('authority_key_create_unavailable', error=error)
    try:
        value = path.read_bytes()
    except FileNotFoundError as error:
        return None, _status('authority_key_missing', error=error)
    except OSError as error:
        return None, _status('authority_key_read_unavailable', error=error)
    if len(value) != 32:
        return None, _status('authority_key_invalid')
    return value, _status('authority_available', valid=True)


def _key_result(create=False, *, job=None, prepare_fallback=False):
    directory = None
    try:
        directory = authority_directory().resolve()
        key, status = _key_at(directory, False, job)
        explicit = _authority_override()
        code = status['code']
        if code not in {'authority_key_missing', 'authority_key_read_unavailable'}:
            return key, status, directory
        if not explicit:
            fallback = _workspace_authority(directory).resolve()
            local_key, local_status = _key_at(fallback, False, job)
            if local_key is not None or (code == 'authority_key_missing' and
                    local_status['code'] not in {'authority_key_missing', 'authority_inside_job_refused'}):
                return local_key, local_status, fallback
        if create:
            key, status = _key_at(directory, True, job)
            if status['code'] == 'authority_key_create_unavailable' and prepare_fallback and not explicit:
                directory = fallback
                key, status = _key_at(directory, True, job, workspace=True)
        return key, status, directory
    except (ValueError, RuntimeError):
        return None, _status('authority_location_invalid'), directory
    except OSError as error:
        return None, _status('authority_location_unavailable', error=error), directory


def _key(create=False):
    return _key_result(create)[0]


def authority_status(*, prepare=False):
    """Inspect private authority, or explicitly create only missing state.

    No receipts are signed here. Existing valid/invalid keys are never replaced;
    availability is a key read, not proof that a later receipt can be written.
    """
    key, status, directory = _key_result()
    missing_before = status['code'] == 'authority_key_missing'
    if prepare and missing_before:
        key, status, directory = _key_result(create=True, prepare_fallback=True)
    result = {'schema': 'dwg-authority-readiness-v1', 'directory': str(directory) if directory else None,
        'status': 'ready' if key is not None else 'blocked', 'authority': status,
        'validation_scope': 'private_key_read_and_length_only',
        'receipt_write_tested': False, 'output_write_tested': False,
        'approval_granted': False, 'existing_key_overwritten': False}
    if not prepare and status['code'] == 'authority_key_missing':
        result['next_action'] = 'prepare-authority; then review <job> --force-full --summary'
    elif key is None:
        result['next_action'] = status['next_action']
    elif prepare and missing_before:
        result['next_action'] = 'New private key prepared: review <job> --force-full --summary for current-runtime certification; never re-sign old reviews; output/native QA still required'
    else:
        result['next_action'] = 'diagnose <job> --summary; retain/check existing current-input certification; eligible presentation uses review-presentation <job> --summary; full review only if certification is missing/invalid or inputs drift; never re-sign old reviews'
    return result


def validation_status(job, kind, payload):
    """Read-only diagnostic; contains neither key bytes nor MAC values."""
    if kind != 'full-review':
        from dwg_semantic.core.review_cache import current_cache
        if getattr(current_cache(), 'force_full', False):
            return _status('forced_full_calculation')
    try:
        record=_read(Path(job)/'.validation-receipts'/(kind+'.json'))
    except FileNotFoundError as error:
        return _status('receipt_record_missing', error=error)
    except OSError as error:
        return _status('receipt_record_read_unavailable', error=error)
    except (ValueError, TypeError):
        return _status('receipt_record_invalid')
    body={'kind':kind,'payload':payload}
    if not isinstance(record, dict) or not isinstance(record.get('mac'), str):
        return _status('receipt_record_invalid')
    if record.get('body') != body:
        return _status('receipt_payload_mismatch')
    key, status, _ = _key_result(job=job)
    if key is None:
        return status
    try:
        matched = hmac.compare_digest(record['mac'], hmac.new(key, _bytes(body), hashlib.sha256).hexdigest())
    except (ValueError, TypeError):
        return _status('receipt_record_invalid')
    return _status('authenticated' if matched else 'receipt_mac_mismatch', valid=matched)


def valid(job, kind, payload):
    return validation_status(job, kind, payload)['valid']


def record(job, kind, payload, *, _rollback=None):
    key,status,_=_key_result(create=True,job=job)
    if key is None:return status
    body={'kind':kind,'payload':payload}
    try:
        path=Path(job)/'.validation-receipts'/(kind+'.json')
        value={'body':body,'mac':hmac.new(key,_bytes(body),hashlib.sha256).hexdigest()}
        if _rollback is not None:
            from dwg_semantic.core.decision_audit import atomic_bytes, encoded
            from dwg_semantic.core.issues import WorkflowError
            before = path.read_bytes() if path.is_file() else None
            content = encoded(value)
            def verify_receipt():
                current = path.read_bytes() if path.is_file() else None
                if before != current or (before is None and path.exists()):
                    raise WorkflowError('驗證收據發布期間已改變：' + path.name)
            if before != content:
                _rollback.append((path, before, content))
                atomic_bytes(path, content, before_replace=verify_receipt)
        else:
            _write(path,value)
        return _status('recorded',valid=True)
    except OSError as error:
        return _status('receipt_record_write_unavailable',error=error)

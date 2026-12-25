"""Client and installer for the purpose-built SketchUp live-repair bridge."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import socket
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic
from typing import Any


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 51236
LEGACY_MAX_REQUEST_BYTES = 32 * 1024 * 1024
MAX_REQUEST_BYTES = 128 * 1024 * 1024
MAX_RESPONSE_BYTES = MAX_REQUEST_BYTES
DEFAULT_TIMEOUT = 15.0
DEFAULT_APPLY_TIMEOUT = 300.0
SESSION_PROBE_TIMEOUT = 3.0
SESSION_SCHEMA = "dwg-skp-session-v1"


class SketchUpLiveError(RuntimeError):
    """The active SketchUp repair bridge rejected or could not serve a request."""

    def __init__(self, message: str, *, details: dict | None = None):
        self.details = details or {}
        super().__init__(message)


def _session_directory(session_dir=None) -> Path:
    override = session_dir if session_dir is not None else os.environ.get("DWG_SKP_SESSION_DIR")
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    return (Path(local) if local else Path.home() / ".cache") / "dwg-skp" / "sessions"


def _pid_alive(pid: int) -> bool:
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not process:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: PID no longer exists
        try:
            return kernel.WaitForSingleObject(process, 0) != 0
        finally:
            kernel.CloseHandle(process)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _registrations(session_dir=None):
    for path in sorted(_session_directory(session_dir).glob("skp-*.json")):
        try:
            if path.is_symlink():
                continue
            raw = path.read_text(encoding="utf-8")
            session = json.loads(raw)
            if not isinstance(session, dict):
                continue
            pid, port, token = (session.get(key) for key in ("pid", "port", "token"))
            if (session.get("schema") != SESSION_SCHEMA or session.get("host") != DEFAULT_HOST
                    or type(pid) is not int or not 0 < pid <= 0x7FFFFFFF or path.name != f"skp-{pid}.json"
                    or type(port) is not int or not 0 < port <= 65535
                    or not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token)):
                continue
            if _pid_alive(pid):
                yield session
            elif path.read_text(encoding="utf-8") == raw and not _pid_alive(pid):
                path.unlink(missing_ok=True)
        except (OSError, ValueError):
            # Atomic recreation, inaccessible or malformed entries can be skipped.
            continue


def _registered_token(port, session_dir=None) -> str | None:
    matches = [item["token"] for item in _registrations(session_dir) if item["port"] == port]
    if len(matches) > 1:
        raise SketchUpLiveError(f"SketchUp 埠 {port} 有多筆仍活躍的註冊，無法安全驗證。")
    return matches[0] if matches else None


def _without_credentials(value, token):
    """Keep connection credentials out of downstream plans, receipts and diagnostics."""
    if isinstance(value, str):
        return value.replace(token, "[REDACTED]") if token else value
    if isinstance(value, dict):
        for key in tuple(value):
            if key.casefold() in {"token", "auth_token"}:
                del value[key]
                continue
            cleaned_key = _without_credentials(key, token)
            if cleaned_key != key:
                value[cleaned_key] = value.pop(key)
                key = cleaned_key
            value[key] = _without_credentials(value[key], token)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = _without_credentials(item, token)
    return value


def _call(method: str, params: dict | None = None, *, host: str = DEFAULT_HOST,
          port: int = DEFAULT_PORT, timeout: float = DEFAULT_TIMEOUT,
          request_limit_bytes: int = LEGACY_MAX_REQUEST_BYTES,
          auth_token: str | None = None, session_dir=None) -> dict:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise SketchUpLiveError('SketchUp 等待時間必須為有限正秒數。')
    if type(request_limit_bytes) is not int or request_limit_bytes <= 0:
        raise SketchUpLiveError('SketchUp 橋接器請求大小能力無效。')
    limit = min(request_limit_bytes, MAX_REQUEST_BYTES)
    request_id = str(uuid.uuid4())
    request = {"request_id": request_id, "method": method, "params": params or {}}
    if method != "health":
        if host == DEFAULT_HOST and auth_token is None:
            auth_token = _registered_token(port, session_dir)
        if auth_token is not None:
            if host != DEFAULT_HOST or not isinstance(auth_token, str) or not auth_token:
                raise SketchUpLiveError("SketchUp session 憑證僅供本機橋接器使用。")
            request["auth_token"] = auth_token
    encoded = (json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    phase, transmission, size = 'prepare', 'not_sent', 0

    def failure(message: str) -> SketchUpLiveError:
        uncertain = method == 'apply_live_repair' and transmission != 'not_sent'
        details = {'method': method, 'request_id': request_id, 'phase': phase,
                   'transmission': transmission, 'may_have_executed': uncertain,
                   'outcome': 'unconfirmed', 'timeout_seconds': timeout,
                   'request_bytes': len(encoded), 'response_bytes': size}
        if uncertain:
            note = ' 本次套用可能已執行，結果未確認；請保留目前 session，先讀取真實狀態，勿重送或重新啟動。'
        elif transmission == 'not_sent':
            note = ' 本請求尚未送出；這不表示先前操作或模型狀態未變。'
        else:
            note = ' 此唯讀請求的回應未確認；這不表示先前操作或模型狀態未變，請保留目前 session。'
        return SketchUpLiveError(message + ' ' + json.dumps(details, ensure_ascii=False) + note, details=details)

    if len(encoded) > limit:
        raise failure(
            f'REQUEST_TOO_LARGE: SketchUp 請求 {len(encoded)} bytes 超過橋接器公告／本機上限 {limit} bytes；'
            '尚未建立此請求連線或送出資料。請使用支援所需大小的相容橋接器後重新規劃。')
    chunks: list[bytes] = []
    deadline = monotonic() + timeout

    def remaining() -> float:
        value = deadline - monotonic()
        if value <= 0:
            raise TimeoutError('SketchUp request deadline exhausted')
        return value

    try:
        phase = 'connect'
        with socket.create_connection((host, int(port)), timeout=min(DEFAULT_TIMEOUT, remaining())) as client:
            phase = 'send'
            client.settimeout(min(DEFAULT_TIMEOUT, remaining()))
            # sendall can fail after sending a prefix; no byte count is exposed.
            transmission = 'partial_or_unknown'
            client.sendall(encoded)
            transmission, phase = 'sent', 'receive'
            while True:
                client.settimeout(remaining())
                chunk = client.recv(65536)
                if not chunk:
                    remaining()
                    break
                chunks.append(chunk)
                size += len(chunk)
                remaining()
                if size > MAX_RESPONSE_BYTES:
                    raise failure("SketchUp 即時修正回應超過安全大小限制。")
                if b"\n" in chunk:
                    break
    except (OSError, TimeoutError) as error:
        raise failure(f"SketchUp 橋接通訊失敗 {host}:{port}（{type(error).__name__}）。") from error
    if not chunks or b'\n' not in chunks[-1]:
        raise failure('SketchUp 即時修正回應中斷，資料無效或不完整。')
    phase = 'validate_response'
    try:
        response = json.loads(b"".join(chunks).split(b"\n", 1)[0].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, IndexError) as error:
        raise failure("SketchUp 即時修正橋接器回傳無效資料。") from error
    if not isinstance(response,dict):
        raise failure("SketchUp 即時修正橋接器回傳無效物件。")
    if response.get("request_id") != request_id:
        detail = response.get('error') if response.get('ok') is False else None
        detail = _without_credentials(detail, auth_token)
        diagnostic = (' 橋接器錯誤（未採認為本請求回應）：'+json.dumps(detail,ensure_ascii=False)
                      if isinstance(detail,dict) else '')
        raise failure("SketchUp 即時修正回應識別不符。"+diagnostic)
    if response.get("ok") is not True:
        detail = _without_credentials(response.get("error") or {}, auth_token)
        if not isinstance(detail,dict):
            raise failure("SketchUp 即時修正橋接器回傳無效錯誤資料。")
        diagnostic = ' '+json.dumps(detail['details'],ensure_ascii=False) if detail.get('details') else ''
        raise failure(f"{detail.get('code', 'LIVE_REPAIR_FAILED')}: {detail.get('message', '未知錯誤')}"+diagnostic)
    data = response.get("data")
    if not isinstance(data, dict):
        raise failure("SketchUp 即時修正橋接器未回傳物件資料。")
    return _without_credentials(data, auth_token)


def live_status(**connection: Any) -> dict:
    token = connection.get("auth_token")
    if token is None and connection.get("host", DEFAULT_HOST) == DEFAULT_HOST:
        token = _registered_token(connection.get("port", DEFAULT_PORT), connection.get("session_dir"))
    if token is not None:
        connection["auth_token"] = token
    health = _call("health", {}, **connection)
    if token is not None and health.get("auth_required") is True and "capabilities" in health.get("supported_operations", []):
        return _call("capabilities", {}, **connection)
    return health


def inspect_active_white_model_context(**connection: Any) -> dict:
    """Identity, edit state and existing root bindings only; no mesh traversal."""
    return _call('inspect_white_model_context', {}, **connection)


def _session_context(port, *, pid=None, auth_token=None, session_dir=None):
    context = inspect_active_white_model_context(port=port, auth_token=auth_token, session_dir=session_dir,
                                                timeout=SESSION_PROBE_TIMEOUT)
    model, root = context.get("model") or {}, context.get("root") or {}
    return {"pid": pid, "port": port, "model_path": model.get("path"), "model_guid": model.get("guid"),
            "root_payload_sha256": root.get("payload_sha256"),
            "source_manifest": root.get("source_manifest"), "context": context}


def _probe_session(registration):
    pid, port = registration["pid"], registration["port"]
    try:
        return _session_context(port, pid=pid, auth_token=registration["token"])
    except SketchUpLiveError:
        return {"pid": pid, "port": port, "model_path": None, "model_guid": None}


def discover_live_sessions(*, session_dir=None) -> list[dict]:
    """Observe current models concurrently and return credential-free session identities."""
    registrations = list(_registrations(session_dir))
    if not registrations:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(registrations))) as executor:
        return list(executor.map(_probe_session, registrations))


def resolve_live_session(*, job=None, model_path=None, model_guid=None, root_payload_sha256=None,
                         source_sha256=None, port=None, session_dir=None) -> dict:
    """Choose a uniquely bound live window, or provide a safe candidate list."""
    from dwg_semantic.intake.cad_environment import _path_key

    intake = loaded = None
    if job is not None:
        from dwg_semantic.core.workflow_io import _read
        from dwg_semantic.recognition.job_context import load_job_context

        document = _read(Path(job) / "document.json")
        intake = document["intake"]
        loaded = load_job_context(job, document)
    if port is None:
        candidates = discover_live_sessions(session_dir=session_dir)
    else:
        if type(port) is not int or not 0 < port <= 65535:
            raise SketchUpLiveError("SketchUp --port 必須介於 1 與 65535。")
        registrations = [entry for entry in _registrations(session_dir) if entry["port"] == port]
        if len(registrations) == 1:
            candidates = [_probe_session(registrations[0])]
        elif registrations:
            candidates = [{"pid": entry["pid"], "port": port, "model_path": None, "model_guid": None}
                          for entry in registrations]
        else:
            # Explicit ports can still address a compatible pre-session bridge.
            try:
                candidates = [_session_context(port, session_dir=session_dir)]
            except SketchUpLiveError:
                candidates = [{"pid": None, "port": port, "model_path": None, "model_guid": None}]

    def matches(session):
        context = session.get("context", {})
        manifest = session.get("source_manifest") or {}
        root = context.get("root") or {}
        if (context.get("status") != "ready" or not session.get("model_path") or not session.get("model_guid")
                or (model_path is not None and _path_key(session["model_path"]) != _path_key(model_path))
                or (model_guid is not None and session["model_guid"] != model_guid)
                or (root_payload_sha256 is not None and session["root_payload_sha256"] != root_payload_sha256)
                or (source_sha256 is not None and source_sha256 not in
                    (manifest.get("source_sha256"), root.get("active_source_sha256")))):
            return False
        if intake is not None and (
                _path_key(manifest.get("source_path")) != _path_key(intake.get("source_path"))
                or manifest.get("source_sha256") != intake.get("source_sha256")):
            return False
        if loaded and loaded["approved"]:
            from dwg_semantic.recognition.base_selection import _matches_live
            return _matches_live(loaded, context)
        return True

    selected = [session for session in candidates if matches(session)]
    if len(selected) == 1:
        return selected[0]
    summary = [{key: session.get(key) for key in ("pid", "port", "model_path", "model_guid")}
               for session in candidates]
    message = "多個 SketchUp 視窗符合目標" if selected else "沒有符合目標的 SketchUp 視窗"
    raise SketchUpLiveError(f"{message}。請用 --port 指定符合來源的視窗。"
                            + json.dumps(summary, ensure_ascii=False), details={"sessions": summary})


def _request_limit(health: dict) -> int:
    limit = health.get('max_request_bytes', LEGACY_MAX_REQUEST_BYTES)
    if type(limit) is not int or limit <= 0:
        raise SketchUpLiveError('SketchUp 橋接器請求大小能力無效。')
    return min(limit, MAX_REQUEST_BYTES)


def _require_current_bridge(**connection: Any) -> dict:
    """Fail before mutation when an older bridge cannot enforce fixed policy.

    An old inspector omitted root policy attributes; that must never make a
    new fixed-standard native model look like a genuinely historical model.
    """
    from dwg_semantic.geometry.fixed_rules import VERSION
    health=live_status(**connection)
    if (health.get('protocol')!='dwg-live-repair' or health.get('protocol_version')!='2.0'
            or health.get('fixed_modeling_standard_version')!=VERSION):
        raise SketchUpLiveError('即時修正橋接器版本過舊或不支援固定規範；請執行 live-install 後重新啟動 SketchUp。')
    return health


def _require_partial_capability(health: dict) -> None:
    if not isinstance(health, dict) or health.get('partial_snapshot_version') != '1.0' or 'inspect_white_model_local' not in health.get('supported_operations', []):
        raise SketchUpLiveError('目前橋接器不支援局部讀取；請安排橋接器更新，不能靜默改用全模型讀取。')


def _require_whole_capability(health: dict) -> None:
    if health.get('whole_model_sync_version')!='1.0' or 'inspect_white_model_global' not in health.get('supported_operations',[]):
        raise SketchUpLiveError('橋接器尚不支援整模差異同步；需更新後才能使用，不能將舊完整讀取當成整模證據。')


def _plugin_roots() -> list[Path]:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return []
    base = Path(appdata) / "SketchUp"
    if not base.is_dir():
        return []
    return sorted(
        [folder / "SketchUp" / "Plugins" for folder in base.glob("SketchUp *")
         if (folder / "SketchUp").is_dir()],
        key=lambda path: path.parts[-3],
    )


def install_live_bridge(source: Path | str, *, sketchup_version: str | None = None) -> dict:
    """Install the narrow bridge into existing per-user SketchUp plugin folders."""
    source = Path(source).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"找不到即時修正橋接器來源：{source}")
    marker = "DWG_LIVE_REPAIR_BRIDGE"
    content = source.read_text(encoding="utf-8")
    if marker not in content:
        raise SketchUpLiveError("即時修正橋接器來源缺少身分標記。")
    roots = _plugin_roots()
    if sketchup_version:
        wanted = str(sketchup_version).replace("SketchUp ", "").strip()
        roots = [path for path in roots if path.parts[-3] == f"SketchUp {wanted}"]
    if not roots:
        raise SketchUpLiveError("找不到符合條件的 SketchUp 使用者 Plugins 資料夾。")
    installed = []
    for root in roots:
        root.mkdir(parents=True, exist_ok=True)
        destination = root / "dwg_live_repair_bridge.rb"
        if destination.exists() and marker not in destination.read_text(encoding="utf-8", errors="ignore"):
            raise SketchUpLiveError(f"拒絕覆寫不屬於本工具的檔案：{destination}")
        shutil.copy2(source, destination)
        installed.append(str(destination))
    return {
        "status": "installed",
        "files": installed,
        "restart_required": True,
        "port": DEFAULT_PORT,
        "note": "關閉並重新開啟 SketchUp 後生效；不會修改任何 SKP。",
    }

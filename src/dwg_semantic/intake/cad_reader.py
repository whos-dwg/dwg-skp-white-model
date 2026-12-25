"""Shared offline compiler cache; no CAD snapshot or read authority is cached."""
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from xml.sax.saxutils import escape

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.workflow_io import _write


# The previous recipe hashed this entire module. Its generated project and
# command source are unchanged, so existing receipts with this hash can migrate.
_PREVIOUS_RECIPE = '1d9bbb21572030b6c468e4df41506761c2afd152569728488dec780cdab3a0be'
_DOTNET_NON_POLLUTING_ENV = {
    'DOTNET_ADD_GLOBAL_TOOLS_TO_PATH': '0',
    'DOTNET_CLI_TELEMETRY_OPTOUT': '1',
    'DOTNET_SKIP_FIRST_TIME_EXPERIENCE': '1',
    'DOTNET_GENERATE_ASPNET_CERTIFICATE': 'false',
    'DOTNET_NOLOGO': '1',
}
_DOTNET_TARGETS = {'net8.0-windows': 8, 'net10.0-windows': 10}


def reader_command(assembly, default):
    match = re.fullmatch(r'WholeCadReader_([0-9a-f]{8})[0-9a-f]{12}', Path(assembly).stem)
    return f'{default}_{match[1].upper()}' if match else default


def _dotnet_binary_name():
    return 'dotnet.exe' if os.name == 'nt' else 'dotnet'


def _path_identity(value):
    return os.path.normcase(os.path.abspath(str(value)))


def _dotnet_probe_env(base_env, *, dotnet=None):
    env = dict(base_env)
    env.update(_DOTNET_NON_POLLUTING_ENV)
    if dotnet is not None:
        parent = Path(dotnet).parent
        if str(parent) not in ('', '.'):
            dotnet_dir = str(parent)
            env['DOTNET_ROOT'] = dotnet_dir
            current = [part for part in env.get('PATH', '').split(os.pathsep) if part]
            if not current or _path_identity(current[0]) != _path_identity(dotnet_dir):
                env['PATH'] = dotnet_dir + (os.pathsep + env['PATH'] if env.get('PATH') else '')
    return env


def _validate_dotnet_tfm_override():
    override = os.environ.get('DWG_SKP_DOTNET_TFM')
    if override is not None and override not in _DOTNET_TARGETS:
        raise WorkflowError('DWG_SKP_DOTNET_TFM 必須為 net8.0-windows 或 net10.0-windows。')
    return override


def _dotnet_candidates():
    explicit = os.environ.get('DWG_SKP_DOTNET')
    if explicit is not None:
        explicit = explicit.strip()
        if not explicit or not Path(explicit).is_file():
            raise WorkflowError(f'DWG_SKP_DOTNET 指定的執行檔不存在：{explicit or "(空值)"}')
        return [explicit]

    candidates = []
    seen = set()
    binary = _dotnet_binary_name()

    def add(path):
        if not path:
            return
        key = _path_identity(path)
        if key not in seen:
            seen.add(key)
            candidates.append(str(path))

    # Respect shutil.which first so Process PATH overrides and unit-test mocks work as expected.
    which_dotnet = shutil.which('dotnet')
    if which_dotnet:
        add(which_dotnet)

    for root_var in ('DOTNET_ROOT', 'DOTNET_ROOT(x64)'):
        root_dir = os.environ.get(root_var)
        if root_dir:
            candidate = Path(root_dir) / binary
            if candidate.is_file():
                add(candidate)

    # Scan remaining PATH entries and standard Microsoft install locations only when a dotnet
    # host is discoverable via PATH or DOTNET_ROOT, preserving patched which=None test contracts.
    if candidates:
        for entry in os.environ.get('PATH', '').split(os.pathsep):
            cleaned = entry.strip().strip('"')
            if cleaned:
                candidate = Path(cleaned) / binary
                if candidate.is_file():
                    add(candidate)
        standard_roots = [Path.home() / '.dotnet']
        if os.name == 'nt':
            program_files = os.environ.get('ProgramFiles')
            local_app_data = os.environ.get('LOCALAPPDATA')
            if program_files:
                standard_roots.append(Path(program_files) / 'dotnet')
            if local_app_data:
                standard_roots.append(Path(local_app_data) / 'Microsoft' / 'dotnet')
        for root_dir in standard_roots:
            candidate = root_dir / binary
            if candidate.is_file():
                add(candidate)

    return candidates


def _reader_sdk(core, dotnet, directory, env):
    override = _validate_dotnet_tfm_override()
    probe_env = _dotnet_probe_env(env, dotnet=dotnet)
    try:
        result = subprocess.run([dotnet, '--list-sdks'], cwd=directory, capture_output=True,
                                timeout=15, env=probe_env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError) as error:
        raise WorkflowError(f'執行 {dotnet} --list-sdks 失敗：{error}') from error
    stdout_text = result.stdout.decode('utf-8', errors='replace') if isinstance(result.stdout, (bytes, bytearray)) else str(result.stdout or '')
    sdks = [(tuple(map(int, match[1].split('.'))), match[0])
            for match in re.finditer(r'^(\d+\.\d+\.\d+)(?:-[\w.-]+)?(?=\s+\[)',
                                     stdout_text, re.MULTILINE)] if result.returncode == 0 else []

    target = override
    if target is None:
        if core is not None:
            config = core.parent / 'acdbmgd.runtimeconfig.json'
            if config.is_file():
                runtime = json.loads(config.read_text(encoding='utf-8-sig'))['runtimeOptions'].get('tfm')
                if runtime in ('net8.0', 'net10.0'):
                    target = runtime + '-windows'
        if target is None:
            installed = {version[0] for version, _ in sdks}
            target = 'net10.0-windows' if 10 in installed else 'net8.0-windows'
    major = _DOTNET_TARGETS[target]
    compatible = [(version, name) for version, name in sdks
                  if version[0] in (8, 10) and version[0] >= major]
    if not compatible:
        if result.returncode != 0:
            raise WorkflowError(f'缺少可離線編譯 {target} 的 .NET SDK（{dotnet} --list-sdks 結束碼 {result.returncode}）。')
        found = ', '.join(name for _, name in sdks) if sdks else '未安裝任何 SDK（僅有執行階段或輸出為空）'
        raise WorkflowError(f'缺少可離線編譯 {target} 的 .NET SDK（{dotnet}: {found}）。')
    _, sdk = max(compatible, key=lambda entry: (
        entry[0][0] == major, entry[0], '-' not in entry[1], entry[1]))
    return target, sdk


def _probe_dotnet_candidates(core=None, *, directory=None, env=None):
    _validate_dotnet_tfm_override()
    candidates = _dotnet_candidates()
    probe_dir = directory or (core.parent if core is not None else Path.cwd())
    base_env = os.environ if env is None else env
    checked = []
    for candidate in candidates:
        try:
            target, sdk = _reader_sdk(core, candidate, probe_dir, base_env)
        except WorkflowError as error:
            checked.append({'path': str(candidate), 'error': str(error)})
            continue
        checked.append({'path': str(candidate), 'target': target, 'sdk': sdk})
        return {
            'available': True,
            'dotnet': str(candidate),
            'target': target,
            'sdk': sdk,
            'candidates_checked': checked,
        }
    if not candidates:
        detail = '未在 DWG_SKP_DOTNET、DOTNET_ROOT 或 PATH 找到 dotnet 執行檔'
    else:
        detail = '已檢查候選執行檔但無可用 SDK：' + '；'.join(f"{item['path']} -> {item['error']}" for item in checked)
    remediation = '請安裝相容 .NET SDK，或僅在目前終端機 Process 設定 DWG_SKP_DOTNET / DOTNET_ROOT / PATH 指向相容 SDK 目錄（勿永久寫入 Windows User PATH）。'
    return {
        'available': False,
        'dotnet': None,
        'target': None,
        'sdk': None,
        'candidates_checked': checked,
        'error': f'{detail}。{remediation}',
    }


def probe_dotnet_sdk(core=None, *, directory=None, env=None):
    try:
        return _probe_dotnet_candidates(core, directory=directory, env=env)
    except WorkflowError as error:
        return {
            'available': False,
            'dotnet': None,
            'target': None,
            'sdk': None,
            'candidates_checked': [],
            'error': str(error),
        }


def resolve_dotnet_sdk(core=None, *, directory=None, env=None):
    probe = _probe_dotnet_candidates(core, directory=directory, env=env)
    if not probe['available']:
        if not probe['candidates_checked'] and core is not None:
            raise WorkflowError(f"CAD 讀取需要已安裝 AutoCAD 與離線 .NET SDK。{probe['error']}")
        raise WorkflowError(probe['error'])
    return probe['dotnet'], probe['target'], probe['sdk']


def _pid_is_alive(pid):
    if not 0 < pid <= 0xFFFFFFFF:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not process:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such PID
        try:
            return kernel.WaitForSingleObject(process, 0) != 0
        finally:
            kernel.CloseHandle(process)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError):
        return True
    return True


def _lock_owner(lock):
    try:
        value = json.loads(lock.read_text(encoding='utf-8'))
        pid = value.get('pid') if isinstance(value, dict) else value
    except ValueError:
        return None
    return pid if type(pid) is int else None


def _try_compile_lock(lock):
    # Serialize only the acquisition and stale-owner check. The OS releases
    # this guard on process exit, so concurrent reapers cannot unlink a new lock.
    with (lock.parent / '.lock-guard').open('a+b') as guard:
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN):
                return False
            raise
        try:
            pid = _lock_owner(lock)
        except FileNotFoundError:
            pass
        else:
            if pid is not None and _pid_is_alive(pid):
                return False
            lock.unlink(missing_ok=True)
        stream = lock.open('x', encoding='utf-8')
        try:
            with stream:
                json.dump({'pid': os.getpid(), 'created_at': time.time()}, stream)
        except OSError:
            lock.unlink(missing_ok=True)
            raise
        return True


def _reader_cache_directory(directory):
    if directory is not None:
        return Path(directory).resolve()
    override = os.environ.get('DWG_SKP_READER_CACHE')
    if override:
        return Path(override).resolve()
    local_app_data = os.environ.get('LOCALAPPDATA') if os.name == 'nt' else None
    root = Path(local_app_data) if local_app_data else Path.home() / ('AppData/Local' if os.name == 'nt' else '.cache')
    return (root / 'dwg-skp' / 'cad-reader-cache').resolve()


def _build_paths(directory, identity):
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    build = directory / ('cad-reader-' + key[:20])
    assembly = build / 'bin' / 'Release' / identity['target'] / f'WholeCadReader_{key[:20]}.dll'
    return key, build, assembly


def _cached_reader(directory, identity):
    _, build, assembly = _build_paths(directory, identity)
    try:
        record = json.loads((build / 'compiled-reader.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise WorkflowError('CAD 唯讀器快取已變更；不載入不符的組件。') from error
    try:
        if record['identity'] != identity or record['assembly_sha256'] != hashlib.sha256(assembly.read_bytes()).hexdigest():
            raise ValueError('compiled bytes or toolchain changed')
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise WorkflowError('CAD 唯讀器快取已變更；不載入不符的組件。') from error
    return assembly


def _wait_for_compile_lock(directory, key):
    lock = directory / (key + '.lock')
    started = time.perf_counter()
    while not _try_compile_lock(lock):
        if time.perf_counter() - started > 120:
            raise WorkflowError('CAD 讀取程式仍在編譯，未重複啟動。')
        time.sleep(.05)
    return lock


def _reader_environment(directory, *, dotnet=None):
    directory.mkdir(parents=True, exist_ok=True)
    # Probe the existing cache before launching SDK or restore subprocesses.
    with tempfile.TemporaryFile(dir=directory):
        pass
    env = _dotnet_probe_env(os.environ, dotnet=dotnet)
    for name, child in {
        'NUGET_PACKAGES': 'nuget-packages', 'NUGET_SCRATCH': 'nuget-scratch',
        'NUGET_HTTP_CACHE_PATH': 'nuget-http-cache', 'DOTNET_CLI_HOME': 'dotnet-home',
    }.items():
        if not env.get(name):
            path = directory / child
            path.mkdir(exist_ok=True)
            env[name] = str(path)
    scratch = directory / 'tmp'
    scratch.mkdir(exist_ok=True)
    env.update(TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch),
               MSBUILDDISABLENODEREUSE='1')
    return env


def build_reader(directory=None, *, fallback_directory=None, observation=None, toolchain=None):
    from dwg_semantic.intake.cad_environment import _find_autocad, _run
    stats = observation if observation is not None else {}
    started = time.perf_counter()
    core = _find_autocad()
    if core is None:
        raise WorkflowError('CAD 讀取需要已安裝 AutoCAD 與離線 .NET SDK。')
    dotnet, target, sdk = toolchain if toolchain is not None else resolve_dotnet_sdk(core)
    use_fallback = (fallback_directory is not None and directory is None
                    and not os.environ.get('DWG_SKP_READER_CACHE'))

    directory = _reader_cache_directory(directory)
    source = Path(__file__).with_name('adapters') / 'AutoCadExtract.cs'
    refs = {name: core.parent / (name.lower()+'.dll') for name in ('AcCoreMgd','AcDbMgd','AcMgd')}
    identity = {'schema':'dwg-offline-reader-build-v2','source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
                'build_recipe_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                'autocad':str(core.resolve()),'references':{k:hashlib.sha256(p.read_bytes()).hexdigest()for k,p in refs.items()},
                'dotnet':str(Path(dotnet).resolve()),'sdk':sdk,
                'target':target,'configuration':'Release','implicit_usings':True}
    stats['toolchain_probe_seconds'] = time.perf_counter()-started
    previous_identity = {**identity, 'build_recipe_sha256': _PREVIOUS_RECIPE}
    while True:
        checked = time.perf_counter()
        try:
            assembly = _cached_reader(directory, identity) or _cached_reader(directory, previous_identity)
        except (OSError, WorkflowError) as error:
            if not use_fallback:
                raise
            reason = str(error)
        else:
            if assembly is not None:
                stats.update(compile_reused=True, compile_seconds=0., compile_lock_wait_seconds=0.,
                             cache_validation_seconds=time.perf_counter()-checked,
                             total_reader_seconds=time.perf_counter()-started, assembly=str(assembly))
                return assembly
            if not use_fallback:
                break
            reason = '預設使用者快取沒有符合目前讀取器及工具鏈的組件。'
        stats.update(reader_cache_fallback=True, reader_cache_fallback_reason=reason)
        directory = Path(fallback_directory).resolve()
        use_fallback = False

    dotnet_env = _reader_environment(directory, dotnet=dotnet)
    key, build, assembly = _build_paths(directory, identity)
    waited = time.perf_counter()
    lock = _wait_for_compile_lock(directory, key)
    stats['compile_lock_wait_seconds'] = time.perf_counter()-waited
    name = assembly.stem
    receipt = build/'compiled-reader.json'
    try:
        checked=time.perf_counter()
        if _cached_reader(directory, identity) is not None:
            stats.update(compile_reused=True,compile_seconds=0.,cache_validation_seconds=time.perf_counter()-checked)
            return assembly
        build.mkdir(parents=True,exist_ok=True);shutil.copy2(source,build/source.name)
        _write(build / 'global.json', {'sdk': {'version': sdk, 'rollForward': 'disable'}})
        (build / 'ReaderBuildCommands.cs').write_text(
            'namespace DwgLayeredIntake;\ninternal static class ReaderBuildCommands\n{\n'
            f'    internal const string Read = "{reader_command(assembly, "DWGLAYEREDREAD")}";\n'
            f'    internal const string Snapshot = "{reader_command(assembly, "DWGLAYEREDSNAPSHOT")}";\n'
            '}\n', encoding='utf-8')
        references=''.join(f'<Reference Include="{n}"><HintPath>{escape(str(p))}</HintPath><Private>false</Private></Reference>'for n,p in refs.items())
        project=build/'WholeCadReader.csproj'
        project.write_text(f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>{target}</TargetFramework>'
            '<AssemblyName>'+name+'</AssemblyName><ImplicitUsings>enable</ImplicitUsings><Nullable>enable</Nullable>'
            '<DefineConstants>DWG_LAYERED_HASHED_COMMANDS</DefineConstants>'
            '<EnableDefaultCompileItems>false</EnableDefaultCompileItems>'
            '<GenerateAssemblyInfo>false</GenerateAssemblyInfo><NuGetAudit>false</NuGetAudit></PropertyGroup><ItemGroup>'
            +references+'<Compile Include="AutoCadExtract.cs;ReaderBuildCommands.cs" /></ItemGroup></Project>',encoding='utf-8')
        (build/'NuGet.Config').write_text('<configuration><packageSources><clear /></packageSources></configuration>',encoding='utf-8')
        compiling=time.perf_counter()
        result=_run([dotnet,'build',str(project),'--configuration','Release','--nologo','--disable-build-servers'],
                    directory=build,env=dotnet_env,timeout=120,log=build/'build.log')
        stats.update(compile_reused=False,compile_seconds=time.perf_counter()-compiling)
        if result.returncode or not assembly.is_file():raise WorkflowError('CAD 唯讀器編譯失敗：'+str(build/'build.log'))
        record={'identity':identity,'assembly_sha256':hashlib.sha256(assembly.read_bytes()).hexdigest()}
        _write(receipt, record)
        return assembly
    finally:
        stats['total_reader_seconds']=time.perf_counter()-started
        stats['assembly']=str(assembly)
        lock.unlink()

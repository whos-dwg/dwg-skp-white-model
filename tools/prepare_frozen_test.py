"""Source-free frozen environment preparation, using the published base Python.

Timing begins at script entry, before argument validation. It is not source T0.
There is one invocation and no retry. Each output directory is write-once.
"""
import time
_START_MONO = time.perf_counter()
from datetime import datetime, timezone
_START_UTC = datetime.now(timezone.utc).isoformat()
import argparse
import ctypes
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import traceback
import uuid

DATA_SUFFIXES = {'.dwg', '.dxf', '.skp'}
SOFTWARE_SUFFIXES = {'.py', '.json', '.md', '.txt', '.ps1', '.rb', '.cs', '.csproj', '.yaml', '.yml'}


def utc():
    return datetime.now(timezone.utc).isoformat()


def safe_path(value, *, template=None):
    path = Path(value)
    if path.suffix.lower() in DATA_SUFFIXES and str(path).casefold() != str(template).casefold():
        raise ValueError('Source/model paths are forbidden during environment preparation')
    return path.resolve()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    path = Path(path)
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    p = Parser(description=__doc__)
    p.add_argument('--kit', required=True)
    p.add_argument('--manifest-sha256', required=True)
    p.add_argument('--environment', required=True)
    p.add_argument('--environment-sha256', required=True)
    p.add_argument('--dependencies', required=True)
    p.add_argument('--autocad-core', required=True)
    p.add_argument('--dotnet', required=True)
    p.add_argument('--sketchup-api', required=True)
    p.add_argument('--output', required=True)
    p.add_argument('--worker', choices=['initial', 'sync', 'libraries'], help=argparse.SUPPRESS)
    return p


def checked_inputs(args):
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        raise ValueError('Use the published base Python with -I -S -B')
    kit = safe_path(args.kit)
    expected = args.manifest_sha256
    if len(expected) != 64 or sha(kit / 'manifest.json') != expected:
        raise ValueError('Frozen manifest identity mismatch')
    manifest = json.loads((kit / 'manifest.json').read_bytes())
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        raise ValueError('Empty or invalid frozen software manifest')
    for name in files:
        if Path(name).suffix.lower() not in SOFTWARE_SUFFIXES:
            raise ValueError('Frozen kit may contain software/documents only: ' + name)
    tool = kit / 'tools/prepare_frozen_test.py'
    if Path(__file__).resolve() != tool or files.get('tools/prepare_frozen_test.py') != sha(tool):
        raise ValueError('Preparation tool must run from this exact frozen kit')
    observer = kit / 'tools/frozen_source_observer.py'
    if files.get('tools/frozen_source_observer.py') != sha(observer):
        raise ValueError('Observer identity mismatch')
    spec = importlib.util.spec_from_file_location('verified_frozen_observer', observer)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verify_kit(kit, expected)  # reuse the accepted guard unchanged
    actual_files = {p.relative_to(kit).as_posix() for p in kit.rglob('*') if p.is_file()}
    if actual_files != set(files) | {'manifest.json'}:
        raise ValueError('Frozen kit has extra or missing files')
    environment = safe_path(args.environment)
    if environment != kit / 'public/external-environment.json':
        raise ValueError('Use this kit public/external-environment.json only')
    if files.get('public/external-environment.json') != args.environment_sha256 or sha(environment) != args.environment_sha256:
        raise ValueError('External environment manifest identity mismatch')
    env = json.loads(environment.read_bytes())
    deps = safe_path(args.dependencies)
    if deps != safe_path(env['third_party_path']):
        raise ValueError('Dependency directory differs from the published allowlist')
    if not deps.is_dir():
        raise ValueError('Published dependency directory is missing')
    public_python = safe_path(env['public_python'])
    if safe_path(sys.executable) != public_python or safe_path(sys._base_executable) != public_python:
        raise ValueError('Actual interpreter differs from published base Python')
    engines = {key: safe_path(getattr(args, key)) for key in ['autocad_core', 'dotnet', 'sketchup_api']}
    expected_engines = env['engine_parameters']
    for key, value in engines.items():
        if value != safe_path(expected_engines[key]):
            raise ValueError('Explicit engine parameter differs: ' + key)
    return kit, manifest, env, deps, engines, module


def verify_environment_files(env, deps):
    checked = {}
    template = Path(env['bootstrap_template'])
    for row in [*env['environment_files'], *env['owned_probe_loaded_binaries']]:
        path = safe_path(row['path'], template=template)
        if path in checked:
            if checked[path] != row['sha256']:
                raise ValueError('Conflicting environment identity: ' + str(path))
            continue
        actual = sha(path)
        if actual != row['sha256']:
            raise ValueError('Environment resource missing or changed: ' + str(path))
        checked[path] = actual
    for dist in env['distributions']:
        for key in ['metadata', 'record']:
            path = safe_path(dist[key + '_path'])
            if not path.is_relative_to(deps):
                raise ValueError('Distribution metadata escapes dependency allowlist')
            if sha(path) != dist[key + '_sha256']:
                raise ValueError('Dependency metadata changed: ' + dist['name'])
            checked[path] = dist[key + '_sha256']
    return [{'path': str(p), 'sha256': h} for p, h in checked.items()]


def module_identities(kit):
    runtime = kit / 'skills/dwg-layered-skp/scripts/runtime'
    rows = []
    for name, module in sorted(sys.modules.items()):
        if name == 'dwg_semantic' or name.startswith('dwg_semantic.'):
            origin = getattr(module, '__file__', None)
            if not origin or not Path(origin).resolve().is_relative_to(runtime):
                raise ValueError('Foreign core module loaded: ' + name)
            rows.append({'name': name, 'path': str(Path(origin).resolve()), 'sha256': sha(origin)})
    return rows


def worker(args, kit, env, deps, engines):
    if args.worker in {'initial', 'sync'}:
        relative = ('skills/dwg-layered-skp/scripts/dwg_to_skp.py' if args.worker == 'initial'
                    else 'skills/dwg-skp-sync/scripts/dwg_skp_sync.py')
        entry = kit / relative
        sys.argv = [str(entry), 'doctor']
        try:
            runpy.run_path(str(entry), run_name='__main__')
        except SystemExit as error:
            if error.code not in (0, None):
                raise RuntimeError('Formal entry doctor failed: ' + str(error.code)) from error
        modules = module_identities(kit)
        expected = 'dwg_semantic.pipeline' if args.worker == 'initial' else 'dwg_semantic.sync'
        if not any(row['name'] == expected for row in modules):
            raise ValueError('Expected entry module was not loaded')
        return {'entry': str(entry), 'entry_sha256': sha(entry), 'modules': modules}
    # Reuse the accepted C API adapter: initialization/release only, no model APIs.
    sys.path.insert(0, str(deps))
    sys.path.insert(0, str(kit / 'skills/dwg-layered-skp/scripts/runtime'))
    import shapely
    import numpy
    import matplotlib
    from dwg_semantic.skp_native import Native
    distributions = []
    for row in env['distributions']:
        dist = importlib.metadata.distribution(row['name'])
        if dist.version != row['version'] or Path(dist.locate_file('')).resolve() != deps:
            raise ValueError('Actual distribution identity differs: ' + row['name'])
        distributions.append({'name': row['name'], 'version': dist.version, 'location': str(dist.locate_file(''))})
    with Native(engines['sketchup_api']) as api:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32]
        buffer = ctypes.create_unicode_buffer(32768)
        if not kernel.GetModuleFileNameW(api.api._handle, buffer, len(buffer)):
            raise ctypes.WinError(ctypes.get_last_error())
        actual = Path(buffer.value).resolve()
        if actual != engines['sketchup_api']:
            raise ValueError('Loaded SDK mapping differs')
        sdk = {'path': str(actual), 'sha256': sha(actual), 'operation': 'SUInitialize/SUTerminate only; no model opened/created'}
    return {'modules': module_identities(kit), 'distributions': distributions,
            'shapely_GEOS': shapely.geos_version_string, 'numpy': numpy.__version__,
            'matplotlib': matplotlib.__version__, 'actual_loaded_SDK': sdk,
            'Python': {'path': sys.executable, 'sha256': sha(sys.executable),
                       'isolated': sys.flags.isolated, 'no_site': sys.flags.no_site,
                       'dont_write_bytecode': sys.flags.dont_write_bytecode}}


def execute(command, folder, env):
    folder.mkdir()
    row = {'argv': command, 'cwd': str(folder), 'started_utc': utc(), 'exit_code': None}
    write_json(folder / 'command.json', row)
    tick = time.perf_counter()
    try:
        with (folder / 'stdout.bin').open('xb') as out, (folder / 'stderr.bin').open('xb') as err:
            process = subprocess.run(command, cwd=folder, env=env, stdout=out, stderr=err, timeout=60)
        row['exit_code'] = process.returncode
    except (OSError, subprocess.TimeoutExpired) as error:
        row['error'] = {'type': type(error).__name__, 'message': str(error)}
        # subprocess.run owns this newly launched process; timeout kills/waits it.
        # No external PID lookup/kill and no retry are performed here.
    row.update(finished_utc=utc(), elapsed_seconds=time.perf_counter() - tick)
    row['streams'] = {name: {'path': str(folder / name), 'sha256': sha(folder / name)}
                      for name in ['stdout.bin', 'stderr.bin'] if (folder / name).is_file()}
    write_json(folder / 'exit.json', row)
    if row['exit_code'] != 0:
        raise RuntimeError('Preparation child failed; retained evidence: ' + str(folder))
    return row


def main():
    original_out, original_err = sys.stdout, sys.stderr
    for stream in [original_out, original_err]:
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    result = {'schema': 'frozen-environment-preparation-v1', 'preparation_id': uuid.uuid4().hex,
              'scope': 'environment_preparation_only', 'started_utc': _START_UTC,
              'argv': list(sys.orig_argv), 'pid': os.getpid(), 'stages': [], 'status': 'failed',
              'source_run_created': False, 'source_T0': None, 'source_phase_started': False,
              'counts': {'this_invocation_attempts': 1, 'automatic_retries': 0,
                         'same_invocation_reruns': 0, 'cross_invocation_or_version_retests': None},
              'data_file_open_guard': 'DWG/DXF/SKP forbidden except published installed bootstrap template'}
    output = None
    streams = []
    exit_code = 2
    try:
        # Locate the destination before full argument validation so parse failures
        # with an explicit usable destination still have machine-readable evidence.
        hint = sys.argv[sys.argv.index('--output') + 1] if '--output' in sys.argv else None
        if not hint:
            raise ValueError('Missing --output; no evidence directory could be reserved')
        output = safe_path(hint)
        # Refuse writes into input software/dependencies before reserving output.
        for flag, parent in [('--kit', False), ('--dependencies', False),
                             ('--autocad-core', True), ('--dotnet', True), ('--sketchup-api', True)]:
            if flag in sys.argv:
                value = safe_path(sys.argv[sys.argv.index(flag) + 1])
                if output.is_relative_to(value.parent if parent else value):
                    raise ValueError('Output overlaps an immutable input: ' + flag)
        output.mkdir(parents=True, exist_ok=False)
        for name in ['stdout.bin', 'stderr.bin']:
            streams.append((output / name).open('x', encoding='utf-8', newline='\n'))
        sys.stdout, sys.stderr = streams
        write_json(output / 'started.json', result)
        args = parser().parse_args()
        # Audit guard is installed before reading the kit/environment/dependencies.
        template = None
        def no_data(event, values):
            if event == 'open' and values and isinstance(values[0], (str, bytes, os.PathLike)):
                path = Path(os.fsdecode(values[0]))
                if path.suffix.lower() in DATA_SUFFIXES and str(path).casefold() != str(template).casefold():
                    raise PermissionError('Data-file access forbidden in preparation')
        sys.addaudithook(no_data)
        kit, manifest, env, deps, engines, observer = checked_inputs(args)
        template = Path(env['bootstrap_template'])
        if output.is_relative_to(kit) or output.is_relative_to(deps):
            raise ValueError('Output must be outside the immutable kit and dependencies')
        result.update(kit=str(kit), manifest_sha256=args.manifest_sha256,
                      environment_sha256=args.environment_sha256, worker=args.worker,
                      tool_sha256=sha(Path(__file__)))
        child_env = {**os.environ, 'DWG_SKP_DEPENDENCIES': str(deps),
                     'DWG_LAYERED_ACCORECONSOLE': str(engines['autocad_core']),
                     'SKETCHUP_API_DLL': str(engines['sketchup_api']),
                     'PATH': str(engines['dotnet'].parent) + os.pathsep + os.environ.get('PATH', ''),
                     'DOTNET_ROOT': str(engines['dotnet'].parent),
                     'PYTHONDONTWRITEBYTECODE': '1', 'MPLCONFIGDIR': str(output / 'cache/matplotlib'),
                     'DOTNET_CLI_HOME': str(output / 'cache/dotnet-home'),
                     'DOTNET_ADD_GLOBAL_TOOLS_TO_PATH': '0', 'DOTNET_GENERATE_ASPNET_CERTIFICATE': 'false',
                     'DOTNET_NOLOGO': '1', 'DOTNET_SKIP_FIRST_TIME_EXPERIENCE': '1',
                     'DOTNET_CLI_TELEMETRY_OPTOUT': '1'}
        os.environ.update(child_env)
        if args.worker:
            result['actual'] = worker(args, kit, env, deps, engines)
        else:
            result['environment_files_verified'] = verify_environment_files(env, deps)
            common = ['--kit', str(kit), '--manifest-sha256', args.manifest_sha256,
                      '--environment', args.environment, '--environment-sha256', args.environment_sha256,
                      '--dependencies', str(deps), '--autocad-core', str(engines['autocad_core']),
                      '--dotnet', str(engines['dotnet']), '--sketchup-api', str(engines['sketchup_api'])]
            for name in ['initial', 'sync', 'libraries']:
                folder = output / ('command-' + name)
                command = [sys.executable, '-I', '-S', '-B', str(Path(__file__).resolve()), *common,
                           '--worker', name, '--output', str(folder / 'worker-evidence')]
                row = execute(command, folder, child_env)
                child_result = json.loads((folder / 'worker-evidence/result.json').read_bytes())
                if child_result['status'] != 'pass':
                    raise RuntimeError('Worker reported incomplete preparation')
                result['stages'].append({'name': name, 'command': row, 'actual': child_result['actual']})
            row = execute([str(engines['dotnet']), '--list-sdks'], output / 'command-dotnet', child_env)
            sdks = (output / 'command-dotnet/stdout.bin').read_text(encoding='utf-8-sig')
            if env['dotnet_sdk_used'] not in [line.split()[0] for line in sdks.splitlines() if line.strip()]:
                raise ValueError('Published .NET SDK not actually available')
            result['stages'].append({'name': 'dotnet-sdk', 'command': row})
        observer.verify_kit(kit, args.manifest_sha256)
        result['status'] = 'pass'
        exit_code = 0
    except BaseException as error:
        if isinstance(error, SystemExit) and error.code == 0:
            result['status'], exit_code = 'help_only_not_prepared', 0
        else:
            exit_code = 130 if isinstance(error, KeyboardInterrupt) else 2
            result['error'] = {'type': type(error).__name__, 'message': str(error)}
            traceback.print_exc(file=sys.stderr)
    finally:
        result.update(finished_utc=utc(), elapsed_seconds=time.perf_counter() - _START_MONO,
                      elapsed_basis='same_process_perf_counter',
                      measurement_window='first_script_statement_to_finalization_start; interpreter startup and final metadata publication excluded',
                      requested_process_exit_code=exit_code, evidence_directory=str(output) if output else None)
        for stream in streams:
            try:
                stream.flush()
                stream.close()
            except OSError as error:
                result.setdefault('cleanup_errors', []).append(str(error))
                result['status'], exit_code = 'failed', 2
        sys.stdout, sys.stderr = original_out, original_err
        result['requested_process_exit_code'] = exit_code
        try:
            if output is None or len(streams) != 2:
                raise OSError('Output directory/streams could not be reserved; no original evidence overwritten')
            result['raw_streams'] = {name: {'sha256': sha(output / name), 'bytes': (output / name).stat().st_size}
                                     for name in ['stdout.bin', 'stderr.bin']}
            result['persistence'] = 'result_and_raw_streams_saved'
            write_json(output / 'result.json', result)
        except (OSError, ValueError) as error:
            result['persistence'] = 'not_saved_or_partial; preserve any existing files'
            result['persistence_error'] = str(error)
            exit_code = 2
            result['requested_process_exit_code'] = exit_code
        compact = {key: result.get(key) for key in ['schema', 'preparation_id', 'status', 'scope',
                   'started_utc', 'finished_utc', 'elapsed_seconds', 'elapsed_basis',
                   'requested_process_exit_code', 'evidence_directory', 'error', 'persistence',
                   'persistence_error', 'source_run_created', 'source_phase_started', 'counts']}
        if output is not None and result['persistence'] == 'result_and_raw_streams_saved':
            compact.update(result_file=str(output / 'result.json'), result_sha256=sha(output / 'result.json'))
        print(json.dumps(compact, ensure_ascii=False), file=original_out if exit_code == 0 else original_err)
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())

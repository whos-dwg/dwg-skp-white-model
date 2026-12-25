"""Opt-in, process-local cost observation of the ordinary workflow entry point.

No cache or authority is supplied by this module. The profile is diagnostic;
use --mode wall for performance comparisons. Native subprocess internals and
kernel/system-call bytes are deliberately not claimed by Python observations.
"""
from __future__ import annotations

import argparse
import builtins
from collections import defaultdict
from contextlib import contextmanager
import io
import importlib
from inspect import unwrap
import json
import os
from pathlib import Path
import runpy
import sys
import threading
import time
from functools import wraps


# Observe actual function entries, including aliases imported before the probe.
# This avoids replacing Polygon/STRtree classes or changing validator arguments.
TARGETS = {
    'json': {'loads', 'load', 'dumps', 'dump'},
    'dwg_semantic.workflow_io': {'_read', '_write', 'digest_file', '_source_freshness'},
    'dwg_semantic.review_cache': {'fingerprint', 'runtime_fingerprint', 'ReviewCache.run'},
    'dwg_semantic.validation_receipts': {'valid', 'record', '_bytes'},
    'dwg_semantic.job_context': {'load_job_context', 'digest'},
    'dwg_semantic.job_snapshot': {'JobSnapshot.read', 'JobSnapshot.verify'},
    'dwg_semantic.publication': {'Publication.read', 'Publication.verify', 'Publication.verify_file', 'Publication.flush'},
    'dwg_semantic.component_index': {'initial_seed'},
    'dwg_semantic.geometry': {'entity_segments'},
    'dwg_semantic.plan_geometry': {'SourceIndex.__init__', 'entity_lines', 'shape_of', 'node_linework'},
    'shapely.geometry.polygon': {'Polygon.__new__'},
    'shapely.geometry.linestring': {'LineString.__new__'},
    'shapely.strtree': {'STRtree.__init__'},
    'dwg_semantic.base_assembly': {'assemble_building_base', 'verify_assembly_recipe', 'finalize_building_base'},
    'dwg_semantic.prepared': {'validate_prepared', 'validate_prepared_building_base'},
    'dwg_semantic.source_accounting': {'final_source_accounting', '_source_boundary_coverage'},
    'dwg_semantic.modeling': {'prepare_model', '_audit_footprint', '_solid_overlaps', 'validate_opening_clearance'},
    'dwg_semantic.plan_recognition': {'recognize_plan'},
    'dwg_semantic.native_preflight': {'prepare_review_geometry', 'probe_native_geometry'},
    'dwg_semantic.prepared_opening_height': {'verify_opening_recipe'},
    'dwg_semantic.slab_replay': {'verify_slab_recipe'},
    'dwg_semantic.intake': {'extract_document', '_autocad_extract', '_run'},
    'dwg_semantic.cad_reader': {'build_reader'},
    'dwg_semantic.workflow_observation': {'measured'},
}


def _probe_targets(*, include_shapely=True):
    for name, symbols in TARGETS.items():
        if not include_shapely and name.startswith('shapely.'):
            continue
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name == name:
                continue  # An older comparison runtime has no new helper.
            raise
        for symbol in sorted(symbols):
            owner = module
            parts = symbol.split('.')
            for part in parts[:-1]:
                owner = getattr(owner, part, None)
            member = parts[-1]
            function = getattr(owner, member, None)
            if function is not None:
                yield owner, member, function, f'{name}.{symbol}', len(parts) > 1


def _row():
    return dict(calls=0, failures=0, inclusive_ns=0, self_ns=0,
                binary_bytes=0, text_characters=0, text_utf8_payload_bytes=0)


class CostProbe:
    """One synchronous thread; nested inclusive times are never added together.

    Binary bytes are lengths of actual read results / accepted writes. Text
    characters are actual results / accepted writes; UTF-8 payload bytes are
    explicitly re-encoded payload, NOT physical file bytes (BOM/newlines/cache).
    """
    def __init__(self):
        self.functions = defaultdict(_row)
        self.files = defaultdict(_row)
        self.code_labels = {}
        self.stack = []
        self.bookkeeping_ns = 0
        self.previous_profile = None
        self.originals = []
        self.started = None
        self.elapsed_ns = None
        self.thread_id = threading.get_ident()

    def _enter(self, key, rows, marker):
        now = time.perf_counter_ns()
        row = rows[key]
        row['calls'] += 1
        self.stack.append([marker, now, 0, row, key])

    def _leave(self, marker, result=None, failed=False, payload=False):
        now = time.perf_counter_ns()
        item = self.stack.pop()
        if item[0] is not marker:
            raise RuntimeError('cost probe nesting mismatch')
        elapsed = now - item[1]
        row = item[3]
        row['inclusive_ns'] += elapsed
        row['self_ns'] += max(0, elapsed - item[2])
        row['failures'] += bool(failed)
        if payload:
            self._payload(row, result)
        if self.stack:
            self.stack[-1][2] += elapsed

    @staticmethod
    def _payload(row, value):
        if isinstance(value, (bytes, bytearray, memoryview)):
            row['binary_bytes'] += len(value)
        elif isinstance(value, str):
            row['text_characters'] += len(value)
            row['text_utf8_payload_bytes'] += len(value.encode('utf-8', errors='surrogatepass'))

    def _profile(self, frame, event, arg):
        started = time.perf_counter_ns()
        if event in ('call', 'return'):
            code = frame.f_code
            label = self.code_labels.get(code, False)
            if label is False:
                module = frame.f_globals.get('__name__', '')
                name = code.co_qualname
                label = module + '.' + name if name in TARGETS.get(module, ()) else None
                self.code_labels[code] = label
            if label:
                if event == 'call':
                    self._enter(label, self.functions, frame)
                    if label == 'json.loads':
                        self._payload(self.functions[label], frame.f_locals.get('s'))
                else:
                    self._leave(frame, arg, payload=label in ('json.dumps', 'json.loads'))
        self.bookkeeping_ns += time.perf_counter_ns() - started

    @contextmanager
    def span(self, name):
        """For measuring a helper operation with the same nesting arithmetic."""
        marker = object()
        self._enter(name, self.functions, marker)
        failed = False
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            self._leave(marker, failed=failed)

    def _open(self, original, file, *args, **kwargs):
        if threading.get_ident() != self.thread_id:
            return original(file, *args, **kwargs)
        # Keep file descriptors and the actual native handle usable by Popen.
        path = os.fspath(file) if not isinstance(file, int) else 'fd:' + str(file)
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        marker = object()
        self._enter((str(path), 'open'), self.files, marker)
        failed = False
        try:
            stream = original(file, *args, **kwargs)
        except BaseException:
            failed = True
            raise
        finally:
            self._leave(marker, failed=failed)
        # Popen's pipe readers run on worker threads on Windows. Leave pipe
        # objects entirely native and outside this synchronous file observer.
        return _Stream(self, stream, str(path)) if stream.seekable() else stream

    def __enter__(self):
        self.previous_profile = sys.getprofile()
        if self.previous_profile is not None:
            raise RuntimeError('refuse to replace another profiler')
        # Preserve report labels when a legacy import resolves to a layered
        # implementation. A shared function contributes one physical count.
        for _, _, function, label, _ in _probe_targets():
            code = getattr(unwrap(function), '__code__', None)
            if code is not None:
                self.code_labels.setdefault(code, label)
        # os.fdopen delegates to io.open in the pinned CPython; patching both
        # would count the same underlying stream twice.
        for owner, name in ((builtins, 'open'), (io, 'open')):
            original = getattr(owner, name)
            self.originals.append((owner, name, original))
            setattr(owner, name, lambda file, *a, _open=original, **k: self._open(_open, file, *a, **k))
        self.started = time.perf_counter_ns()
        sys.setprofile(self._profile)
        return self

    def __exit__(self, *exc):
        sys.setprofile(self.previous_profile)
        self.elapsed_ns = time.perf_counter_ns() - self.started
        for owner, name, original in reversed(self.originals):
            setattr(owner, name, original)
        return False

    def report(self):
        def convert(row):
            return {k: v / 1e9 if k.endswith('_ns') else v for k, v in row.items()}
        functions = {name: convert(row) for name, row in sorted(self.functions.items())}
        files = [dict(path=path, operation=operation, **convert(row))
                 for (path, operation), row in sorted(self.files.items())]
        # Keys end in _ns internally; exposed units are named explicitly below.
        def units(row):
            return {k.replace('_ns', '_seconds'): v for k, v in row.items()}
        return {
            'schema': 'dwg-workflow-cost-probe-v1',
            'mode': 'diagnostic_targeted_profile_and_logical_stream_io',
            'profiled_seconds': self.elapsed_ns / 1e9,
            'observer_bookkeeping_seconds_lower_bound': self.bookkeeping_ns / 1e9,
            'observed_union_seconds': sum(r['self_ns'] for r in (*self.functions.values(), *self.files.values())) / 1e9,
            'nesting': 'inclusive contains measured descendants; self subtracts them; union is sum(self), not sum(inclusive)',
            'bytes': 'binary_bytes are actual Python stream bytes; text_characters and reencoded text_utf8_payload_bytes are logical payload, not disk/OS bytes',
            'limits': ['single synchronous Python thread only', 'native/child process internals opaque',
                       'Python profiling dispatch and buffering overhead are not fully separable',
                       'open/read/write calls exclude native direct handles, mmap and import-loader internals',
                       'no performance benefit claim from profiled durations'],
            'unclosed_observation_spans': len(self.stack),
            'functions': {name: units(row) for name, row in functions.items()},
            'files': [units(row) for row in files],
        }


class _Stream:
    def __init__(self, probe, stream, path):
        self._probe, self._stream, self._path = probe, stream, path

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def __enter__(self):
        self._stream.__enter__()
        return self

    def __exit__(self, *args):
        return self._stream.__exit__(*args)

    def __iter__(self):
        return self

    def __next__(self):
        return self._call('next', self._stream.__next__)

    def _call(self, operation, function, *args):
        if threading.get_ident() != self._probe.thread_id:
            return function(*args)
        marker = object()
        self._probe._enter((self._path, operation), self._probe.files, marker)
        failed = False
        value = None
        try:
            value = function(*args)
            return value
        except BaseException:
            failed = True
            raise
        finally:
            if operation in ('write',):
                data = args[0][:value] if isinstance(value, int) else None
            elif operation == 'readinto':
                data = memoryview(args[0])[:value] if isinstance(value, int) else None
            else:
                data = value
            self._probe._leave(marker, data, failed=failed, payload=True)

    def read(self, *args):
        return self._call('read', self._stream.read, *args)

    def readline(self, *args):
        return self._call('readline', self._stream.readline, *args)

    def readlines(self, *args):
        # Preserve the returned list; record each actual line as payload.
        value = self._call('readlines', self._stream.readlines, *args)
        row = self._probe.files[(self._path, 'readlines')]
        for line in value:
            self._probe._payload(row, line)
        return value

    def readinto(self, *args):
        return self._call('readinto', self._stream.readinto, *args)

    def write(self, *args):
        return self._call('write', self._stream.write, *args)

    def writelines(self, lines):
        # Delegate each item without materializing/replaying a generator.
        def observed():
            for line in lines:
                self._probe._payload(self._probe.files[(self._path, 'writelines')], line)
                yield line
        return self._call('writelines', self._stream.writelines, observed())


class FunctionCostProbe(CostProbe):
    """Selected ordinary functions only; no per-token IO or Python dispatch hook.

    The diagnostic profile supplies detailed stream/Polygon counts once. This
    mode then times the expensive boundaries without profiling every Python/C
    call. Alias references are changed together and restored on exit.
    """
    def __init__(self, *, path_io=False):
        super().__init__()
        self.path_io = path_io

    def __enter__(self):
        if sys.getprofile() is not None:
            raise RuntimeError('refuse to run alongside another profiler')
        replacements = {}
        class_hooks = []
        for owner, member, original, label, is_method in _probe_targets(include_shapely=False):
            def hook(function, label):
                @wraps(function)
                def wrapped(*args, **kwargs):
                    if threading.get_ident() != self.thread_id:
                        return function(*args, **kwargs)
                    marker = object()
                    before = time.perf_counter_ns()
                    self._enter(label, self.functions, marker)
                    if label == 'json.loads':
                        self._payload(self.functions[label], args[0] if args else kwargs.get('s'))
                    self.bookkeeping_ns += time.perf_counter_ns()-before
                    failed = False
                    result = None
                    try:
                        result = function(*args, **kwargs)
                        return result
                    except BaseException:
                        failed = True
                        raise
                    finally:
                        before = time.perf_counter_ns()
                        self._leave(marker, result, failed=failed, payload=label == 'json.dumps')
                        self.bookkeeping_ns += time.perf_counter_ns()-before
                return wrapped
            wrapped = hook(original, label)
            if is_method:
                class_hooks.append((owner, member, original, wrapped))
            else:
                replacements.setdefault(id(original), wrapped)
        self.originals = []
        for name, module in tuple(sys.modules.items()):
            if name != 'json' and not name.startswith('dwg_semantic'):
                continue
            if module is None:
                continue
            for key, value in tuple(vars(module).items()):
                replacement = replacements.get(id(value))
                if replacement is not None:
                    self.originals.append((module, key, value))
                    setattr(module, key, replacement)
        for owner, key, original, wrapped in class_hooks:
            self.originals.append((owner, key, original))
            setattr(owner, key, wrapped)
        if self.path_io:
            for name, operation in (('read_bytes', 'read'), ('read_text', 'read'),
                                    ('write_bytes', 'write'), ('write_text', 'write')):
                original = getattr(Path, name)
                def path_hook(function, operation):
                    @wraps(function)
                    def wrapped(path, *args, **kwargs):
                        if threading.get_ident() != self.thread_id:
                            return function(path, *args, **kwargs)
                        marker = object()
                        self._enter((str(path), operation), self.files, marker)
                        failed = False
                        value = None
                        try:
                            value = function(path, *args, **kwargs)
                            return value
                        except BaseException:
                            failed = True
                            raise
                        finally:
                            payload = value
                            if operation == 'write':
                                content = args[0] if args else kwargs.get('data')
                                payload = content[:value] if isinstance(value, int) else None
                            self._leave(marker, payload, failed=failed, payload=True)
                    return wrapped
                self.originals.append((Path, name, original))
                setattr(Path, name, path_hook(original, operation))
        self.started = time.perf_counter_ns()
        return self

    def __exit__(self, *exc):
        self.elapsed_ns = time.perf_counter_ns()-self.started
        for owner, name, original in reversed(self.originals):
            setattr(owner, name, original)
        return False

    def report(self):
        value = super().report()
        value['mode'] = 'selected_function_hooks_no_stream_proxy_no_sys_profile'
        value['path_method_io_enabled'] = self.path_io
        value['limits'] += ['file/Polygon/STRtree detailed counts come from the separate one-time diagnostic profile',
                            'optional file rows count Path read/write methods only; digest_file stream passes remain separately counted, no per-token hooks',
                            'imports needed to install hooks are outside command-function timing, inside process wall']
        return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--dependencies', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--mode', choices=('light', 'profile', 'wall'), default='light')
    parser.add_argument('--path-io', action='store_true', help='Light mode: count actual Path buffers without wrapping streams/tokens')
    parser.add_argument('--script', type=Path, help='Run an explicitly selected helper instead of pipeline.main')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    for directory in (args.dependencies.resolve(), args.runtime.resolve()):
        sys.path.insert(0, str(directory))
    os.environ['DWG_SKP_DEPENDENCIES'] = str(args.dependencies.resolve())
    # Imports are included in the process wall clock but outside the diagnostic
    # profile. Existing workflow_scope sidecars remain the command-stage source.
    from dwg_semantic import pipeline
    import dwg_semantic
    actual = Path(dwg_semantic.__file__).resolve()
    if not actual.is_relative_to(args.runtime.resolve()):
        raise RuntimeError('foreign runtime loaded')
    probe = CostProbe() if args.mode == 'profile' else FunctionCostProbe(path_io=args.path_io) if args.mode == 'light' else None
    start = time.perf_counter()
    exit_code = 1
    failure = None
    def execute():
        if args.script:
            sys.argv = [str(args.script), *command]
            runpy.run_path(str(args.script), run_name='__main__')
            return 0
        return pipeline.main(command)
    try:
        if probe is None:
            exit_code = execute()
        else:
            with probe:
                exit_code = execute()
    except SystemExit as error:
        exit_code = error.code if isinstance(error.code, int) else 1 if error.code else 0
        failure = str(error) if exit_code else None
    except BaseException as error:
        failure = type(error).__name__ + ': ' + str(error)
        raise
    finally:
        elapsed = time.perf_counter() - start
        report = probe.report() if probe else {'schema': 'dwg-workflow-cost-probe-v1', 'mode': 'wall_only_no_profile'}
        report.update(exit_code=exit_code, failure=failure, command=command,
                      script=str(args.script) if args.script else None,
                      runtime=str(actual), command_wall_seconds=elapsed,
                      wall_scope='pipeline.main/helper after ordinary imports; parent driver records full process wall including imports')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())

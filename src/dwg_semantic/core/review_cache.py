"""Disposable computation cache; never an approval or a source-freshness receipt."""

import hashlib
import json
import os
import tempfile
import time
from contextvars import ContextVar
from copy import deepcopy
from functools import lru_cache, wraps
from pathlib import Path

from dwg_semantic.core.primitives import json_sha256 as fingerprint

_active_cache = ContextVar('dwg_review_computation_cache', default=None)


def current_cache():
    return _active_cache.get()


def cached_calculation(stage, inputs, compute, **options):
    cache = current_cache()
    return compute() if cache is None else cache.run(stage, inputs, compute, **options)


def command_calculation(stage, inputs, compute, *, cache=None):
    """Reuse identical pure inputs inside one review, including a forced review."""
    cache = current_cache() if cache is None else cache
    if cache is None:
        return compute()
    try:
        key = (stage, fingerprint(inputs))
    except (TypeError, ValueError):
        return compute()
    if key not in cache.command_results:
        result = compute()
        cache.command_results[key] = deepcopy(result)
        return result
    return deepcopy(cache.command_results[key])


def review_scope(function):
    @wraps(function)
    def reviewed(job, *args, **kwargs):
        cache = ReviewCache(None if kwargs.get('force_full') else Path(job).resolve() / '.review-cache')
        cache.force_full = bool(kwargs.get('force_full'))
        token = _active_cache.set(cache)
        started = time.perf_counter()
        try:
            return function(job, *args, **kwargs)
        finally:
            _active_cache.reset(token)
            if Path(job).is_dir():
                from dwg_semantic.core.workflow_io import _write
                _write(Path(job) / 'review-performance.json',
                       {**cache.report(), 'total_seconds': time.perf_counter() - started})
    return reviewed


def runtime_fingerprint():
    import shapely
    module = Path(__file__)
    root = module.parents[1] if module.parent.name == 'core' else module.parent
    files = []
    directories = [root]
    while directories:
        with os.scandir(directories.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    directories.append(entry.path)
                elif entry.name.endswith(('.py', '.cs', '.csproj')) and entry.is_file():
                    stat = entry.stat()
                    files.append((entry.path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    # Keep the existing live runtime checks while sharing the content hash.
    return _runtime_fingerprint(root, tuple(sorted(files)), shapely.__version__, shapely.geos_version_string)


@lru_cache(maxsize=1)
def _runtime_fingerprint(root, files, shapely_version, geos_version):
    code = {Path(path).relative_to(root).as_posix(): hashlib.sha256(Path(path).read_bytes()).hexdigest()
            for path, *_ in files}
    return fingerprint({'code': code, 'shapely': shapely_version, 'geos': geos_version})


def clear_runtime_fingerprint_cache():
    _runtime_fingerprint.cache_clear()


# A fixed delimiter leaves the result as ordinary JSON while allowing the
# reader to verify the untouched bytes before decoding that result.
_RESULT_SEPARATOR = b',"result":\n'
_RECORD_END = b'\n}'


def encode_result_record(metadata, result):
    raw = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    header = json.dumps({**metadata, 'raw_sha256': hashlib.sha256(raw).hexdigest()},
                        separators=(',', ':')).encode('utf-8')
    return header[:-1] + _RESULT_SEPARATOR + raw + _RECORD_END


def decode_result_record(data, key, *, legacy_checksum='checksum'):
    header, separator, body = data.partition(_RESULT_SEPARATOR)
    if separator:
        metadata = json.loads(header + b'}')
        raw = body.removesuffix(_RECORD_END)
        if (metadata['key'] == key and body.endswith(_RECORD_END)
                and metadata['raw_sha256'] == hashlib.sha256(raw).hexdigest()):
            return metadata, json.loads(raw)
    else:
        record = json.loads(data)
        if record['key'] == key and record[legacy_checksum] == fingerprint(record['result']):
            return record, record['result']
    raise ValueError('Invalid review cache record')


class ReviewCache:
    def __init__(self, directory, *, runtime=None):
        self.directory = Path(directory) if directory is not None else None
        self.runtime = runtime or runtime_fingerprint()
        self.force_full = False
        self.command_results = {}
        self.events = []
        self._memory = {}

    @staticmethod
    def _stamp(path):
        if path is None:
            return None
        try:
            info = path.stat()
            return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        except OSError:
            return None

    def run(self, stage, inputs, compute, *, validate=None, persist: bool = True, copy_result: bool = True):
        """Cache computation results. With copy_result=False callers share the value."""
        start = time.perf_counter()
        key = fingerprint({'schema': 1, 'runtime': self.runtime, 'stage': stage, 'inputs': inputs})
        path = self.directory / (key + '.json') if persist and not self.force_full and self.directory is not None else None
        memory_key = (persist, key)
        use_memory = not self.force_full and (path is not None or not persist)
        stamp = self._stamp(path)
        reason = 'no_exact_runtime_and_input_entry' if path else 'persistence_disabled'
        memory = self._memory.get(memory_key) if use_memory else None
        if memory is not None and memory[0] == stamp:
            result = deepcopy(memory[1]) if copy_result else memory[1]
            if validate is None or validate(result):
                self.events.append({'stage': stage, 'key': key, 'reused': True,
                                    'reason': 'verified_operation_memory',
                                    'seconds': time.perf_counter() - start})
                return result
        if path and stamp is not None:
            reason = 'cached_record_or_artifact_validation_failed'
            try:
                _, result = decode_result_record(path.read_bytes(), key)
                if stamp == self._stamp(path) and (validate is None or validate(result)):
                    self.events.append({'stage': stage, 'key': key, 'reused': True,
                                        'reason': 'exact_runtime_inputs_checksum_and_artifacts_verified',
                                        'seconds': time.perf_counter() - start})
                    self._memory[memory_key] = (stamp, result)
                    return deepcopy(result) if copy_result else result
            except (OSError, ValueError, KeyError, TypeError):
                pass  # Missing/corrupt computation data is rebuilt, never trusted.
        result = compute()
        if path:
            self.directory.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix='.review-', suffix='.tmp', dir=self.directory)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(encode_result_record({'key': key}, result))
                written = os.stat(temporary)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            stamp = self._stamp(path)
            use_memory = bool(stamp and stamp[:3] == (written.st_ino, written.st_size, written.st_mtime_ns))
        self.events.append({'stage': stage, 'key': key, 'reused': False,
                            'reason': reason,
                            'seconds': time.perf_counter() - start})
        if use_memory:
            self._memory[memory_key] = (stamp, deepcopy(result) if copy_result else result)
        return result

    def report(self):
        return {'schema': 'dwg-review-computation-v1', 'runtime_sha256': self.runtime,
                'events': self.events, 'recomputed': sum(not e['reused'] for e in self.events),
                'reused': sum(e['reused'] for e in self.events)}


def recognition_context(classification):
    """Read-only cache-key view excluding outputs of attach_automatic_plan."""
    result = dict(classification)
    result.pop('automatic_plan', None)
    result.pop('validation', None)
    if 'components' in result:
        components = {name: value for name, value in result['components'].items()
                      if name not in ('material_footprints', 'door_assemblies')}
        if 'openings' in components:
            # Recognition uses the source IDs. The displayed opening type and
            # links are refined after recognition and must not rekey it.
            derived = {'opening_type', 'opening_role_status', 'opening_assembly_ids',
                       'facade_reference_candidate_ids'}
            components['openings'] = [{key: value for key, value in row.items() if key not in derived}
                                      for row in components['openings']]
        result['components'] = components
    if 'audits' in result:
        result['audits'] = {name: value for name, value in result['audits'].items()
                            if name not in ('facade_reference_candidates', 'source_profile_review_requests')}
    if 'counts' in result:
        result['counts'] = {name: value for name, value in result['counts'].items()
                            if name not in ('recognized_material_footprints', 'recognized_columns',
                                            'recognized_door_assemblies')}
    return result


def cached_review_artifacts(function):
    """Reuse plots only when both their inputs and actual saved bytes match."""
    @wraps(function)
    def reviewed(result,output):
        cache=current_cache()
        if cache is None:return function(result,output)
        import importlib.util
        output=Path(output).resolve()
        def valid(record):
            return isinstance(record,dict) and bool(record.get('files')) and all(
                Path(name).name==name and (output/name).is_file() and
                hashlib.sha256((output/name).read_bytes()).hexdigest()==expected
                for name,expected in record['files'].items())
        def compute():
            files=function(result,output)
            return {'files':{name:hashlib.sha256((output/name).read_bytes()).hexdigest()for name in files}}
        record=cache.run('recognition_presentation',{'result':result,'output':str(output),
            'raster_available':importlib.util.find_spec('matplotlib')is not None},compute,validate=valid)
        return list(record['files'])
    return reviewed

"""Identity of review-reuse inputs."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.primitives import digest_file, json_sha256 as fingerprint
from dwg_semantic.core.workflow_io import _read
from dwg_semantic.geometry.intent_impact import PHYSICAL_FILES, SCHEMA, decision_projection


def native_identity():
    """Hash the kernel file without opening a native model or running a probe."""
    from dwg_semantic.native.skp_native import discover_library
    try:
        path = discover_library()
        return {'available': True, 'library_sha256': digest_file(path)}
    except (FileNotFoundError, OSError, RuntimeError):
        return {'available': False}


def make_binding(job, decisions, *, native_kernel=None, sync_generator=None, file_hashes=None):
    from dwg_semantic.recognition.decision_binding import runtime_identity
    physical, trace = decision_projection(decisions)
    return {'schema': SCHEMA, 'physical_decisions_sha256': fingerprint(physical), 'trace': trace,
            'decision_snapshot':physical,
            'decision_sections': {key: fingerprint(value) for key, value in physical.items()},
            'physical_files': ({name: file_hashes[name] for name in sorted(PHYSICAL_FILES & file_hashes.keys())}
                               if file_hashes is not None else
                               {name: digest_file(Path(job) / name) for name in sorted(PHYSICAL_FILES)
                                if (Path(job) / name).is_file()}),
            'job_physical_sha256': fingerprint({k: v for k, v in (_read(Path(job) / 'job.json')
                                                if (Path(job) / 'job.json').is_file() else {}).items()
                                                if k not in ('created_utc', 'parent_job')}),
            'native_kernel': native_identity() if native_kernel is None else deepcopy(native_kernel),
            'sync_generator_sha256': runtime_identity() if sync_generator is None else sync_generator}

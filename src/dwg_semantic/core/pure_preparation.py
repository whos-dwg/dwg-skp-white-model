"""Operation-local pure representations, never validation results or authority."""
import hashlib
import marshal
import os
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar

_active = ContextVar('dwg_pure_preparation', default=None)


@contextmanager
def preparation_scope(namespace=None, *, enabled=True):
    parent = _active.get()
    namespace = str(namespace) if namespace is not None else (parent['namespace'] if parent else 'direct')
    enabled = bool(enabled and (parent is None or parent['enabled']) and
                   os.environ.get('DWG_SKP_DISABLE_PURE_PREPARATION') != '1')
    if parent is not None and parent['namespace'] == namespace and parent['enabled'] == enabled:
        yield parent
        return
    state = {'namespace': namespace, 'enabled': enabled, 'values': {}, 'counts': Counter(), 'seconds': Counter()}
    token = _active.set(state)
    try:
        yield state
    finally:
        _active.reset(token)


def snapshot_digest(value):
    """Process-local content key for ordinary source and geometry records."""
    # Format 2 encodes actual values without depending on shared object identities.
    return hashlib.sha256(marshal.dumps(value, 2)).digest()


def prepared(kind, inputs, compute, *, cache=True, units=None):
    state = _active.get()
    if state is None:
        return compute()
    started = time.perf_counter()
    key = None
    if state['enabled'] and cache:
        try:
            # Complete actual consumed data, including instance/units/precision
            # where applicable. Source records can change in place.
            key = (kind, snapshot_digest(inputs))
        except (TypeError, ValueError, OverflowError):
            pass  # Uncacheable input keeps the original computation/error path.
    found = key is not None and key in state['values']
    value = state['values'][key] if found else None
    state['seconds'][kind+'.lookup'] += time.perf_counter()-started
    if found:
        state['counts'][kind+'.reuses'] += 1
    else:
        started = time.perf_counter()
        value = compute()
        state['seconds'][kind+'.construction'] += time.perf_counter()-started
        state['counts'][kind+'.builds'] += 1
        if units is not None:state['counts'][kind+'.constructed_units'] += units(value)
        if key is not None:
            started = time.perf_counter()
            state['values'][key] = value
            state['seconds'][kind+'.store'] += time.perf_counter()-started
    return value


def preparation_report():
    state = _active.get()
    if state is None:return None
    return {'schema': 'dwg-pure-preparation-v1', 'namespace': state['namespace'], 'enabled': state['enabled'],
            'counts': dict(sorted(state['counts'].items())), 'seconds': dict(sorted(state['seconds'].items())),
            'scope': 'pure construction only; timings inclusive across nested kinds, do not sum',
            'validator_results_shared': False}

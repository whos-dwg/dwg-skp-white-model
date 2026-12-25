"""Compatibility import for dwg_semantic.sync_decisions."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.sync_decisions", {
    "digest_file": ("dwg_semantic.core.primitives", "digest_file"),
    "runtime_identity": ("dwg_semantic.recognition.decision_binding", "runtime_identity"),
})

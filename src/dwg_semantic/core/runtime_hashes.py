"""Identify the reviewed implementation."""
from __future__ import annotations


def _runtime_digest() -> str:
    from dwg_semantic.core.review_cache import runtime_fingerprint
    return runtime_fingerprint()

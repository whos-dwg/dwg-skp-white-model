"""Compatibility import for dwg_semantic.cli."""
from ._compat import redirect

if __name__ == "__main__":
    from dwg_semantic.workflow.cli import main

    raise SystemExit(main())

redirect(__name__, "dwg_semantic.workflow.cli")

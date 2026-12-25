"""Compatibility import for dwg_semantic.run_monitor."""
from ._compat import redirect

if __name__ == "__main__":
    from dwg_semantic.core.run_monitor import main

    raise SystemExit(main())

redirect(__name__, "dwg_semantic.core.run_monitor")

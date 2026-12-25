"""Development entry point; installed skills use dwg_to_skp.py profiles."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dwg_semantic.source_profiles import main

if __name__ == "__main__":
    raise SystemExit(main())

"""Compatibility import for dwg_semantic.pipeline."""
from ._compat import redirect

if __name__ == "__main__":
    from dwg_semantic.workflow.pipeline import main

    raise SystemExit(main())

redirect(__name__, "dwg_semantic.workflow.pipeline", {'COLORS': ('dwg_semantic.modeling.review_rendering', 'COLORS'),
 '_model_entities': ('dwg_semantic.modeling.source_inventory', '_model_entities'),
 '_points': ('dwg_semantic.modeling.review_rendering', '_points'),
 '_runtime_digest': ('dwg_semantic.core.runtime_hashes', '_runtime_digest'),
 '_short': ('dwg_semantic.modeling.review_rendering', '_short'),
 'draw_svg': ('dwg_semantic.modeling.review_rendering', 'draw_svg'),
 'entity_segments': ('dwg_semantic.recognition.source_geometry', 'entity_segments'),
 'load_job_rules': ('dwg_semantic.recognition.source_profiles', 'load_job_rules'),
 'render_review': ('dwg_semantic.modeling.review_rendering', 'render_review')})

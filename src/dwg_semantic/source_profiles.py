"""Compatibility import for dwg_semantic.source_profiles."""
from ._compat import redirect

if __name__ == "__main__":
    from dwg_semantic.recognition.source_profiles import main

    raise SystemExit(main())

redirect(__name__, "dwg_semantic.recognition.source_profiles", {'SEMANTICS': ('dwg_semantic.recognition.profile_schema', 'SEMANTICS'),
 'SYMBOL_MEANINGS': ('dwg_semantic.recognition.profile_schema', 'SYMBOL_MEANINGS'),
 'SYMBOL_TYPES': ('dwg_semantic.recognition.profile_schema', 'SYMBOL_TYPES'),
 '_TOKEN': ('dwg_semantic.recognition.profile_schema', '_TOKEN'),
 '_fields': ('dwg_semantic.recognition.profile_schema', '_fields'),
 '_terms': ('dwg_semantic.recognition.profile_schema', '_terms'),
 '_text': ('dwg_semantic.recognition.profile_schema', '_text')})

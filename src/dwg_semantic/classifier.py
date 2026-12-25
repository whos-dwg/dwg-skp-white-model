"""Compatibility import for dwg_semantic.classifier."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.classifier", {'_layer_matchers': ('dwg_semantic.recognition.rules', '_layer_matchers'),
 '_merge_rules': ('dwg_semantic.recognition.rules', '_merge_rules'),
 'default_rules_path': ('dwg_semantic.recognition.rules', 'default_rules_path'),
 'load_rules': ('dwg_semantic.recognition.rules', 'load_rules')})

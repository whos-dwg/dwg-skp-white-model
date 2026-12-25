"""Compatibility import for dwg_semantic.material_replay."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.material_replay", {'CATALOG': ('dwg_semantic.geometry.material_catalog', 'CATALOG'),
 'MANIFEST_FIELDS': ('dwg_semantic.recognition.source_construction', 'MANIFEST_FIELDS'),
 'SCHEMA': ('dwg_semantic.geometry.material_catalog', 'SCHEMA'),
 'SEMANTICS': ('dwg_semantic.geometry.material_catalog', 'SEMANTICS'),
 '_comparison': ('dwg_semantic.geometry.material_catalog', '_comparison'),
 'bind': ('dwg_semantic.geometry.material_catalog', 'bind'),
 'capture': ('dwg_semantic.recognition.source_faces', 'capture'),
 'digest': ('dwg_semantic.core.primitives', 'json_sha256'),
 'implementation_identity': ('dwg_semantic.recognition.source_faces', 'implementation_identity'),
 'partition_config': ('dwg_semantic.geometry.material_catalog', 'partition_config'),
 'qualify_materials': ('dwg_semantic.geometry.material_catalog', 'qualify_materials'),
 'refresh_anchors': ('dwg_semantic.geometry.material_catalog', 'refresh_anchors'),
 'shape_of': ('dwg_semantic.recognition.plan_geometry', 'shape_of')})

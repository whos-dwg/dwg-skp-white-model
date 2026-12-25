"""Compatibility import for dwg_semantic.base_assembly."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.base_assembly", {'COMPOSITE_SCHEMA': ('dwg_semantic.recognition.source_composites', 'COMPOSITE_SCHEMA'),
 'DERIVED_FIELDS': ('dwg_semantic.geometry.assembly_contract', 'DERIVED_FIELDS'),
 'assemble_building_base': ('dwg_semantic.geometry.building_geometry', 'assemble_building_base'),
 'finalize_building_base': ('dwg_semantic.geometry.building_geometry', 'finalize_building_base'),
 'attach_job_composites': ('dwg_semantic.recognition.source_composites', 'attach_job_composites')})

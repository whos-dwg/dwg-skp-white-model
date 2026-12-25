"""Fixed modeling standard constants."""
from __future__ import annotations


VERSION = 'fixed-white-model-20261021'

CATEGORIES = ['architectural_wall', 'structural_wall', 'column', 'curtain', 'curtain_accessory', 'lintel']

FIXED = {'version': VERSION, 'slab_assembly_mode': 'whole_uniform_thickness',
         'preserve_openings_and_outer_boundary': True, 'verticals_to_slab_underside': True,
         'stair_opening_scope': 'entire_enclosure_including_landings',
         'fire_door_and_shutter_bodies': 'exclude_3d_keep_opening_evidence'}


def active(decisions):
    return isinstance(decisions.get('modeling_standard'), dict)

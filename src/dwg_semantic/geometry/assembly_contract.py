"""Common building recipe fields and derived rules."""
from __future__ import annotations

import copy


RECIPE_SCHEMA = 'dwg-building-assembly-recipe-v1'

DERIVED_FIELDS = ('prepared_base_height_rules','prepared_categories_by_primary_layer','component_height_rules')


def _assembly_decisions(decisions):
    return {key: value for key, value in decisions.items() if key not in DERIVED_FIELDS}


def _prepared_base_rules(base):
    groups = base['groups']
    categories = {}
    for group in groups:
        categories.setdefault(group['source_layer'], set()).add(group['category'])
    return {
        'prepared_base_height_rules': {
            group['id']: {'base_z_mm': group['base_z_mm'], 'height_mm': group['height_mm']}
            for group in groups if group['category'] != 'slab'
        },
        'prepared_categories_by_primary_layer': {layer: sorted(values) for layer, values in categories.items()},
    }


def prepared_base_decisions(decisions: dict) -> dict:
    """Bind original local heights separately from derived RC fit rules."""
    result = copy.deepcopy(decisions)
    result["component_height_rules"] = copy.deepcopy(decisions.get("prepared_base_height_rules", {}))
    return result

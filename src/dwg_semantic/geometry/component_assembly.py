"""Reviewed organization of independent solids; never a material union.

Assemblies occupy the existing container level. Their editable source-bound
leaves retain category, Tag, geometry and live-sync identity.
"""
import re
from copy import deepcopy

SCHEMA = 'dwg-component-assembly-v1'
CATEGORIES = {'architectural_wall', 'structural_wall', 'column', 'curtain', 'curtain_accessory'}


def descriptor(row):
    value = row.get('component_assembly')
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {'schema', 'id', 'name'}:
        raise ValueError('Component assembly requires exactly schema, id and name')
    if value['schema'] != SCHEMA or row.get('category') not in CATEGORIES:
        raise ValueError('Unsupported component assembly schema or category')
    if not isinstance(value['id'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', value['id']):
        raise ValueError('Component assembly ID must be a bounded stable identifier')
    name = value['name']
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or any(ord(c) < 32 for c in name):
        raise ValueError('Component assembly name must be bounded nonempty text')
    if not row.get('source_entity_ids'):
        raise ValueError('An assembly member must retain its physical source identities')
    return deepcopy(value)


def attach(row, config):
    if 'component_assembly' in config:
        row['component_assembly'] = deepcopy(config['component_assembly'])
    descriptor(row)


def container_name(row):
    value = descriptor(row)
    return (row['category'] + ' / ' + value['name'] + ' [' + value['id'] + ']'
            if value else row['category'])


def container_proof(row):
    value = descriptor(row)
    return {**value, 'category': row['category']} if value else None


def validate_groups(groups):
    seen = {}
    for row in groups:
        value = descriptor(row)
        if value:
            proof = container_proof(row)
            if value['id'] in seen and seen[value['id']] != proof:
                raise ValueError('One assembly ID cannot have conflicting names or categories')
            seen[value['id']] = proof
    return seen


def saved_parent(row, snapshot):
    """Resolve the actual reviewed parent, including assembly intent, fail closed."""
    proof = row.get('provenance') or row
    value = descriptor(proof)
    parents = [p for p in snapshot.get('containers', []) if p['entity_id'] == row.get('parent_entity_id')]
    if not value:
        if any(p.get('component_assembly') is not None for p in parents):
            raise ValueError('Assembly container member is missing its reviewed assembly intent')
        return None
    if len(parents) != 1 or parents[0].get('component_assembly') != container_proof(proof):
        raise ValueError('Actual assembly container does not match its member intent')
    if parents[0].get('name') != container_name(proof) or parents[0].get('locked'):
        raise ValueError('Actual assembly container name or lock differs from reviewed intent')
    return parents[0]['entity_id']

"""Cross-source recognition and exact plan-domain disposition regressions."""

from collections import Counter
import hashlib
from pathlib import Path

import pytest

from dwg_semantic.core.primitives import layer_of
from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.recognition.classifier import classify_document
from dwg_semantic.recognition.network_config import source_network_config
from dwg_semantic.recognition.plan_geometry import SourceIndex
from dwg_semantic.recognition.recognition_settings import recognition_settings
from dwg_semantic.recognition.rules import _matches, default_rules_path, load_rules
from dwg_semantic.recognition.source_entities import entity_key, model_entities
from dwg_semantic.workflow.triage import scheme_clusters
from test_batch_d3b_triage_and_batch_cli import REASON, cli, clusters
from test_candidate_decision_draft import case as candidate_case
from test_classifier import box, line, rectangle


@pytest.fixture
def rules():
    return load_rules(default_rules_path())


def document(entities, resolved=()):
    return {'entities': entities, 'resolved_instances': list(resolved)}


def placed(entity, path):
    row = {**entity, 'entity_id': f'{path}:{entity["handle"]}', 'root_space': '*Model_Space',
           'instance_path': path, 'source_handle': entity['handle'], 'world_extents': entity['local_extents']}
    for field in ('start', 'end', 'vertices'):
        if field in entity:
            row[f'{field}_world'] = entity[field]
    return row


def test_aia_stair_tokens_in_both_recognition_routes(rules):
    layers = ['S-STRS', 'S-STRS-MBND', 'A_STRS', '楼梯', 'A-OBSTRS', 'S-STRSWORD', 'S-STRS1']
    doc = document([dict(line(str(i), layer, (i * 500, 0), (i * 500, 1000)), entity_id=str(i))
                    for i, layer in enumerate(layers)])
    doc['entities'].append(line('wall', 'A-WALL', (0, 2000), (4000, 2000)))
    cfg = source_network_config(SourceIndex(doc), rules, recognition_settings(rules))
    assert set(cfg['stair_layers']) == set(layers[:4])
    slab = classify_document(doc, rules)['automatic_plan']['slab_openings']
    assert {key for row in slab['stair_boundary_review_requests'] for key in row['source_entity_ids']} == set('0123')
    terms = rules['layer_semantics']['curtain']
    assert all(_matches(layer, terms) for layer in ('A-GLAZ', 'A-GLAZ-CURT', 'A-GLAZ-CWMG'))
    assert not _matches('A-SECURITY', terms)


def test_fit_out_symbols_stay_in_reference_accounting(rules):
    layers = ['matong水箱', '2-固定家具', '2-天花', 'K-EQ-HOOD', 'dim', '紧固件',
              'A-ANNO-DIMS', 'P-SANR-FIXT', 'SEALANT', '结构-详图', '帷幕-紧固件',
              'A-FURNITURE', 'A-EQUIPMENT', 'A-ANNOTATION', 'Dimensions']
    resolved = []
    for i, layer in enumerate([*layers, 'RC-SLAB']):
        x = i * 1500
        frame = rectangle(f'frame-{i}', layer, x, 0, 600, 600)
        resolved += [placed(entity, 'F') for entity in [
            frame, line(f'diag-a-{i}', layer, (x, 0), (x + 600, 600)),
            line(f'diag-b-{i}', layer, (x, 600), (x + 600, 0))]]
    root = {'type': 'INSERT', 'handle': 'F', 'owner_block': '*Model_Space', 'layer': '0',
            'block_name': 'Curtain', 'local_extents': box(0, 0, len(layers) * 1500, 600)}
    # The control mark is outside the curtain instance.
    control = [dict(e, owner_block='*Model_Space', instance_path='') for e in resolved[-3:]]
    doc = document([root, *control], resolved[:-3])
    result = classify_document(doc, rules)
    auto = result['automatic_plan']
    refs = {key for row in result['audits']['nonstructural_source_layers'] for key in row['source_entity_ids']}
    assert refs == {entity_key(entity) for entity in resolved[:-3]}
    assert auto['source_accounting']['placed_leaf_objects'] == len(resolved)
    assert not result['components']['columns'] and not auto['columns']
    assert not result['components']['curtain_accessories'] and not auto['facade_systems']
    cut, = auto['slab_openings']['canonical_symbol_cut_regions']
    assert set(cut['source_entity_ids']) == {entity_key(entity) for entity in control}


def wall_loop(prefix, x):
    corners = [(x, 0), (x + 10000, 0), (x + 10000, 10000), (x, 10000)]
    return [dict(line(f'{prefix}-{i}', 'A-WALL', a, b), entity_id=f'{prefix}-{i}')
            for i, (a, b) in enumerate(zip(corners, corners[1:] + corners[:1]))]


@pytest.mark.parametrize('nested', [False, True])
def test_domain_selection_cli_and_plan_use_exact_membership(tmp_path, capsys, rules, nested):
    job, doc, decisions, _ = candidate_case(tmp_path)
    walls = [wall_loop(f'wall-{i}', 16000 * i) for i in range(4)]
    if nested:
        doc.update(entities=[
            {'type': 'INSERT', 'handle': f'R{i}', 'owner_block': '*Model_Space', 'layer': '0',
             'block_name': 'Building plan', 'local_extents': box(i * 16000, 0, i * 16000 + 10000, 10000)}
            for i in reversed(range(4))],
            resolved_instances=[placed(entity, f'R{i}') for i, rows in enumerate(walls) for entity in rows])
    else:
        doc.update(entities=[entity for rows in reversed(walls) for entity in rows], resolved_instances=[])
    # A dimension that spans plans cannot be assigned to a single domain.
    doc['entities'].append(dict(line('shared', 'dim', (100, 8000), (55000, 8000)), entity_id='shared'))
    result = classify_document(doc, rules)
    decisions.update(object_overrides={}, layer_mapping={})
    _write(job / 'classification.json', result)
    _write(job / 'document.json', doc)
    _write(job / 'decisions.json', decisions)
    output = tmp_path / 'domain-triage'
    path = Path(cli(capsys, 'triage', job, '--output', output)['triage'])
    groups = clusters(_read(path), 'plan_domain')
    assert [row['plan_domain_id'] for row in groups] == [f'PLAN-DOMAIN-{n:03d}' for n in range(1, 5)]
    assert [row['root_insert_handle'] for row in groups] == ([f'R{i}' for i in range(4)] if nested else [None] * 4)
    assert all(row['cluster_id'].startswith('CL-DOMAIN-') and row['entity_count'] == 4 for row in groups)
    assert 'PLAN-DOMAIN-004' in (output / 'triage.md').read_text(encoding='utf-8')
    selected = groups[1]
    expected = {key for row in groups if row != selected for key in row['source_ids']}
    base = ('batch-decide', job, '--triage', path)
    action = (*base, '--action', 'select-plan-domain', '--cluster', selected['cluster_id'])
    assert set(cli(capsys, *action, '--dry-run')['source_ids']) == expected
    assert _read(job / 'decisions.json') == decisions
    plan = tmp_path / 'plan.json'
    choice = {'action': 'select-plan-domain', 'clusters': [selected['cluster_id']]}
    _write(plan, [choice, {**choice, 'clusters': [groups[0]['cluster_id']]}])
    assert '互相衝突' in cli(capsys, *base, '--plan', plan, '--dry-run', code=2)['message']
    _write(plan, [choice])
    before = (job / 'document.json').read_bytes()
    receipt = cli(capsys, *base, '--plan', plan, '--apply', *REASON)
    assert not receipt['approval_granted']
    overrides = _read(job / 'decisions.json')['object_overrides']
    assert set(overrides) == expected and all(row['category'] == 'reference' for row in overrides.values())
    assert all(selected['plan_domain_id'] in row['reason'] for row in overrides.values())
    audit = _read(Path(receipt['audit_file']))
    assert audit['batch_operations'][0]['source_ids'] == sorted(expected)
    assert all(not change['before']['exists'] for change in audit['changes'])
    assert (job / 'document.json').read_bytes() == before


@pytest.mark.parametrize('overlap, expected', [(0, 1), (0.8, 2)])
def test_perimeter_assemblies_only_compete_when_they_overlap(rules, overlap, expected):
    wall = wall_loop('wall', 0)
    resolved = []
    for i in range(3):
        x = 100 + (i * 1800 if not overlap else (i % 2) * 360 + (i // 2) * 4000)
        path = f'R/P{i}'
        resolved.append({'type': 'BLOCK_REFERENCE', 'instance_path': path, 'root_space': '*Model_Space',
                         'source_handle': f'P{i}', 'block_name': 'Glazing module', 'layer': 'A-GLAZ-CURT'})
        resolved.append(placed(rectangle(f'glass-{i}', 'A-GLAZ', x, 25, 1800, 20), path))
    root = {'type': 'INSERT', 'handle': 'R', 'owner_block': '*Model_Space', 'layer': '0',
            'block_name': 'Building plan', 'local_extents': box(0, 0, 10000, 10000)}
    doc = document([root], [*resolved, *(placed(entity, 'R') for entity in wall)])
    result = classify_document(doc, rules)
    groups = scheme_clusters(result, {}, {entity_key(e): e for e in model_entities(doc)})
    assert len(groups) == expected
    assert all(group['alternative_scheme_ids'] == [other['scheme_id'] for other in groups if other != group]
               for group in groups)
    assert sum(group['entity_count'] for group in groups) == 3

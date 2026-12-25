"""Single-system gross inputs avoid discarded siblings and remain isolated."""
from copy import deepcopy
import pytest

from dwg_semantic.whole_slabs import gross_configuration


@pytest.mark.parametrize('system_policy', [None, {'enabled': True, 'thickness_mm': 250, 'precision': {'grid': .01}}])
def test_only_selected_system_is_copied_and_global_evidence_is_retained(system_policy):
    copied = []
    class TrackedSystem(dict):
        def __deepcopy__(self, memo):
            copied.append(self['id'])
            return deepcopy(dict(self), memo)
    selected = TrackedSystem(id='chosen', source_sha256='same', extent={'outer': [[0, 0], [100, 0], [100, 80], [0, 80]]},
                             openings=[{'id': 'hole'}], assembly_mode='whole_uniform_thickness')
    if system_policy is not None: selected['step_risers'] = system_policy
    config = {'systems': [selected, *[TrackedSystem(id='other-' + str(i), extent={'outer': [[i, 0]]}) for i in range(31)]],
              'step_risers': {'enabled': True, 'thickness_mm': 200, 'precision': {'grid': .02}},
              'assembly_mode': 'whole_uniform_thickness', 'source_tag_policy': 'original',
              'normalization': {'confirmed': True, 'source_ids': ['A/one', 'A/two'], 'grid_mm': .02},
              'region_overrides': {'source': {'role': 'material', 'nested': [1, 2]}}}
    result = gross_configuration(config, selected)
    assert copied == ['chosen']
    assert [row['id'] for row in result['systems']] == ['chosen']
    assert result['systems'][0]['openings'] == []
    assert result['systems'][0]['assembly_mode'] == result['assembly_mode'] == 'prisms'
    assert result['source_tag_policy'] == 'original'
    assert result['normalization'] == config['normalization'] and result['region_overrides'] == config['region_overrides']
    assert result['step_risers'] == {**(system_policy or config['step_risers']), 'enabled': False}
    assert result['systems'][0]['step_risers'] is result['step_risers']
    assert selected['openings'] == [{'id': 'hole'}] and config['step_risers']['enabled']


def test_same_identity_content_changes_and_consumer_mutation_do_not_reuse_prior_input():
    selected = {'id': 'unchanged', 'source_sha256': 'unchanged', 'instance_path': 'block/1',
                'extent': {'outer': [[0, 0], [100, 0], [100, 80], [0, 80]]}, 'openings': []}
    config = {'systems': [selected], 'precision': {'grid_mm': .01}}
    first = gross_configuration(config, selected)
    first['systems'][0]['extent']['outer'][0][0] = 999
    first['precision']['grid_mm'] = 500
    assert selected['extent']['outer'][0][0] == 0 and config['precision']['grid_mm'] == .01
    selected['extent']['outer'][0][0] = 25
    selected['instance_path'] = 'block/2'
    config['precision']['grid_mm'] = .02
    second = gross_configuration(config, selected)
    assert second['systems'][0]['extent']['outer'][0][0] == 25
    assert second['systems'][0]['instance_path'] == 'block/2' and second['precision']['grid_mm'] == .02
    second['systems'][0]['extent']['outer'][0][0] = -10
    assert selected['extent']['outer'][0][0] == 25

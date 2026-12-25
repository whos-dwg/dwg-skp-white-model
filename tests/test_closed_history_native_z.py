"""Current producers with explicit native read/write substitutes, never live apps."""
from copy import deepcopy
import pytest
from shapely.geometry import Polygon
from dwg_semantic.live_repair import LiveRepairError
from dwg_semantic.model_sync import build_model_sync_plan
from test_slab_elevation_binding_sync import (
    fixture,local,applied,observation,context,assert_matrix,assert_leaf_lineage,
)


def sequential_native_read_substitute(tmp_path):
    c=fixture(tmp_path)
    sill=next(v for v in c['state']['entities']if v['provenance'].get('opening_part_role')=='sill')
    assert sill['height_mm']==sill['provenance']['height_mm']==920
    # Exact same mm -> native inches -> mm form observed in36, not rounded input.
    sill['height_mm']=(920/25.4)*25.4
    assert sill['height_mm']==919.9999999999999 and sill['provenance']['height_mm']==920
    sill['volume_mm3']=Polygon(sill['footprint']['outer']).area*sill['height_mm']
    original=deepcopy(sill);assert_matrix(c,c['state'])
    local(c);assert_matrix(c,c['state'],L=True)
    before=deepcopy(c['state'])
    W=build_model_sync_plan(c['doc'],observation(c,c['W']),before,
        slab_decisions=c['decisions']['slabs'],decision_context=context(c))
    assert W['status']=='ready_to_apply';assert_leaf_lineage(before,W)
    after=applied(before,W)  # Only native create/remove/reuse transport is substituted.
    assert_matrix(c,after,W=True,L=True)
    assert next(v for v in after['entities']if v['entity_id']==original['entity_id'])==original
    return c,after


def test_current_B_local_L_whole_W_native_roundtrip_sill_then_V_zero_delta(tmp_path):
    c,after=sequential_native_read_substitute(tmp_path);saved=deepcopy(after)
    V=build_model_sync_plan(c['doc'],observation(c,c['W']),after,
        slab_decisions=c['decisions']['slabs'],decision_context=context(c))
    assert V['status']=='up_to_date'and not V['targets']and not V['create']
    assert after==saved  # Raw native Z, immutable proof and all unselected metadata stay intact.


def test_actual_and_coupled_recipe_Z_drift_still_fail_historical_constructor(tmp_path):
    c,after=sequential_native_read_substitute(tmp_path)
    for boundary,both in (('top',False),('top',True),('base',False),('base',True)):
        invalid=deepcopy(after)
        row=next(v for v in invalid['entities']if v['provenance'].get('opening_part_role')=='sill')
        assert row['provenance']['source_planar_contract']['precision_mm']==.01
        if boundary=='top':row['height_mm']+=.02
        else:row['base_z_mm']+=.02;row['height_mm']-=.02
        if both:
            row['provenance']['base_z_mm']=row['base_z_mm']
            row['provenance']['height_mm']=row['height_mm']
        row['volume_mm3']=Polygon(row['footprint']['outer']).area*row['height_mm']
        before=deepcopy(invalid)
        with pytest.raises(LiveRepairError,match='Closed-profile (actual leaf|applied history)'):
            build_model_sync_plan(c['doc'],observation(c,c['W']),invalid,
                slab_decisions=c['decisions']['slabs'],decision_context=context(c))
        assert invalid==before

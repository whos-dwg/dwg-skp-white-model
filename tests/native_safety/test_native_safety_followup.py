"""Second-pass independent counterexamples, with production Ruby create_group.

These tests do not access a live app. Layer R+ calls production create_group on
synthetic SketchUp collections with real affine matrix/inverse calculations.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from shapely.geometry import Polygon

from test_native_safety_contract import (source,document,selection,snapshot,poly,entity_id,
                                         plan_add,plan_opening,run_ruby,LiveRepairError)


@pytest.mark.skipif(not os.environ.get('DWG_PILOT_SILL_PLAN'),reason='Recorded fixed pilot inputs explicitly supplied only')
@pytest.mark.parametrize('mutation',['valid','missing','ambiguous','foreign_source','wrong_cap','wrong_opening',
    'missing_source_geometry','unknown_history','overlapping_history','foreign_parent','missing_lineage','removed_role','foreign_host',
    'curved_source','concave_source','unknown_lineage_role_bypass','duplicate_replacement'])
def test_fixed_sill_multileaf_recorded_window_guard(mutation):
    plan=json.loads(Path(os.environ['DWG_PILOT_SILL_PLAN']).read_bytes())
    live=json.loads(Path(os.environ['DWG_PILOT_SILL_SNAPSHOT']).read_bytes())
    assert plan['plan_sha256']=='09f1c57de63b057074447bd4391fa7806b72fb29655acdb0c833b523bcfcccc8'
    row=next(r for r in plan['create']if r['provenance'].get('opening_part_role')=='sill')
    old=next(r for r in live['entities']if r['provenance'].get('opening_part_role')=='sill')
    live['references']=[]  # Production local reader deliberately omits reference rows.
    current_id=row['provenance']['opening_ids'][0]
    historical_id=next(k for k in old['provenance']['opening_ids']if k!=current_id)
    if mutation=='missing':live['entities'].remove(old)
    elif mutation=='ambiguous':
        second=copy.deepcopy(old);second['entity_id']='entity:99999';live['entities'].append(second)
        plan['targets'].append({**copy.deepcopy(next(r for r in plan['targets']if r['entity_id']==old['entity_id'])),'entity_id':second['entity_id']})
    elif mutation=='foreign_source':row['provenance']['source_entity_ids']=['foreign-source::80']
    elif mutation=='wrong_cap':row['height_mm']=800
    elif mutation=='wrong_opening':row['provenance']['opening_ids']=[historical_id]
    elif mutation=='missing_source_geometry':
        key=next(b for b in old['provenance']['source_planar_contract']['opening_bindings']if b['id']==current_id)['source_entity_ids'][0]
        old['provenance']['source_planar_contract']['source_entities'].pop(key)
    elif mutation=='unknown_history':old['provenance']['opening_ids'].append('unknown-opening')
    elif mutation=='overlapping_history':
        contract=old['provenance']['source_planar_contract'];bindings=contract['opening_bindings']
        previous=next(b for b in bindings if b['id']==historical_id)['source_entity_ids'][0]
        current=next(b for b in bindings if b['id']==current_id)['source_entity_ids'][0]
        contract['source_entities'][previous]['vertices_world']=copy.deepcopy(contract['source_entities'][current]['vertices_world'])
    elif mutation=='foreign_parent':row['parent_entity_id']='entity:99999'
    elif mutation=='missing_lineage':row['provenance']['live_repair_replaced_group_ids']=[]
    elif mutation=='removed_role':row['provenance'].pop('opening_part_role')
    elif mutation=='foreign_host':next(b for b in row['provenance']['source_planar_contract']['opening_bindings']if b['id']==current_id)['host_source_entity_ids']=['foreign-source::80']
    elif mutation=='unknown_lineage_role_bypass':
        row['provenance'].pop('opening_part_role');row['provenance']['live_repair_replaced_group_ids']=['unknown-group']
        row['height_mm']=3200
        for point in row['mesh']['vertices']:
            if point[2]==900:point[2]=3200
    elif mutation=='duplicate_replacement':plan['create'].append(copy.deepcopy(row))
    elif mutation in ('curved_source','concave_source'):
        contract=old['provenance']['source_planar_contract']
        key=next(b for b in contract['opening_bindings']if b['id']==current_id)['source_entity_ids'][0]
        source=contract['source_entities'][key]
        if mutation=='curved_source':source['bulges']=[.2,0,0,0]
        else:source['vertices_world']=[{'x':x,'y':y,'z':0}for x,y in [(3300,0),(4500,0),(3900,100),(4500,200),(3300,200)]]
    result=run_ruby({'mode':'fixed_height','snapshot':live,'plan':plan})
    assert result['operations']==[]
    expected=Path(os.environ.get('DWG_TEST_BRIDGE',Path(__file__).resolve().parents[2]/'skills/dwg-layered-skp/scripts/sketchup/dwg_live_repair_bridge.rb'))
    assert Path(result['bridge_source_location'][0]).resolve()==expected.resolve()
    assert result['bridge_sha256']==hashlib.sha256(expected.read_bytes()).hexdigest()
    if mutation=='valid':assert result['accepted'] is True,result
    else:assert result['accepted'] is False and result['code']==('FIXED_SILL_CAP_CHANGED'if mutation=='wrong_cap'else'FIXED_SILL_SCOPE'),result


def test_fixed_sill_single_target_remains_supported():
    from test_fixed_live_standard import fixed_window_snapshot
    from dwg_semantic.live_repair import build_live_repair_plan
    doc,picked,live,_=fixed_window_snapshot()
    plan=build_live_repair_plan(doc,picked,live,action='replace_from_cad')
    result=run_ruby({'mode':'fixed_height','snapshot':live,'plan':plan})
    assert result['accepted'] is True and result['operations']==[],result


def test_n16_distinct_source_layers_cannot_produce_duplicate_group_ids(source):
    doc=document(source,polygons=[poly(source,"A",[[0,0],[1000,0],[1000,200],[0,200]],layer="A-WALL"),
                                 poly(source,"B",[[2000,0],[3000,0],[3000,200],[2000,200]],layer="A-PARTITION")],door=False)
    plan=plan_add(source,doc=doc,picked=selection(source,["A","B"],layer="A-ASSEMBLY"))
    assert len(plan["create"])==2
    identities=[row["group_id"] for row in plan["create"]]
    assert len(set(identities))==len(identities),f"duplicate white-model identities: {identities}"


def test_n17_open_selected_remainder_is_not_silently_discarded(source):
    contour=poly(source,"P1",[[0,0],[1000,0],[1000,200],[0,200]])
    dangling={"entity_id":entity_id(source,"L1"),"handle":"L1","source_handle":"L1","type":"LINE",
              "source_file":source["source_path"],"layer":"A-WALL","original_layer":"A-WALL",
              "effective_layer":"A-WALL","instance_path":"","owner_block":"*Model_Space",
              "start_world":[5000,0,0],"end_world":[5500,0,0]}
    with pytest.raises((LiveRepairError,ValueError)):
        plan_add(source,doc=document(source,polygons=[contour,dangling],door=False),
                  picked=selection(source,["P1","L1"],layer="A-WALL"))


def test_n18_live_add_reuses_existing_reversible_source_tag_mapping(source):
    live=snapshot(source,entities=[])
    live["root"]["tag_mapping"]=[{"source_id":source["source_path"],"source_layer":"A-WALL",
                                  "tag":"MAIN::A-WALL","reason":"source_collision"}]
    plan=plan_add(source,live=live)
    assert plan["create"][0]["tag"]=="MAIN::A-WALL","raw source layer is not always the existing SketchUp Tag"


@pytest.mark.parametrize("transform",[
    {"origin_mm":[300.0,-450.0,0.0],"xaxis":[1.,0.,0.],"yaxis":[0.,1.,0.],"zaxis":[0.,0.,1.]},
    {"origin_mm":[300.0,-450.0,0.0],"xaxis":[0.,1.,0.],"yaxis":[-1.,0.,0.],"zaxis":[0.,0.,1.]}
])
def test_rplus_production_create_group_uses_inverse_parent_and_untagged_faces(source,transform):
    live=snapshot(source,entities=[])
    live["containers"][0]["world_transform"]=transform
    result=run_ruby({"snapshot":live,"plan":plan_add(source,live=live),"production_create":True})
    assert result["accepted"] is True,result
    assert result["operations"]==["start","commit"],result
    assert result["selection_entity_ids"] == [row["entity_id"] for row in result["receipt"]["created"]]


def test_rplus_production_face_creation_failure_aborts_without_partial_commit(source):
    live=snapshot(source,entities=[])
    result=run_ruby({"snapshot":live,"plan":plan_add(source,live=live),"production_create":True,"inject_create_failure":True})
    assert result["accepted"] is False,result
    assert result["operations"]==["start","abort"],result


def test_n03_receipt_race_never_reports_an_applied_operation_as_unexecuted(source,tmp_path):
    from dwg_semantic.pipeline import live_repair_apply_job
    plan=plan_opening(source)
    path=tmp_path/"synthetic-plan.json";path.write_text(json.dumps(plan),encoding="utf-8")
    receipt=tmp_path/"racing-receipt.json"
    committed={"schema":"dwg-skp-live-repair-receipt-v1","action":plan["action"],
               "status":"applied","verified":True,"plan_sha256":plan["plan_sha256"],"model_saved":False}
    def applied(*args,**kwargs):
        receipt.write_text("Evidence appeared during the remote call",encoding="utf-8")
        return copy.deepcopy(committed)
    with patch("dwg_semantic.sketchup_live.apply_live_repair_plan",side_effect=applied) as remote:
        try:
            result=live_repair_apply_job(path,confirmation_sha256=plan["plan_sha256"],receipt_path=receipt)
        except Exception as error:
            assert getattr(error,"applied_receipt",None)==committed, "post-commit receipt failure lost the applied result"
        else:
            assert result["status"]=="applied" and result.get("receipt_persistence_error"),result
        assert remote.call_count==1


@pytest.mark.parametrize("mutation",["missing_truncation_flag","non_boolean_truncation_flag","boolean_returned_count"])
def test_n19_pickfirst_completeness_requires_well_typed_positive_evidence(source,mutation):
    picked=selection(source)
    if mutation=="missing_truncation_flag": picked.pop("truncated")
    elif mutation=="non_boolean_truncation_flag": picked["truncated"]=None
    else: picked["returned_count"]=True
    with pytest.raises((LiveRepairError,ValueError)):
        plan_opening(source,picked=picked)


def rehash(plan):
    body={k:v for k,v in plan.items() if k not in {"plan_sha256","canonical_body_json"}}
    plan["canonical_body_json"]=json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
    plan["plan_sha256"]=hashlib.sha256(plan["canonical_body_json"].encode("utf-8")).hexdigest()
    return plan


@pytest.mark.parametrize("mutation",["unknown_action","remove_action_with_create","wrong_source","invalid_write_policy"])
def test_n20_ruby_plan_schema_is_a_semantic_contract_not_only_self_hash(source,mutation):
    live=snapshot(source,entities=[])
    plan=plan_add(source,live=live)
    if mutation=="unknown_action": plan["action"]="execute_unapproved_change"
    elif mutation=="remove_action_with_create": plan["action"]="remove_wrong"
    elif mutation=="wrong_source":
        plan["source"]["sha256"]="a-different-source"
        plan["source"]["manifest"]["source_sha256"]="a-different-source"
    else: plan["write_policy"]["save_model"]=True
    result=run_ruby({"snapshot":live,"plan":rehash(plan)})
    assert result["accepted"] is False,f"bridge accepted incoherent {mutation} plan: {result}"
    assert result["operations"]==[],f"incoherent plan must be rejected before Undo: {result}"


def test_rplus_real_inspector_accepts_actual_clean_prism_mesh(source):
    live=snapshot(source,entities=[])
    result=run_ruby({"mode":"inspect_geometry","snapshot":live,"plan":plan_add(source,live=live)})
    assert result["accepted"] is True,result
    assert len(result["inspection"]["entities"])==1,result


@pytest.mark.parametrize("mutation",["sloped_top","sheared_top","nested_group"])
def test_rplus_real_inspector_rejects_non_prism_or_unsupported_nested_leaf(source,mutation):
    live=snapshot(source,entities=[])
    result=run_ruby({"mode":"inspect_geometry","snapshot":live,"plan":plan_add(source,live=live),"mutation":mutation})
    assert result["accepted"] is False,f"unsupported {mutation} leaf was certified: {result}"
    assert result["operations"]==[],result


def test_n21_whole_stepped_slab_companion_does_not_disable_bounded_wall_repairs(source):
    live=snapshot(source,entities=[])
    result=run_ruby({"mode":"inspect_geometry","snapshot":live,"plan":plan_add(source,live=live),
                     "mutation":"stepped_slab_companion"})
    assert result["accepted"] is True,"unsupported-to-edit companions must be protected, not poison wall inspection: "+str(result)
    assert "stepped-slab:302" in json.dumps(result["inspection"]),"companion geometry/provenance cannot disappear silently"



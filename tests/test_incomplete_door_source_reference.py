"""Exercise incomplete native frame candidates through recognition and planning."""
from copy import deepcopy

import pytest

from dwg_semantic import default_rules_path
from dwg_semantic.classifier import load_rules
from dwg_semantic.modeling import prepare_model
from dwg_semantic.plan_recognition import recognize_plan
from test_automatic_plan_recognition import container, line, placed, rect, swing_arc


FRAME_IDS = {"frame-a", "frame-b"}
REFERENCE = {"category": "reference", "reason": "Retain these measured frame lines as 2D evidence."}
BLOCKER = "complete_door_assembly_requires_candidate_decision"


def frame_case(*, complete_door=False):
    walls = [rect("wall", "A-WALL", 0, 0, 3200, 180)]
    frames = [line("frame-a", "DOOR", (6000, 0), (6000, 300)),
              line("frame-b", "DOOR", (6000, 300), (6080, 300))]
    document = {"entities": walls + frames}
    if complete_door:
        document["entities"] += [rect("host-left", "A-WALL", -2000, 1900, -50, 2200),
                                  rect("host-right", "A-WALL", 1450, 1900, 3500, 2200),
                                  container("D", "double door", "DOOR")]
        document["resolved_instances"] = [
            placed(line("leaf-left", "DOOR", (0, 2000), (0, 2700)), "D"),
            placed(line("leaf-right", "DOOR", (1400, 2000), (1400, 2700)), "D"),
            swing_arc("arc-left", (0, 2000), (700, 2000), (0, 2700), "D"),
            swing_arc("arc-right", (1400, 2000), (700, 2000), (1400, 2700), "D")]
    rules = load_rules(default_rules_path())
    automatic = recognize_plan(document, rules)
    incomplete = [row for row in automatic["door_assemblies"]
                  if set(row["source_entity_ids"]) == FRAME_IDS]
    assert len(incomplete) == 1
    assert not incomplete[0].get("clearance_footprint")
    decisions = {"layer_mapping": {
        "A-WALL": {"category": "architectural_wall", "height_mm": 3000, "footprint_confirmed": True},
        "DOOR": {"category": "opening", "height_mm": 2110, "footprint_confirmed": True}}}
    return document, {"automatic_plan": automatic}, decisions, incomplete[0]["id"]


def candidate_sources(payload, candidate_id):
    return {key for row in payload["blockers"]
            if row["code"] == BLOCKER and row["candidate_id"] == candidate_id
            for key in row["source_entity_ids"]}


def test_explicit_source_references_remove_only_the_false_frame_blocker():
    document, classification, decisions, candidate_id = frame_case()
    original = deepcopy(document)
    baseline = prepare_model(document, classification, decisions)
    assert candidate_sources(baseline, candidate_id) == FRAME_IDS
    decisions["object_overrides"] = {key: deepcopy(REFERENCE) for key in FRAME_IDS}
    payload = prepare_model(document, classification, decisions)
    assert payload["blockers"] == []
    assert payload["groups"] == baseline["groups"]
    assert {row["id"] for row in payload["references"]} == FRAME_IDS
    accounting = payload["final_source_accounting"]
    assert accounting["all_accounted"]
    assert {row["source_entity_id"] for row in accounting["records"]
            if row["status"] == "reference"} == FRAME_IDS
    assert document == original
    assert decisions["layer_mapping"]["DOOR"]["category"] == "opening"


@pytest.mark.parametrize("choices,expected", [
    ({}, FRAME_IDS),
    ({"frame-a": REFERENCE}, {"frame-b"}),
    ({"frame-a": REFERENCE, "frame-b": {"category": "opening"}}, {"frame-b"}),
    ({"another-source": REFERENCE}, FRAME_IDS),
])
def test_mixed_or_unassigned_sources_still_require_the_actual_remaining_decision(choices, expected):
    document, classification, decisions, candidate_id = frame_case()
    decisions["object_overrides"] = deepcopy(choices)
    payload = prepare_model(document, classification, decisions)
    assert candidate_sources(payload, candidate_id) == expected
    assert payload["opening_audit"] == []


@pytest.mark.parametrize("reason", [None, "", "   ", True, 12])
def test_reference_without_a_valid_explicit_reason_keeps_the_candidate_blocked(reason):
    document, classification, decisions, candidate_id = frame_case()
    decisions["object_overrides"] = {key: {"category": "reference", "reason": reason} for key in FRAME_IDS}
    payload = prepare_model(document, classification, decisions)
    assert candidate_sources(payload, candidate_id) == FRAME_IDS


def test_source_disposition_alone_does_not_override_an_opening_role():
    document, classification, decisions, candidate_id = frame_case()
    decisions["source_dispositions"] = {key: {"status": "reference", "reason": REFERENCE["reason"]}
                                        for key in FRAME_IDS}
    payload = prepare_model(document, classification, decisions)
    assert payload["final_source_accounting"]["counts"]["reference"] == 2
    assert candidate_sources(payload, candidate_id) == FRAME_IDS


def test_reference_frames_preserve_the_complete_door_host_and_clearance():
    document, classification, decisions, candidate_id = frame_case(complete_door=True)
    baseline = prepare_model(document, classification, decisions)
    assert candidate_sources(baseline, candidate_id) == FRAME_IDS
    assert len(baseline["opening_audit"]) == 1
    opening = baseline["opening_audit"][0]
    assert opening["host_ids"]
    decisions["object_overrides"] = {key: deepcopy(REFERENCE) for key in FRAME_IDS}
    payload = prepare_model(document, classification, decisions)
    assert payload["blockers"] == []
    assert payload["opening_audit"] == baseline["opening_audit"]
    assert payload["groups"] == baseline["groups"]
    assert payload["final_source_accounting"]["all_accounted"]


def candidate_reference_case():
    document,classification,decisions,candidate_id=frame_case(complete_door=True)
    # Keep the native opening role and the fixed-policy 2D disposition separate.
    # A candidate decision must not rewrite these raw-source decisions.
    decisions['object_overrides']={'frame-a':{'category':'opening','height_mm':1900,
        'base_z_mm':0,'semantic_subrole':'fire_door_opening','footprint_confirmed':True}}
    decisions['source_dispositions']={key:{'status':'reference',
        'reason':'Retain fixed-policy 2D opening evidence.'}for key in FRAME_IDS}
    return document,classification,decisions,candidate_id


def test_exact_candidate_reference_resolves_final_guard_without_rewriting_raw_opening():
    document,classification,decisions,candidate_id=candidate_reference_case()
    baseline=prepare_model(document,classification,decisions)
    assert candidate_sources(baseline,candidate_id)==FRAME_IDS
    assert baseline['final_source_accounting']['counts'].get('reference',0)>=len(FRAME_IDS)
    decisions['object_overrides'][candidate_id]=deepcopy(REFERENCE)
    before=deepcopy((document,classification,decisions))
    payload=prepare_model(document,classification,decisions)
    assert not candidate_sources(payload,candidate_id)
    # The resolved candidate no longer masks the fallback source checks. These
    # raw LINEs still have an opening role and need their own valid footprint;
    # a candidate reference must not reclassify them or waive that guard.
    expected=[{'code':'unresolved_footprint','entity_id':key,'source_layer':'DOOR','source_type':'LINE'}
              for key in sorted(FRAME_IDS)]
    assert payload['blockers']==expected
    assert payload['groups']==baseline['groups']
    assert payload['opening_audit']==baseline['opening_audit']
    assert len(payload['opening_audit'])==1
    assert payload['final_source_accounting']==baseline['final_source_accounting']
    assert before==(document,classification,decisions)
    assert decisions['object_overrides']['frame-a']['category']=='opening'


@pytest.mark.parametrize('choice',[
    {'category':'reference'},
    {'category':'reference','reason':None},
    {'category':'reference','reason':''},
    {'category':'reference','reason':' \t\n '},
    {'category':'reference','reason':True},
    {'category':'reference','reason':12},
    {'category':'reference','reason':[]},
    {'category':'exclude','reason':'This is not an authorized reference choice.'},
])
def test_candidate_reference_requires_its_exact_role_and_valid_string_reason(choice):
    document,classification,decisions,candidate_id=candidate_reference_case()
    decisions['object_overrides'][candidate_id]=deepcopy(choice)
    before=deepcopy((document,classification,decisions))
    payload=prepare_model(document,classification,decisions)
    if choice['category'] == 'exclude':
        assert not candidate_sources(payload, candidate_id)
        assert {row['entity_id'] for row in payload['blockers'] if row['code'] == 'unresolved_footprint'} == FRAME_IDS
        accounted = {row['source_entity_id']: row for row in payload['final_source_accounting']['records']}
        assert all(accounted[key]['status'] == 'reference' for key in FRAME_IDS)
    else:
        assert candidate_sources(payload,candidate_id)==FRAME_IDS
    assert len(payload['opening_audit'])==1
    assert before==(document,classification,decisions)


def test_candidate_reference_does_not_clear_another_candidate_with_the_same_sources():
    document,classification,decisions,candidate_id=candidate_reference_case()
    original=next(d for d in classification['automatic_plan']['door_assemblies']if d['id']==candidate_id)
    other=deepcopy(original);other['id']='another-frame-assembly'
    classification['automatic_plan']['door_assemblies'].append(other)
    decisions['object_overrides'][candidate_id]=deepcopy(REFERENCE)
    before=deepcopy((document,classification,decisions))
    payload=prepare_model(document,classification,decisions)
    assert not candidate_sources(payload,candidate_id)
    assert candidate_sources(payload,other['id'])==FRAME_IDS
    assert before==(document,classification,decisions)


def test_wrong_candidate_id_cannot_resolve_the_actual_candidate():
    document,classification,decisions,candidate_id=candidate_reference_case()
    decisions['object_overrides']['unrelated-assembly']=deepcopy(REFERENCE)
    payload=prepare_model(document,classification,decisions)
    assert candidate_sources(payload,candidate_id)==FRAME_IDS


@pytest.mark.parametrize('mutation',['missing_host','invalid_height'])
def test_reference_candidate_keeps_normal_door_host_and_dimension_guards(mutation):
    document,classification,decisions,candidate_id=candidate_reference_case()
    decisions['object_overrides'][candidate_id]=deepcopy(REFERENCE)
    if mutation=='missing_host':
        document['entities']=[e for e in document['entities']if e['entity_id']not in {'host-left','host-right'}]
        classification['automatic_plan']['wall_materials']=[c for c in classification['automatic_plan']['wall_materials']
            if not set(c['source_entity_ids'])&{'host-left','host-right'}]
    else:decisions['layer_mapping']['DOOR']['height_mm']=0
    payload=prepare_model(document,classification,decisions)
    assert not candidate_sources(payload,candidate_id)
    codes={row['code']for row in payload['blockers']}
    assert ('opening_hosts_unresolved'in codes if mutation=='missing_host'else BLOCKER in codes)
    assert not payload['opening_audit']

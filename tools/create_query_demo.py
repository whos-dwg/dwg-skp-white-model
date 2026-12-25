"""Create public synthetic L2 inputs; never decode CAD, model or grant approval."""
import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('destination',type=Path)
    args=parser.parse_args();root=args.destination.resolve()
    if root.exists():raise ValueError('Use a new demo directory; existing data is retained')
    project = Path(__file__).resolve().parents[1]
    runtime = project / 'src'
    if not (runtime / 'dwg_semantic').is_dir():
        runtime = project / 'skills/dwg-layered-skp/scripts/runtime'
    for value in reversed(os.environ.get('DWG_SKP_DEPENDENCIES','').split(os.pathsep)):
        if value:sys.path.insert(0,value)
    sys.path.insert(0,str(runtime))
    from dwg_semantic import default_rules_path
    from dwg_semantic.pipeline import inventory_layers,_runtime_digest
    from dwg_semantic.workflow_io import _write,digest_file
    from dwg_semantic.job_context import digest
    root.mkdir(parents=True);source=root/'synthetic-source.txt';source.write_bytes(b'Public synthetic L2 source, not a CAD drawing')
    def footprint(x0,y0,x1,y1):return {'outer':[[x0,y0],[x1,y0],[x1,y1],[x0,y1]],'holes':[]}
    doc={'intake':{'source_path':str(source),'source_sha256':digest_file(source),'units':'mm',
        'input_units':'mm','scale_to_mm':1,'blockers':[],'dependencies':[]},'resolved_instances':[],
        'entities':[{'entity_id':'wall:A','type':'LINE','handle':'H','source_file':str(source),
            'instance_path':'block/one','owner_block':'*Model_Space','layer':'WALL',
            'start':{'x':0,'y':0,'z':0},'end':{'x':10000,'y':0,'z':0}},
          {'entity_id':'context:B','type':'LINE','handle':'H','source_file':str(source),
            'instance_path':'block/two','owner_block':'*Model_Space','layer':'CONTEXT',
            'start':{'x':1e8,'y':0,'z':0},'end':{'x':1e8+1000,'y':0,'z':0}}]}
    dec={'schema':'dwg-skp-decisions-v2','source_sha256':doc['intake']['source_sha256'],
        'notes':'Synthetic draft; no user approval','obsolete_note':'remove this example field',
        'layer_mapping':{'WALL':{'category':'architectural_wall','base_z_mm':0,'height_mm':3000,'thickness_mm':300},
                         'CONTEXT':{'category':'reference','reason':'retained context','base_z_mm':0}}}
    cla={'automatic_plan':{'wall_materials':[{'id':'candidate:wall','source_entity_ids':['wall:A'],
            'source_layer':'WALL','footprint':footprint(0,-200,10000,200)}],
        'facade_systems':[{'id':'demo:frame','hatch_profiles':[{'loop_index':0,'source_entity_ids':['wall:A'],
                                                            'footprint':footprint(0,-250,10000,250)}]}]}}
    job=root/'job';job.mkdir();rules=json.loads(default_rules_path().read_text(encoding='utf-8-sig'))
    for name,value in [('document.json',doc),('decisions.json',dec),('classification.json',cla),('rules.json',rules),
                       ('layers.json',inventory_layers(doc,cla)),('job.json',{})]:_write(job/name,value)
    model={'schema':'dwg-skp-model-v2','units':'mm','source_manifest':deepcopy(doc['intake']),
        'document_digest':digest(doc),'classification_digest':digest(cla),'decisions_digest':digest(dec),
        'groups':[{'id':'material:W','category':'architectural_wall','mode':'solid_extrusion','source_entity_ids':['wall:A'],
            'automatic_recognition_id':'candidate:wall','source_layer':'WALL','tag':'WALL',
            'base_z_mm':0,'height_mm':3000,**footprint(0,-150,6000,150)}],
        'final_source_accounting':{'records':[{'source_entity_id':'wall:A','source_layer':'WALL','status':'pending',
            'reason':'synthetic partial material coverage','component_or_boundary_ids':['material:W'],
            'geometry_validation':{'source_length_mm':10000,'uncovered_length_mm':4000,'plan_boundary_tolerance_mm':.01}}]}}
    _write(job/'model.plan.json',model)
    review={'schema':'dwg-skp-review-v2','status':'blocked','source_sha256':doc['intake']['source_sha256'],
        'runtime_sha256':_runtime_digest(),'input_hashes':{name:digest_file(job/name)for name in
            ('document.json','classification.json','decisions.json','rules.json','model.plan.json')},
        'blockers':[{'code':'synthetic_material_conflict','source_entity_ids':['wall:A'],
            'footprint':footprint(3000,-100,3600,100)}]}
    review['review_sha256']=digest(review);_write(job/'review.json',review)
    patch={'schema':'dwg-job-decision-patch-v1','source_sha256':doc['intake']['source_sha256'],
        'expected_decisions_file_sha256':digest_file(job/'decisions.json'),
        'reason':'Synthetic L2 edit, no human approval','edits':[
            {'op':'set','path':['notes'],'value':'Updated synthetic observation'},
            {'op':'set','path':['review_choices','marker'],'value':'example'},
            {'op':'remove','path':['obsolete_note']},
            {'op':'set','path':['layer_mapping','WALL','height_mm'],'value':None}]}
    _write(root/'edit-patch.json',patch)
    revision={**patch,'reason':'Synthetic separate revision, no approval',
              'edits':[{'op':'set','path':['layer_mapping','WALL','height_mm'],'value':None}]}
    _write(root/'revision-patch.json',revision)
    print(json.dumps({'job':str(job),'edit_patch':str(root/'edit-patch.json'),'revision_patch':str(root/'revision-patch.json'),
        'instance_ref':{'source_file':str(source),'instance_path':'block/one'},
        'profile_ref':{'kind':'facade_hatch_profiles','system_id':'demo:frame','loop_index':0},
        'synthetic_observations_only':True,'approval_granted':False},ensure_ascii=False))


if __name__=='__main__':main()

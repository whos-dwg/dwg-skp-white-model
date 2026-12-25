"""Preserve native scenes and original Tags while revising a bound model copy.

The base file is only read. Its root/container/unchanged leaf identities survive
in memory; removed leaf scene visibility follows explicit modifier lineage.
"""
from __future__ import annotations

import ctypes as C
import hashlib
import json
from pathlib import Path

from dwg_semantic.native.skp_native import P3, Ref, utf


def file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def group_index(api, model):
    entities=api.get('SUModelGetEntities',model)
    roots=api.refs('SUEntitiesGetNumGroups','SUEntitiesGetGroups',entities)
    if len(roots)!=1:
        raise ValueError('Native revision requires exactly one source-bound model root')
    root=roots[0]
    categories={};leaves={};parents={}
    for category in api.refs('SUEntitiesGetNumGroups','SUEntitiesGetGroups',api.get('SUGroupGetEntities',root)):
        name=api.string('SUGroupGetName',category)
        if name in categories:
            raise ValueError('Duplicate category containers in native base')
        categories[name]=category
        children=api.get('SUGroupGetEntities',category)
        for group in api.refs('SUEntitiesGetNumGroups','SUEntitiesGetGroups',children):
            identity=api.read_metadata(api.api.SUGroupToEntity(group),'id')
            if not identity or identity in leaves:
                raise ValueError('Duplicate or missing source leaf ID in native base')
            leaves[identity]=group;parents[identity]=name
    return root,categories,leaves,parents


def visible_state(api, model):
    root,categories,leaves,_=group_index(api,model)
    objects={'root':root,**{'category:'+key:value for key,value in categories.items()},
             **{'leaf:'+key:value for key,value in leaves.items()}}
    scenes=api.refs('SUModelGetNumScenes','SUModelGetScenes',model)
    result=[]
    for scene in scenes:
        state={}
        for key,group in objects.items():
            hidden=C.c_bool()
            api.call('SUSceneGetDrawingElementHidden',scene,api.api.SUGroupToDrawingElement(group),C.byref(hidden))
            state[key]=hidden.value
        result.append(state)
    return result


def protected_snapshot(api, model):
    """Read the supported flat native organization and actual face/inner loops.

    This compares saved geometry, complete source provenance, original approval
    attributes and native parent identities, rather than bounds or volume.
    No geometry tolerance or tessellation approximation is used here.
    """
    root,categories,leaves,parents=group_index(api,model)
    api.bind('SUEntityGetPersistentID',[Ref,C.POINTER(C.c_int64)])
    api.bind('SUEntitiesGetNumInstances',[Ref,C.POINTER(C.c_size_t)])
    api.bind('SUEdgeGetStartVertex',[Ref,C.POINTER(Ref)])
    api.bind('SUEdgeGetEndVertex',[Ref,C.POINTER(Ref)])
    unsupported=('Curves','ArcCurves','GuideLines','Images','SectionPlanes','Texts','Dimensions')
    for kind in unsupported:api.bind('SUEntitiesGetNum'+kind,[Ref,C.POINTER(C.c_size_t)])
    def check_supported(entities):
        for kind in unsupported:
            if api.count('SUEntitiesGetNum'+kind,entities):
                raise ValueError('Additive preservation does not support '+kind+' in source-bound groups; use full intent revision')
    def identity(group):
        value=C.c_int64();api.call('SUEntityGetPersistentID',api.api.SUGroupToEntity(group),C.byref(value))
        return value.value
    def state(group):
        hidden=C.c_bool();drawing=api.api.SUGroupToDrawingElement(group)
        api.call('SUDrawingElementGetHidden',drawing,C.byref(hidden))
        return {'persistent_id':identity(group),'name':api.string('SUGroupGetName',group),
                'transform':list(api.group_transform(group).values),'hidden':hidden.value,
                'assembly_intent':api.read_optional_metadata(api.api.SUGroupToEntity(group),'component_assembly'),
                'tag':api.string('SULayerGetName',api.get('SUDrawingElementGetLayer',drawing))}
    model_entities=api.get('SUModelGetEntities',model)
    check_supported(model_entities)
    if api.edges(model_entities) or api.count('SUEntitiesGetNumFaces',model_entities) or api.count('SUEntitiesGetNumInstances',model_entities):
        raise ValueError('Additive preservation cannot ignore loose geometry outside the model root')
    for group in [root,*categories.values()]:
        entities=api.get('SUGroupGetEntities',group)
        check_supported(entities)
        if (api.count('SUEntitiesGetNumFaces',entities) or api.edges(entities)
                or api.count('SUEntitiesGetNumInstances',entities)):
            raise ValueError('Additive revision supports only flat root/category/leaf groups; use full intent revision')
        transform=list(api.group_transform(group).values)
        if transform!=[1.,0.,0.,0.,0.,1.,0.,0.,0.,0.,1.,0.,0.,0.,0.,1.]:
            raise ValueError('Additive revision does not support transformed root/category containers')
    def ring(loop):
        points=[]
        for vertex in api.refs('SULoopGetNumVertices','SULoopGetVertices',loop):
            p=P3();api.call('SUVertexGetPosition',vertex,C.byref(p));points.append((p.x,p.y,p.z))
        return min(tuple(points[i:]+points[:i])for i in range(len(points)))
    result={}
    for key,group in leaves.items():
        entities=api.get('SUGroupGetEntities',group)
        check_supported(entities)
        if api.count('SUEntitiesGetNumGroups',entities) or api.count('SUEntitiesGetNumInstances',entities):
            raise ValueError('Additive revision cannot flatten nested source leaves; use full intent revision')
        faces=[]
        for face in api.refs('SUEntitiesGetNumFaces','SUEntitiesGetFaces',entities):
            faces.append({'outer':ring(api.get('SUFaceGetOuterLoop',face)),
                'holes':sorted(ring(loop)for loop in api.refs('SUFaceGetNumInnerLoops','SUFaceGetInnerLoops',face))})
        entity=api.api.SUGroupToEntity(group)
        segments=[]
        for edge in api.edges(entities):
            endpoints=[]
            for method in ('SUEdgeGetStartVertex','SUEdgeGetEndVertex'):
                vertex=api.get(method,edge);p=P3();api.call('SUVertexGetPosition',vertex,C.byref(p))
                endpoints.append([p.x,p.y,p.z])
            segments.append(sorted(endpoints))
        # The supported reference writer emits straight edges, or a single
        # anchor guide point for an otherwise empty source leaf.
        guides=[]
        for guide in api.refs('SUEntitiesGetNumGuidePoints','SUEntitiesGetGuidePoints',entities):
            api.bind('SUGuidePointGetPosition',[Ref,C.POINTER(P3)])
            p=P3();api.call('SUGuidePointGetPosition',guide,C.byref(p));guides.append([p.x,p.y,p.z])
        result[key]={**state(group),'root':state(root),'parent':state(categories[parents[key]]),
            'parent_name':parents[key], 'faces':sorted(faces,key=lambda r:json.dumps(r,sort_keys=True)),
            'segments':sorted(segments),'guide_points':sorted(guides),'edge_count':len(segments),
            'attributes':{name:api.read_metadata(entity,name)for name in ('id','provenance','payload_sha256')}}
    # Normalize tuples for stable JSON roundtrips; keep every native coordinate.
    return json.loads(json.dumps(result))


def read_protected_base(binding, payload):
    from dwg_semantic.native.skp_native import Native
    with Native() as api:
        revision=NativeRevision(api,{**payload,'native_base':binding})
        model=revision.create_model()
        try:return protected_snapshot(api,model)
        finally:api.call('SUModelRelease',C.byref(model))


class NativeRevision:
    def __init__(self,api,payload):
        self.api,self.payload=api,payload
        self.binding=payload.get('native_base')
        self.used=set();self.new_groups={};self.original_scenes=[];self.old_visibility=[]
        self.old_tags=[];self.old_leaves={};self.categories={};self.old_parents={}
        self.protected=payload.get('additive_preservation',{}).get('protected_native',{})
        self.preserved=set()

    def create_model(self):
        api=self.api
        if not self.binding:
            return api.create('SUModelCreate')
        path=Path(self.binding['path']).resolve()
        if not path.is_file() or file_sha(path)!=self.binding.get('sha256'):
            raise ValueError('Native base SKP changed after review')
        model=api.create('SUModelCreateFromFile',utf(path))
        try:
            self.root,self.categories,self.old_leaves,self.old_parents=group_index(api,model)
            entity=api.api.SUGroupToEntity(self.root)
            if api.read_metadata(entity,'payload_sha256')!=self.binding.get('payload_sha256'):
                raise ValueError('Native base payload identity differs from the immutable reviewed base')
            source=json.loads(api.read_metadata(entity,'source_manifest'))
            if source.get('source_sha256')!=self.payload.get('source_manifest',{}).get('source_sha256'):
                raise ValueError('Native base and revised plan are from different source files')
            self.original_scenes=api.scene_snapshot(model)
            self.old_visibility=visible_state(api,model)
            self.old_tags=[api.string('SULayerGetName',layer)for layer in api.refs('SUModelGetNumLayers','SUModelGetLayers',model)]
            if self.protected:
                actual=protected_snapshot(api,model)
                if actual!=self.protected:
                    raise ValueError('Additive native base geometry/source/organization differs from reviewed protection')
                planned={r['id']:r for r in [*self.payload['groups'],*self.payload.get('references',[])]}
                for key,row in self.protected.items():
                    if key not in planned or json.loads(row['attributes']['provenance'])!=planned[key]:
                        raise ValueError('Protected original changed; use full intent revision: '+key)
            return model
        except Exception:
            api.call('SUModelRelease',C.byref(model))
            raise

    def root_entities(self, model, metadata):
        api=self.api
        if self.binding:
            api.metadata(api.api.SUGroupToEntity(self.root),metadata)
            return self.root,api.get('SUGroupGetEntities',self.root)
        self.root,entities=api.group(api.get('SUModelGetEntities',model),'DWG model',data=metadata)
        return self.root,entities

    def category_entities(self, root_entities, name):
        if name not in self.categories:
            group,entities=self.api.group(root_entities,name)
            self.categories[name]=group
            return group,entities
        group=self.categories[name]
        return group,self.api.get('SUGroupGetEntities',group)

    def leaf(self,parent,name,category,layer=None,material=None,data=None):
        api=self.api;identity=data['id']
        old=self.old_leaves.get(identity)
        if old is not None and self.old_parents[identity]==category:
            group=old;entities=api.get('SUGroupGetEntities',group)
            api.call('SUEntitiesClear',entities)
            api.call('SUGroupSetName',group,utf(name))
            drawing=api.api.SUGroupToDrawingElement(group)
            if layer:api.call('SUDrawingElementSetLayer',drawing,layer)
            if material:api.call('SUDrawingElementSetMaterial',drawing,material)
            api.metadata(api.api.SUGroupToEntity(group),data)
            self.used.add(identity)
        else:
            group,entities=api.group(parent,name,layer,material,data)
        self.new_groups[identity]=(group,data['provenance'])
        return group,entities

    def retain(self, row, category):
        if row['id'] not in self.protected:return False
        key=row['id']
        if self.old_parents[key]!=category or json.loads(self.protected[key]['attributes']['provenance'])!=row:
            raise ValueError('Protected leaf source or parent changed; use full intent revision: '+key)
        self.used.add(key);self.preserved.add(key)
        return True

    def finish(self,model):
        api=self.api
        if not self.binding:
            return
        if self.protected and self.preserved!=set(self.protected):
            raise ValueError('Additive writer did not retain every protected original')
        scenes=api.refs('SUModelGetNumScenes','SUModelGetScenes',model)
        for identity,group in self.old_leaves.items():
            if identity not in self.used:
                for scene in scenes:
                    api.call('SUSceneSetDrawingElementHidden',scene,api.api.SUGroupToDrawingElement(group),False)
                parent=api.get('SUGroupGetEntities',self.categories[self.old_parents[identity]])
                values=(Ref*1)(api.api.SUGroupToEntity(group))
                api.call('SUEntitiesErase',parent,1,values)
        for scene,state in zip(scenes,self.old_visibility):
            for identity,(group,provenance)in self.new_groups.items():
                ancestors={identity,*provenance.get('host_lineage_ids',[])}
                for key in ('original_component_id','wall_under_roof_original_component_id'):
                    if provenance.get(key):ancestors.add(provenance[key])
                inherited=[state['leaf:'+key]for key in ancestors if 'leaf:'+key in state]
                if inherited and len(set(inherited))>1:
                    raise ValueError('Revised component combines conflicting inherited scene visibility; explicitly split it')
                api.call('SUSceneSetDrawingElementHidden',scene,api.api.SUGroupToDrawingElement(group),
                         inherited[0]if inherited else False)
        if self.protected:
            actual=protected_snapshot(api,model)
            if any(actual.get(key)!=row for key,row in self.protected.items()):
                raise ValueError('Protected native geometry/source/organization changed before save')
        self.expected_visibility=visible_state(api,model)

    def verify(self,model):
        if not self.binding:
            return None
        actual=self.api.scene_snapshot(model)[:len(self.original_scenes)]
        trim=lambda rows:[{key:value for key,value in row.items()if key!='hidden_entity_count'}for row in rows]
        actual_visibility=visible_state(self.api,model)[:len(self.old_visibility)]
        tags={self.api.string('SULayerGetName',layer)for layer in self.api.refs('SUModelGetNumLayers','SUModelGetLayers',model)}
        result={'base_path':self.binding['path'],'base_sha256':self.binding['sha256'],
                'source_file_unchanged':file_sha(self.binding['path'])==self.binding['sha256'],
                'scene_camera_flags_and_layers_preserved':trim(actual)==trim(self.original_scenes),
                'scene_component_visibility_preserved_by_lineage':actual_visibility==self.expected_visibility,
                'all_original_tags_preserved':set(self.old_tags)<=tags,
                'original_scenes':self.original_scenes,'reopened_scenes':actual,
                'reopened_scene_visibility':actual_visibility}
        if self.protected:
            rows=protected_snapshot(self.api,model)
            result['protected_native_fields_preserved']={key:rows.get(key)==row for key,row in self.protected.items()}
            result['protected_originals_preserved']=all(result['protected_native_fields_preserved'].values())
            result['protected_leaves_retained_without_clear']=sorted(self.preserved)
        return result

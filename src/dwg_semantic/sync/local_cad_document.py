"""Reconstruct a scoped CAD document from the current selection."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.recognition.closed_profile_evidence import _native_insunits


def _current_local_document(document,selection,required,*,closed_profiles=False,native_units=False):
    from dwg_semantic.geometry.openings.selection_openings import _selection_errors
    from dwg_semantic.intake.cad_selection import require_fresh_selection
    from dwg_semantic.sync.native_contours import _native_xy
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    require_fresh_selection(selection)
    _,scale=_selection_errors(selection,document)
    if closed_profiles or native_units:
        baseline=_native_insunits(document)
        if baseline is None:
            raise ValueError('Closed-profile original native INSUNITS metadata is unavailable; local sync capability requires source evidence')
        actual=selection.get('context',{}).get('insertion_units_code')
        if type(actual) is not int or actual!=baseline:
            raise ValueError('Closed-profile actual CAD INSUNITS metadata is missing or changed')
    entities={entity_key(e):e for e in model_entities(document)}
    matches={}
    objects=selection['objects']
    for obj in objects:
        handle=str(obj.get('handle')or'')
        found=[k for k,e in entities.items()if str(e.get('source_handle',e.get('handle','')))==handle]
        if len(found)!=1:raise ValueError('Selected native handle does not identify one complete placed source leaf')
        if entities[found[0]].get('instance_path'):
            raise ValueError('Nested local dependency requires an actual complete placed-leaf read; no implicit whole-model expansion')
        if found[0]in matches:raise ValueError('Duplicate native selection ownership')
        matches[found[0]]=obj
    local_scope_guard([{'source_planar_contract':{'source_entity_ids':sorted(required)}}],set(matches))
    replacements={}
    for k,obj in matches.items():
        if k not in required:continue
        original=entities[k];g=obj.get('geometry')or{}
        if str(obj.get('properties',{}).get('Layer')or'')!=original.get('layer'):
            raise ValueError('Native local source layer changed; semantic role must be rebound')
        if original.get('type')in ('LINE','LWPOLYLINE','POLYLINE'):
            coords,z=_native_xy(obj,scale)
            if closed_profiles and original['type']!='LINE':
                from dwg_semantic.sync.native_contours import _native_polygon
                _native_polygon(obj,scale)
            if (original['type']=='LINE')!=(obj['object_type']=='AcDbLine'):
                raise ValueError('Native source type changed; current role must be rebound')
            row=deepcopy(original)
            for field in ('vertices','vertices_world','curve_points','curve_points_world','start','end','start_world','end_world','segments'):
                row.pop(field,None)
            values=[{'x':x,'y':y,'z':z}for x,y in coords]
            if original['type']=='LINE':row.update(start_world=values[0],end_world=values[-1])
            else:row.update(vertices_world=values,closed=g.get('Closed')is True,bulges=list(g.get('Bulges',[])))
            row['length']=float(g['Length'])*scale
            if g.get('Area')is not None:row['area']=float(g['Area'])*scale**2
            bounds=obj['bounding_box']
            row['world_extents']={key:{axis:float(v)*scale for axis,v in zip(('x','y','z'),bounds[value])}
                                  for key,value in (('min','minimum'),('max','maximum'))}
            row['local_extents']=deepcopy(row['world_extents'])
            row['layer']=str(obj.get('properties',{}).get('Layer')or'')
            if row['layer']!=original.get('layer'):raise ValueError('Native local source layer changed; semantic role must be rebound')
            replacements[k]=row
        elif original.get('type')=='ARC'and obj.get('object_type')=='AcDbArc':
            # Local sync preserves the existing door symbol. An edited symbol
            # needs a new explicit opening binding; no stale tessellation is
            # reused when its actual native construction changes.
            for field,native in (('center_world','Center'),('start_world','StartPoint'),('end_world','EndPoint')):
                expected=original.get(field)
                actual=g.get(native)
                if not isinstance(expected,dict)or not isinstance(actual,list)or len(actual)!=3:
                    raise ValueError('Complete fresh native arc construction required in local dependencies')
                if any(float(expected[a])!=float(v)*scale for a,v in zip(('x','y','z'),actual)):
                    raise ValueError('Local opening arc changed; explicit opening continuity required')
            if float(original.get('radius_mm',original.get('radius',0)))!=float(g.get('Radius',-1))*scale:
                raise ValueError('Local opening arc radius changed')
            import math
            for native,key,degree in (('StartAngle','start_angle','start_angle_deg'),('EndAngle','end_angle','end_angle_deg')):
                angle=original.get(key)
                if angle is None and degree in original:angle=math.radians(original[degree])
                if angle is None or g.get(native)!=angle:raise ValueError('Complete unchanged native opening arc sweep required')
            if g.get('Normal')!=[0,0,1]or g.get('Thickness')!=0:
                raise ValueError('Native local arc plane or thickness is unsupported')
            replacements[k]=deepcopy(original)
        else:
            raise ValueError('Local planar dependency native type requires a complete supported leaf geometry read')
    result=deepcopy(document)
    for field in ('entities','resolved_instances'):
        result[field]=[deepcopy(replacements.get(entity_key(e),e))for e in document.get(field,[])]
    return result,set(matches)


def local_scope_guard(proofs, selected_source_ids):
    """Never expand a real selection to satisfy a shared arrangement."""
    for proof in proofs:
        c=proof.get('source_planar_contract') or proof.get('source_construction')
        if c and not set(c.get('source_entity_ids',[]))<=set(selected_source_ids):
            missing=sorted(set(c['source_entity_ids'])-set(selected_source_ids))
            raise ValueError('Local selection lacks complete planar-contract dependencies; scope was not expanded; missing source IDs: '+', '.join(missing))

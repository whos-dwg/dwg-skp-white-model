"""Reconstruct spatially coupled source domains independently; never crop a host."""
from collections import defaultdict
from copy import copy

from shapely.geometry import box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import polygon_parts as parts
from dwg_semantic.core.review_cache import cached_calculation


def _subset(index, identities):
    result=copy(index)
    result.by_id={k:index.by_id[k]for k in sorted(identities)}
    result.entities=list(result.by_id.values())
    for field in ('layers','planes','lines_by_id'):
        setattr(result,field,{k:getattr(index,field)[k]for k in result.by_id})
    result.lines=[line for k in result.by_id for line in result.lines_by_id[k]]
    result.line_ids=[k for k in result.by_id for _ in result.lines_by_id[k]]
    result.tree=STRtree(result.lines)
    result.normalization_audits=[]
    result.geometry_errors=[row for row in index.geometry_errors if set(row['source_entity_ids'])&identities]
    return result


def source_domain_indices(index,cfg,active):
    """The identical uncropped native source scopes for recognition and recipes."""
    layers=set(cfg['wall_layers']+cfg['column_layers']+cfg['window_layers']+cfg['door_layers'])
    shapes=[line.buffer(cfg['host_search_mm']+cfg['frame_recess_mm'],cap_style=2)
            for k in sorted(active) if index.layers[k]in layers for line in index.lines_by_id[k]]
    # Envelopes merge contained islands/columns into the complete enclosing
    # building domain. Long source curves remain intact in every dependency.
    domains=parts(unary_union([box(*row.bounds)for row in parts(unary_union(shapes))]))
    if not domains or len(domains)>64:
        return [(_subset(index, active) if active != index.by_id.keys() else index, None)]
    geometries=[]
    for k in sorted(active):
        lines=index.lines_by_id[k]
        if lines:
            geometries.append((k,unary_union(lines)))
    tree=STRtree([row[1]for row in geometries])
    output=[]
    for domain in sorted(domains,key=lambda shape:shape.bounds):
        identities={geometries[int(i)][0]for i in tree.query(domain,predicate='intersects')}
        subset=_subset(index,identities)
        output.append((subset,list(domain.bounds)))
    return output


def reconstruct_scopes(index,cfg,active,*,source_document=None,decisions=None):
    from dwg_semantic.recognition.source_network import _reconcile_graphic_openings, reconstruct
    domains=source_domain_indices(index,cfg,active)
    if len(domains)==1 and domains[0][1]is None:
        return reconstruct(domains[0][0],cfg,source_document=source_document,decisions=decisions)
    outputs=[];scope_audit=[]
    for subset,bounds in domains:
        identities=set(subset.by_id)
        ancestors={path:index.containers[path] for entity in subset.entities for path,_ in index.ancestors(entity)}
        row=cached_calculation('coupled_source_domain',{'entities':subset.entities,'ancestors':ancestors,
            'linework':{k:[line.wkb_hex for line in subset.lines_by_id[k]]for k in subset.by_id},
            'planes':subset.planes,
            'config':cfg,'precision':index.precision,
            **({'native_throat_context':{'document':source_document,'decisions':decisions}}if any(
                r.get('native_endcap_throat')is not None for r in cfg['opening_host_alignment_overrides'].values())else{})},
            lambda:reconstruct(subset,cfg,source_document=source_document,decisions=decisions))
        outputs.append(row)
        scope_audit.append({'bounds_mm':bounds,'source_entity_ids':sorted(identities)})
    result={key:[]for key in ('walls','columns','railings','openings','unresolved_openings')}
    for key in result:
        found={}
        for output in outputs:
            for row in output[key]:
                identity=row.get('id') or str(row)
                if identity in found and found[identity]!=row:
                    raise ValueError('Source-domain overlap produced conflicting candidates')
                found[identity]=row
        result[key]=list(found.values())
    # An opening wider than the wall-scope search buffers can span two
    # independently reconstructed wall islands. Match its graphics against
    # the complete material afterwards, without widening either wall scope.
    if len(domains) > 1:
        result["openings"] = _reconcile_graphic_openings(
            _subset(index, active), result["walls"] + result["columns"], cfg,
            result["openings"], result["unresolved_openings"])
    slab=outputs[0]['slab_openings']
    result['slab_openings']={key:[]for key,value in slab.items()if isinstance(value,list)}
    for key in result['slab_openings']:
        found={}
        for output in outputs:
            for row in output['slab_openings'][key]:
                found[row.get('id')or str(row)]=row
        result['slab_openings'][key]=list(found.values())
    result['slab_openings'].update({key:value for key,value in slab.items()if not isinstance(value,(list,dict))})
    counts=defaultdict(int)
    for output in outputs:
        for key,value in output['slab_openings']['counts'].items():counts[key]+=value
    result['slab_openings']['counts']=dict(counts)
    result['audit']={'spatial_dependency_scopes':scope_audit,'regions':[o['audit']for o in outputs],
        'source_entity_ids':sorted({k for o in outputs for k in o['audit']['source_entity_ids']}),
        'wall_area_mm2':sum(o['audit']['wall_area_mm2']for o in outputs),
        'column_area_mm2':sum(o['audit']['column_area_mm2']for o in outputs),
        'repairs':[row for o in outputs for row in o['audit']['repairs']],
        'source_symbol_voids':[row for o in outputs for row in o['audit']['source_symbol_voids']]}
    return result

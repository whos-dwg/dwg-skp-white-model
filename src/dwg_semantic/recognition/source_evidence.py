"""Reverse evidence checks and local source cells; no case names or geometry edits."""
import math

from shapely.geometry import LineString, MultiPoint, Point
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import encode_polygon as footprint
from dwg_semantic.recognition.plan_geometry import node_linework, shape_of, stable_id


def local_symbol_audit(index, cfg):
    """Query each crossing locally, independently of the material solver's cells.

    Only actual coplanar source segments can close a region. No box/hull/snap
    boundary is ever used. A hull is used only as a spatial query envelope.
    """
    roles = set(sum((cfg.get(k, []) for k in ('wall_layers','column_layers','boundary_layers',
        'window_layers','door_layers','perimeter_support_layers','symbol_layers')), []))
    marks = [(k,l) for k in sorted(index.by_id) if index.layers[k] in cfg['symbol_layers']
             and index.by_id[k].get('type') == 'LINE' and not index.planes[k]['nonplanar']
             for l in index.lines_by_id[k] if l.length > cfg['minimum_diagonal_projection_mm']*2]
    tree = STRtree([l for _,l in marks]); output = {}; tested = set(); unresolved=[]
    for no,(key,line) in enumerate(marks):
        for other_no in tree.query(line):
            j = int(other_no)
            if j <= no: continue
            other_id, other = marks[j]
            if key == other_id: continue
            plane = index.planes[key]['plane_z_mm']
            if abs(plane-index.planes[other_id]['plane_z_mm']) > index.precision: continue
            hit = line.intersection(other)
            if hit.geom_type != 'Point': continue
            # End-to-end framing and shallow intersecting leaders aren't X marks.
            if any(min(l.project(hit), l.length-l.project(hit)) <= index.precision for l in (line,other)): continue
            u = [(line.coords[-1][a]-line.coords[0][a])/line.length for a in (0,1)]
            v = [(other.coords[-1][a]-other.coords[0][a])/other.length for a in (0,1)]
            if abs(u[0]*v[1]-u[1]*v[0]) < .001: continue
            pair = tuple(sorted((key,other_id)))
            if pair in tested: continue
            tested.add(pair)
            endpoints = [*line.coords,*other.coords]
            query = MultiPoint(endpoints).convex_hull.buffer(max(cfg['cross_endpoint_membership_mm'],cfg.get('maximum_paired_width_mm',0)))
            ids = {index.line_ids[int(i)] for i in index.tree.query(query)}-{key,other_id}
            ids = {k for k in ids if index.layers[k] in roles and not index.planes[k]['nonplanar']
                   and abs(index.planes[k]['plane_z_mm']-plane) <= index.precision
                   and index.by_id[k].get('type') not in {'ARC','CIRCLE','HATCH'}}
            defining=set(sum((cfg.get(k,[]) for k in ('wall_layers','column_layers','window_layers','door_layers')),[]))
            candidates=[]
            # Boundary-role lines can include projections across a genuine
            # opening. A second view uses only confirmed material-defining
            # roles. It still needs a complete actual source perimeter, and
            # records every omitted internal source line for the preview.
            for basis,view in [('configured_source_boundaries',ids),
                               ('material_defining_source_boundaries',{k for k in ids if index.layers[k] in defining})]:
                lines = [l for k in sorted(view) for l in index.lines_by_id[k] if l.intersects(query)]
                raw=unary_union(lines);network=node_linework(lines,index.precision)
                displacement=raw.hausdorff_distance(network) if not network.is_empty else 0
                candidates=[]
                for p in polygonize(network):
                    if p.area < cfg['minimum_region_area_mm2'] or not p.contains(hit): continue
                    if any(l.intersection(p).length < l.length*cfg['minimum_cross_inside_ratio'] for l in (line,other)): continue
                    if MultiPoint(endpoints).convex_hull.area < p.area*cfg['minimum_cross_inside_ratio']: continue
                    if max(Point(q).distance(p.boundary) for q in endpoints) > cfg['cross_endpoint_membership_mm']: continue
                    refs = index.refs(p.boundary, view)
                    if not refs or all(index.layers[k] in cfg['column_layers'] for k in refs): continue
                    ignored=sorted(k for k in ids-view if any(l.intersection(p).length>index.precision for l in index.lines_by_id[k]))
                    candidates.append((p,refs,basis,displacement,ignored))
                if len(candidates)==1:break
            if len(candidates) != 1:
                # Strong native X forms must not disappear just because no
                # closed region survived. Less certain crossings stay outside
                # this supported-form audit rather than pretending to be cuts.
                centered=all(abs(l.project(hit)/l.length-.5)<.05 for l in (line,other))
                if centered and min(line.length,other.length)/max(line.length,other.length)>.9:
                    unresolved.append({'id':stable_id('SOURCE-SYMBOL-REVIEW',pair),
                        'source_entity_ids':list(pair),'mark_source_entity_ids':list(pair),
                        'source_plane_z_mm':plane,'locator_bounds_mm':list(MultiPoint(endpoints).bounds),
                        'status':'source_symbol_boundary_requires_review',
                        'reason':'Strong crossing source mark has no unique complete coplanar boundary; no box or hull was substituted.'})
                continue
            p,refs,basis,displacement,ignored = candidates[0]
            identity = stable_id('LOCAL-SOURCE-SYMBOL', sorted(set(refs)|set(pair)), p)
            output[identity] = {'id':identity,'category':'opening','kind':'bounded_crossed_source_region',
                'source_entity_ids':sorted(set(refs)|set(pair)), 'source_layers':sorted({index.layers[k] for k in set(refs)|set(pair)}),
                'mark_source_entity_ids':list(pair),'boundary_source_entity_ids':refs,
                'source_plane_z_mm':plane,'footprint':footprint(p),'area_mm2':p.area,
                'boundary_basis':'unique_closed_local_coplanar_source_cell_without_generated_boundary',
                'boundary_role_view':basis,'ignored_internal_projection_source_entity_ids':ignored,
                'source_normalization_audit':{'precision_mm':index.precision,'maximum_boundary_displacement_mm':displacement,
                    'method':'existing_shared_endpoint_normalization_no_added_closure_segment'},
                'status':'automatic_plan_candidate_requires_review'}
    return {'regions':list(output.values()),'review_requests':unresolved}


def local_crossed_regions(index,cfg):
    return local_symbol_audit(index,cfg)['regions']


def merge_crossed_regions(existing, additional, precision):
    result = list(existing)
    for row in additional:
        p = shape_of(row)
        matches = [r for r in result if abs(r['source_plane_z_mm']-row['source_plane_z_mm']) <= precision
                   and shape_of(r).symmetric_difference(p).area <= precision*max(p.length,shape_of(r).length)]
        if matches:
            for r in matches:
                for key in ('source_entity_ids','mark_source_entity_ids','boundary_source_entity_ids'):
                    r[key] = sorted(set(r.get(key,[]))|set(row.get(key,[])))
        else: result.append(row)
    return result


def symbol_disposition_audit(classification, payload, decisions):
    """An entire layer's reference choice cannot swallow a proved hole mark.

    Ownership still comes from explicit slab decisions. This check never assigns
    a symbol to every intersecting floor. Exact retain/exclude overrides remain
    valid, with their reasons visible in the ledger.
    """
    automatic = classification.get('automatic_plan',{})
    opening = automatic.get('slab_openings',{})
    candidates = opening.get('canonical_symbol_cut_regions',[])
    config = decisions.get('slabs',{})
    systems = config.get('systems',[])
    if not systems: return {'schema':'dwg-symbol-dispositions-v1','scope':'no_slab_decisions', 'entries':[], 'blockers':[]}
    overrides = config.get('region_overrides',{})
    entries, blockers = [], []
    actual = {(r.get('system_id'),r.get('id')):r for r in payload.get('slab_audit',{}).get('openings',[])}
    for row in opening.get('source_symbol_review_requests',[]):
        from dwg_semantic.recognition.slab_rules import _region_decision
        decision=_region_decision(row['id'],[{'source_entity_ids':row['source_entity_ids']}],[],overrides)
        targets=[{'system_id':s['id'],'opening_id':h['id']} for s in systems for h in s.get('openings',[])
            if set(row['mark_source_entity_ids'])<=set(h.get('source_entity_ids',[]))
            and actual.get((s['id'],h['id']),{}).get('status')=='targeted_through_opening']
        explicit=decision['action'] in {'retain','exclude','level_change'} and not decision['issues']
        entries.append({**row,'targets':targets,'status':'explicit_non_opening'if explicit else
            'verified_explicit_subtraction'if targets else'source_symbol_boundary_requires_review'})
        if not explicit and not targets:
            blockers.append({'code':'source_symbol_boundary_requires_review','candidate_id':row['id'],
                'source_entity_ids':row['source_entity_ids'],'locator_bounds_mm':row['locator_bounds_mm']})
    for row in candidates:
        ids = row.get('mark_source_entity_ids') or row.get('symbol_source_entity_ids') or row['source_entity_ids']
        from dwg_semantic.recognition.slab_rules import _region_decision
        decision = _region_decision(row['id'],[{'source_entity_ids':row['source_entity_ids']}],[],overrides)
        entry = {'candidate_id':row['id'], 'source_entity_ids':row['source_entity_ids'],
                 'mark_source_entity_ids':ids,'footprint':row['footprint'],'targets':[]}
        effective = row.get('effective_decision',{})
        if decision['issues']:
            blockers.extend(decision['issues']); entry['status']='invalid_exact_override'
        elif decision['action'] in {'retain','exclude','level_change'} or effective.get('action') in {'retain','exclude','level_change'}:
            entry.update(status='explicit_non_opening', decision=decision if decision.get('reason') else effective)
        else:
            p = shape_of(row); tolerance = max(.001,p.length*.01)
            for system in systems:
                for hole in system.get('openings',[]):
                    if not set(ids) <= set(hole.get('source_entity_ids',[])): continue
                    audit = actual.get((system['id'],hole['id']))
                    if audit and audit.get('status') == 'targeted_through_opening':
                        missing = p.difference(shape_of(hole)).area
                        if missing <= tolerance:
                            entry['targets'].append({'system_id':system['id'],'opening_id':hole['id'],'uncovered_area_mm2':missing})
            entry['status'] = 'verified_explicit_subtraction' if entry['targets'] else 'missing_model_disposition'
            if not entry['targets']:
                blockers.append({'code':'source_symbol_missing_model_disposition', 'candidate_id':row['id'],
                    'source_entity_ids':row['source_entity_ids'], 'mark_source_entity_ids':ids,
                    'locator_bounds_mm':list(p.bounds),
                    'required':'bind_source_region_to_intended_slabs_or_exact_source_non_opening_decision'})
        entries.append(entry)
    return {'schema':'dwg-symbol-dispositions-v1','scope':'recognized_bounded_slab_symbols_not_all_possible_CAD_symbols',
            'entries':entries,'blockers':blockers}

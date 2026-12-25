"""Local XY evidence presentation; no recognition, recipe, SDK or role decisions."""
import json
import math
import os
from copy import deepcopy
from html import escape
from itertools import groupby
from pathlib import Path

from shapely import intersection, intersects, to_wkt, wkt
from shapely.errors import ShapelyError
from shapely.geometry import box
from shapely.ops import unary_union

from dwg_semantic.core.issues import WorkflowError, issue_identities
from dwg_semantic.core.primitives import finite_number
from dwg_semantic.core.workflow_io import _write
from dwg_semantic.recognition.plan_geometry import shape_of

COLORS={'context':'#afb6c2','source':'#263548','candidate':'#2676c8',
        'material':'#2c936b','historical':'#8f789d','gap':'#d33e46','conflict':'#a32c92','form_gap':'#e5a13e'}


def geometry(row):
    try:
        shape=shape_of(row)
        return shape if shape.is_valid and not shape.is_empty else None
    except(KeyError,TypeError,ValueError,AttributeError,ShapelyError):return None


def pieces(shape):
    if shape.geom_type in {'Polygon','LineString','Point'}:return [shape]
    return [p for g in getattr(shape,'geoms',[])for p in pieces(g)]


def render_source_map(output,index,scope,candidates,payload,basis,remainders,issues,origins,*,bounds=None,issue_indices=(),source_sha256=None,input_file_hashes=None,candidate_forms=()):
    output=Path(output);entries=[];notes=[];unavailable=[]
    for i in issue_indices:
        if isinstance(i,bool)or not isinstance(i,int)or i<0 or i>=len(issues):
            raise WorkflowError('局部圖 issue-index 不存在或型別錯誤：'+str(i))
    if bounds is not None and(not isinstance(bounds,(list,tuple))or len(bounds)!=4 or
        not all(finite_number(v)for v in bounds)or bounds[2]<=bounds[0]or bounds[3]<=bounds[1]):
        raise WorkflowError('map-bounds 需要有限的 xmin ymin xmax ymax。')
    focus_ids=set(scope['direct_source_ids']);component_focus=set();candidate_focus=set()
    if issue_indices:
        focus_ids=set()
        for i in issue_indices:
            row=issues[i]if isinstance(issues[i],dict)else{}
            identities = set(issue_identities(row))
            focus_ids.update(identities & index.by_id.keys())
            component_focus.update(identities)
            candidate_focus.update(identities)
    def add(kind,identity,shape,**metadata):
        if shape is not None and not shape.is_empty:
            entries.append({'kind':kind,'id':identity,'shape':shape,**metadata})
    for key in index.by_id:
        if key not in focus_ids:continue
        if not index.lines_by_id.get(key):unavailable.append({'kind':'source','id':key,'field':'source_linework','reason':'no_line_geometry'})
        for shape in index.lines_by_id.get(key,[]):add('source',key,shape,ref={'kind':'source','source_entity_id':key})
    for i,row in enumerate(candidates):
        if issue_indices and not(set(row.get('source_entity_ids',[]))&focus_ids or row.get('id')in candidate_focus):continue
        ref=row.get('candidate_ref')
        label=row.get('id')or str(row.get('system_id','profile'))+'/loop '+str(row.get('loop_index','?'))
        shape=geometry(row) or geometry(row.get('clearance_footprint') or {})
        if shape is None and row.get('id') in candidate_focus:
            lines = [line for key in row.get('source_entity_ids', []) for line in index.lines_by_id.get(key, [])]
            if lines:
                shape = unary_union(lines)
        if shape is None:unavailable.append({'kind':'candidate','ref':ref,'field':'footprint','reason':'missing_or_invalid_geometry'})
        add('candidate',label,shape,ref=deepcopy(ref),evidence={'artifact':'candidates','pointer':'/candidates/'+str(i)})
    groups={r.get('id'):r for r in(payload or{}).get('groups',[])}
    selected_groups={key:row for key,row in groups.items()if key in component_focus or set(row.get('source_entity_ids',[]))&focus_ids}
    for key,row in selected_groups.items():
        if geometry(row)is None:unavailable.append({'kind':'material','id':key,'field':'footprint','reason':'missing_or_invalid_geometry'})
        add('material'if basis['state']=='current'else'historical',key,geometry(row),
            ref={'kind':'component','component_id':key},validity=basis['state'])
    for opening in (payload or {}).get('opening_audit', []):
        key = opening.get('id')
        if key in component_focus:
            add('candidate', key, geometry(opening.get('clearance_footprint') or {}),
                ref={'kind': 'opening', 'opening_id': key}, validity=basis['state'])
    for row in candidate_forms:
        if issue_indices and not(set(row.get('source_entity_ids',[]))&focus_ids or row.get('candidate_id')in candidate_focus):continue
        for part in row.get('uncovered_footprints',[]):
            add('form_gap',row['candidate_id'],geometry(part),ref=row['candidate_ref'],
                validity=row['coverage_state'],semantic_state=row['role_state'],
                method='XY_shared_source_same_category_only_not_approved_material')
    gap_count=0
    for row in remainders:
        key=row['source_entity_id']
        if key not in focus_ids:continue
        shape=None;method=None
        if basis['state']=='current'and row.get('uncovered_geometry_wkt'):
            try:shape=wkt.loads(row['uncovered_geometry_wkt']);method='existing_remainder_geometry'
            except(ValueError,TypeError,ShapelyError):pass
        if(shape is None and basis['state']=='current'and row.get('coverage_status')=='partial'and
           not row.get('authorized_rc_subtraction_original_ids')):
            # Use actual bound footprints only for a display difference, and
            # require agreement with the existing producer's lineal measurement.
            record=(row.get('geometry_validation')or{})
            total,missing=record.get('source_length_mm'),record.get('uncovered_length_mm')
            identities=row.get('component_ids',[])
            material=[geometry(groups[k])for k in identities if k in groups]
            if identities and len(material)==len(identities)and all(p is not None for p in material)and all(finite_number(v)for v in(total,missing)):
                original=unary_union(index.lines_by_id.get(key,[]))
                tolerance=record.get('plan_boundary_tolerance_mm',index.precision)
                if finite_number(tolerance)and tolerance>=0 and abs(original.length-total)<=max(.1,total*1e-6):
                    coverage=list(material)
                    for opening in(payload or{}).get('opening_audit',[]):
                        if set(opening.get('host_ids',[]))&set(identities):
                            part=geometry(opening.get('clearance_footprint',{}))
                            if part is not None:coverage.append(part)
                    difference=original.difference(unary_union(coverage).buffer(tolerance))
                    if abs(difference.length-missing)<=max(.1,total*1e-6):
                        shape=difference;method='display_difference_of_bound_source_and_material_agrees_with_accounting'
        if shape is not None and not shape.is_empty:
            add('gap',key,shape,method=method,evidence=row.get('evidence'));gap_count+=1
        else:unavailable.append({'kind':'gap','source_entity_id':key,'reason':'no_current_localizable_gap_geometry'})
    if not gap_count:notes.append('Gap geometry unavailable: no current, localizable evidence.')
    conflict_focus = []
    for i in(issue_indices or range(len(issues))):
        row=issues[i]if isinstance(issues[i],dict)else{}
        if not any(s in str(row.get('code','')).lower()for s in('overlap','conflict')):continue
        if origins[i]['validity']!='current':continue
        for field in('intersection_footprint','overlap_footprint','footprint'):
            shape=geometry(row.get(field,{}))
            if shape is not None:
                add('conflict','issue '+str(i),shape,evidence={'artifact':'issues','pointer':'/raw_issues/'+str(i)+'/'+field})
                conflict_focus.append(shape)
                break
        else:
            keys = row.get('component_ids')
            if issue_indices and row.get('code') == 'overlapping_solid_components' and isinstance(keys, list) and len(keys) == 2:
                first, second = (geometry(groups.get(key, {})) for key in keys)
                if first is not None and second is not None:
                    overlap = first.intersection(second)
                    if overlap.area > 0:
                        add('conflict', 'issue ' + str(i), overlap, method='XY_intersection_of_bound_components')
                        conflict_focus.append(overlap)
    if not conflict_focus:notes.append('Conflict geometry unavailable: no current footprint.')
    focus=conflict_focus if issue_indices and len(issue_indices) == 1 and conflict_focus else [e['shape']for e in entries]
    if not focus:
        status='no_localizable_geometry'
        if bounds is None:bounds=[0,0,100,100]
        notes.append('No focal geometry. Use a source/candidate selector or explicit map bounds.')
    else:
        status='ready'
    automatic_crop=False
    if bounds is None:
        x0=min(g.bounds[0]for g in focus);y0=min(g.bounds[1]for g in focus)
        x1=max(g.bounds[2]for g in focus);y1=max(g.bounds[3]for g in focus)
        span=max(x1-x0,y1-y0,1)
        if span>50000:
            center=focus[0].representative_point()
            local_span=max(focus[0].bounds[2]-focus[0].bounds[0],focus[0].bounds[3]-focus[0].bounds[1],1)
            span=min(50000,local_span*2)
            x0,y0,x1,y1=center.x-span/2,center.y-span/2,center.x+span/2,center.y+span/2
            automatic_crop=True;notes.append('Large scope cropped around the first selected geometry; use map bounds for another location.')
        padding=max(1,min(span*.08,2000))
        bounds=[x0-padding,y0-padding,x1+padding,y1+padding]
    viewport=box(*bounds)
    # Restore source order before applying the context limit. The tree rejects
    # outside linework before GEOS builds clipped geometry.
    context_indices = [i for i in sorted(index.tree.query(viewport, predicate='intersects'))
                       if index.line_ids[i] not in focus_ids][:3000]
    context_shapes = intersection([index.lines[i] for i in context_indices], viewport)
    visible = [{'kind': 'context', 'id': index.line_ids[i], 'shape': shape}
               for i, shape in zip(context_indices, context_shapes)]
    entries = [*visible, *entries]
    inside = intersects([entry['shape'] for entry in entries], viewport)
    visible_entries = [entry for entry, keep in zip(entries, inside) if keep]
    clipped = [{**entry, 'shape': shape} for entry, shape in zip(
        visible_entries, intersection([entry['shape'] for entry in visible_entries], viewport))]
    metadata={'schema':'dwg-local-evidence-map-v1','status':status,'bounds_mm':list(bounds),
        'automatic_local_crop':automatic_crop,'issue_indices':list(issue_indices),'source_focus_ids':sorted(focus_ids),
        'source_sha256':source_sha256 or basis.get('source_sha256'),'material_evidence_state':basis['state'],
        'observed_source_sha256':basis.get('source_sha256'),'input_file_hashes':deepcopy(input_file_hashes or{}),
        'basis':'XY presentation of supplied evidence; no new modeling or native validation',
        'notes':notes,'unavailable':unavailable,'counts':dict(__import__('collections').Counter(e['kind']for e in clipped)),
        'entries':[{**{k:v for k,v in e.items()if k!='shape'}, 'geometry_wkt':geometry_wkt}
                   for e, geometry_wkt in zip(clipped, to_wkt([entry['shape'] for entry in clipped], rounding_precision=-1))]}
    svg=svg_map(clipped,metadata)
    (output/'evidence-map.svg').write_text(svg,encoding='utf-8')
    try:
        png_map(clipped,metadata,output/'evidence-map.png')
        metadata['png_status']='ready'
    except ImportError:
        metadata['png_status']='optional_matplotlib_unavailable'
    _write(output/'evidence-map.json',metadata)
    return {**{k:v for k,v in metadata.items()if k!='entries'},'files':{
        'svg':str(output/'evidence-map.svg'),'png':str(output/'evidence-map.png')if(output/'evidence-map.png').is_file()else None,
        'metadata':str(output/'evidence-map.json')}}


def svg_map(entries,meta):
    width,height=1500,920;left,top,pw,ph=48,142,1000,660
    x0,y0,x1,y1=meta['bounds_mm'];scale=min(pw/(x1-x0),ph/(y1-y0))
    ox=left+(pw-(x1-x0)*scale)/2;oy=top+(ph-(y1-y0)*scale)/2
    point=lambda p:(ox+(p[0]-x0)*scale,oy+(y1-p[1])*scale)
    svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#f8fafc"/>',
        '<g font-family="Segoe UI,Microsoft JhengHei,Arial,sans-serif" fill="#263548">',
        '<text x="48" y="42" font-size="25" font-weight="600">Local CAD evidence</text>',
        f'<text x="48" y="72" font-size="14">Source {(meta.get("source_sha256")or"unknown")[:16]} · material {escape(meta["material_evidence_state"])} · XY / mm</text>',
        '<text x="48" y="98" font-size="13">Version-bound presentation · saved candidates require review</text>',
        f'<rect x="{left}" y="{top}" width="{pw}" height="{ph}" fill="white" stroke="#d6dce5"/>',
        f'<defs><clipPath id="plan"><rect x="{left}" y="{top}" width="{pw}" height="{ph}"/></clipPath></defs>',
        '<g clip-path="url(#plan)">']
    order={'context':0,'material':1,'historical':1,'candidate':2,'source':3,'gap':4,'conflict':5,'form_gap':2}
    for entry in sorted(entries,key=lambda e:order[e['kind']]):
        kind=entry['kind'];color=COLORS[kind]
        for shape in pieces(entry['shape']):
            if shape.geom_type=='Point':
                x,y=point(shape.coords[0]);svg.append(f'<circle cx="{x:.3f}" cy="{y:.3f}" r="4" fill="{color}"/>');continue
            rings=[shape.exterior,*shape.interiors]if shape.geom_type=='Polygon'else[shape]
            paths=[]
            for ring in rings:
                coords=[point(p)for p in ring.coords]
                paths.append('M '+' L '.join(f'{x:.3f},{y:.3f}'for x,y in coords)+(' Z'if shape.geom_type=='Polygon'else''))
            fill=color if shape.geom_type=='Polygon'else'none'
            stroke=4 if kind=='gap'else 1.7 if kind in {'source','conflict'}else .8
            dash=' stroke-dasharray="7 4"'if kind in {'candidate','historical'}else''
            svg.append(f'<path data-kind="{kind}" data-id="{escape(str(entry["id"]),quote=True)}" d="{" ".join(paths)}" fill="{fill}" fill-opacity="0.18" fill-rule="evenodd" stroke="{color}" stroke-width="{stroke}"{dash}><title>{escape(str(entry["id"]))}</title></path>')
    svg.append('</g>')
    labeled=set()
    for entry in entries:
        if entry['kind']=='context'or str(entry['id'])in labeled or len(labeled)>=10:continue
        labeled.add(str(entry['id']));x,y=point(entry['shape'].centroid.coords[0])
        svg.append(f'<text x="{min(max(x+5,left+4),left+pw-26):.2f}" y="{min(max(y-7,top+14),top+ph-4):.2f}" font-size="12" fill="{COLORS[entry["kind"]]}" stroke="white" stroke-width="3" paint-order="stroke">{len(labeled)}</text>')
    y=166
    for kind,label in [('source','Original source'),('candidate','Saved candidate'),('material','Bound material XY'),('historical','Historical / unverified'),('gap','Localized gap'),('conflict','Reported conflict'),('form_gap','Form XY gap / see validity')]:
        svg.extend([f'<path d="M 1090 {y} h 34" stroke="{COLORS[kind]}" stroke-width="4"/>',
            f'<text x="1138" y="{y+5}" font-size="14">{label} ({meta["counts"].get(kind,0)})</text>']);y+=30
    labels=list(dict.fromkeys(str(e['id'])for e in entries if e['kind']!='context'))
    svg.append('<text x="1090" y="386" font-size="15" font-weight="600">Visible IDs</text>')
    for i,label in enumerate(labels[:12]):
        svg.append(f'<text x="1090" y="{412+i*22}" font-size="12">{i+1}. {escape(label[:45])}</text>')
    for i,note in enumerate(meta['notes']):
        # Wrap fixed diagnostic text, preserving the full value in JSON.
        import textwrap
        for j,line in enumerate(textwrap.wrap(note,46)):
            svg.append(f'<text x="1090" y="{716+i*48+j*17}" font-size="11" fill="#625875">{escape(line)}</text>')
    svg.extend([f'<text x="48" y="840" font-size="12">X [{x0:,.2f}, {x1:,.2f}] mm · Y [{y0:,.2f}, {y1:,.2f}] mm</text>',
        '<text x="48" y="866" font-size="12">Full IDs, exact bounds, evidence pointers and unavailable geometry: evidence-map.json</text>',
        '</g></svg>'])
    return '\n'.join(svg)


def png_map(entries,meta,path):
    os.environ.setdefault('MPLCONFIGDIR',str(path.parent/'.render-cache'))
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import LineCollection, PatchCollection
    from matplotlib import rcParams
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as PlotPath
    from shapely.geometry.polygon import orient
    figure=Figure(figsize=(15,9.2),dpi=110,facecolor='#f8fafc');FigureCanvasAgg(figure)
    ax=figure.add_axes([.04,.14,.66,.68]);ax.set_aspect('equal');ax.set_xlim(meta['bounds_mm'][0],meta['bounds_mm'][2]);ax.set_ylim(meta['bounds_mm'][1],meta['bounds_mm'][3])
    ax.ticklabel_format(style='plain',useOffset=False);ax.tick_params(labelsize=8);ax.set_xlabel('X / mm');ax.set_ylabel('Y / mm')
    order={'context':0,'material':1,'historical':1,'candidate':2,'source':3,'gap':4,'conflict':5,'form_gap':2}
    drawing = ((entry['kind'], shape) for entry in sorted(entries, key=lambda e: order[e['kind']])
               for shape in pieces(entry['shape']))
    for (kind, geometry_type), batch in groupby(drawing, key=lambda item: (item[0], item[1].geom_type)):
        color = COLORS[kind]
        dashed = kind in {'candidate', 'historical'}
        style = '--' if dashed else '-'
        if geometry_type == 'LineString':
            width = 3 if kind == 'gap' else 1.2 if kind == 'source' else .6
            cap = rcParams['lines.dash_capstyle' if dashed else 'lines.solid_capstyle']
            join = rcParams['lines.dash_joinstyle' if dashed else 'lines.solid_joinstyle']
            ax.add_collection(LineCollection([[point[:2] for point in shape.coords] for _, shape in batch], colors=color,
                                             linewidths=width, linestyles=style, capstyle=cap, joinstyle=join),
                              autolim=False)
        elif geometry_type == 'Polygon':
            patches = []
            for _, shape in batch:
                polygon=orient(shape,sign=1);vertices=[];codes=[]
                for ring in[polygon.exterior,*polygon.interiors]:
                    values=list(ring.coords);vertices.extend(values);codes.extend([PlotPath.MOVETO]+[PlotPath.LINETO]*(len(values)-2)+[PlotPath.CLOSEPOLY])
                patches.append(PathPatch(PlotPath(vertices,codes), facecolor=color, edgecolor=color,
                                         alpha=.22, lw=1, linestyle=style))
            ax.add_collection(PatchCollection(patches, match_original=True), autolim=False)
        else:
            x, y = zip(*((shape.x, shape.y) for _, shape in batch))
            ax.scatter(x, y, s=18, color=color)
    labeled=set()
    for entry in entries:
        if entry['kind']=='context'or str(entry['id'])in labeled or len(labeled)>=10:continue
        labeled.add(str(entry['id']));p=entry['shape'].centroid
        ax.annotate(str(len(labeled)),(p.x,p.y),xytext=(4,6),textcoords='offset points',fontsize=8,
                    color=COLORS[entry['kind']],bbox={'facecolor':'white','edgecolor':'none','alpha':.7,'pad':1})
    figure.text(.04,.95,'Local CAD evidence',fontsize=22,color='#263548',weight='bold')
    figure.text(.04,.915,f'Source {(meta.get("source_sha256")or"unknown")[:16]}  /  material {meta["material_evidence_state"]}  /  XY mm',fontsize=11)
    figure.text(.04,.89,'Version-bound presentation / saved candidates require review',fontsize=10,color='#626b7b')
    for i,kind in enumerate(('source','candidate','material','historical','gap','conflict','form_gap')):
        figure.text(.75,.80-i*.035,f'{kind}: {meta["counts"].get(kind,0)}',color=COLORS[kind],fontsize=11)
    labels=list(dict.fromkeys(str(e['id'])for e in entries if e['kind']!='context'))
    figure.text(.75,.55,'Visible IDs',weight='bold',fontsize=11)
    for i,label in enumerate(labels[:12]):figure.text(.75,.52-i*.023,str(i+1)+'. '+label[:33],fontsize=9)
    import textwrap
    note='\n'.join(line for text in meta['notes']for line in textwrap.wrap(text,44))
    figure.text(.75,.12,note,fontsize=8,color='#625875',va='bottom')
    figure.text(.04,.045,'Exact viewport, full IDs and evidence locations: evidence-map.json',fontsize=10)
    figure.savefig(path,dpi=110)

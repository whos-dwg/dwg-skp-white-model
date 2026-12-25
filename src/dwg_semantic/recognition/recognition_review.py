"""One integrated plan for walls, complete facade, openings and lintels."""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from dwg_semantic.core.review_cache import cached_review_artifacts
from dwg_semantic.recognition.plan_geometry import shape_of


COLORS={"walls":"#7D8990","columns":"#253C49","facade_glazing":"#00AFC7",
        "facade_frame":"#D58B25","facade_return":"#D48C96","shaft":"#D93C4C",
        "slab_opening":"#A85EC4","door":"#2384B3","unresolved":"#E58428"}
COLORS["stair_review"]="#BA8A35"
COLORS['stair_opening']='#7358A1'


def _records(result):
    records=[]
    def add(group,shape,identity,color,**extra):
        records.append({"group":group,"footprint":shape,"id":identity,"color":color,**extra})
    for row in result.get("wall_materials_at_door_level",result["wall_materials"]):
        add("walls",row["footprint"],row["id"],COLORS["walls"])
    for row in result["columns"]:
        add("columns",row["footprint"],row["id"],COLORS["columns"])
    for system in result["facade_systems"]:
        for row in system["sections"]:
            group={"glazing":"facade_glazing","frame":"facade_frame","opaque_return":"facade_return"}[row["semantic_subrole"]]
            add(group,row["footprint"],row["id"],COLORS[group])
    slab=result.get("slab_openings",{})
    for row in slab.get("elevator_shafts",[]):
        add("shaft",row["footprint"],row["id"],COLORS["shaft"])
    for row in slab.get("canonical_symbol_cut_regions",[]):
        add("slab_opening",row["footprint"],row["id"],COLORS["slab_opening"])
    for row in slab.get('staircase_openings',[]):
        add('stair_opening',row['footprint'],row['id'],COLORS['stair_opening'])
    for row in slab.get("stair_boundary_review_requests",[]):
        x0,y0,x1,y1=row["locator_bounds_mm"]
        add("stair_review",{"outer":[[x0,y0],[x1,y0],[x1,y1],[x0,y1]],"holes":[]},
            row["id"],COLORS["stair_review"],outline=True)
    for row in result.get("door_assemblies",[]):
        if row.get("lintel_footprint"):
            add("door",row["lintel_footprint"],row["id"],COLORS["door"],outline=True)
        elif row.get("source_bbox_mm"):
            x0,y0,x1,y1=row["source_bbox_mm"]
            add("unresolved",{"outer":[[x0,y0],[x1,y0],[x1,y1],[x0,y1]],"holes":[]},
                row["id"],COLORS["unresolved"],outline=True)
    return records


@cached_review_artifacts
def write_recognition_review(result,output):
    output=Path(output)
    (output/"recognition.json").write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    records=_records(result)
    shapes=[shape_of(row)for row in records]
    if shapes:
        x0=min(p.bounds[0]for p in shapes);y0=min(p.bounds[1]for p in shapes)
        x1=max(p.bounds[2]for p in shapes);y1=max(p.bounds[3]for p in shapes)
    else:
        x0,y0,x1,y1=0,0,1,1
    width,height=1500,1250
    scale=min((width-120)/max(x1-x0,1),(height-180)/max(y1-y0,1))
    def ring(points):
        return "M "+" L ".join(f"{60+(p[0]-x0)*scale:.3f},{height-90-(p[1]-y0)*scale:.3f}"for p in points)+" Z"
    svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
         '<rect width="100%" height="100%" fill="#FAFBFC"/>',
         '<text x="60" y="40" font-family="Microsoft JhengHei,sans-serif" font-size="24" fill="#243947">自動辨識重跑｜完整帷幕、牆柱、樓板孔及過梁平面</text>',
         '<text x="60" y="68" font-family="Microsoft JhengHei,sans-serif" font-size="15" fill="#677B87">候選平面；藍線為依宿主牆面推導的過梁範圍，橘框為仍待辨明的門／窗組。</text>']
    for row in records:
        paths=" ".join(ring(points)for points in [row["footprint"]["outer"],*row["footprint"].get("holes",[])])
        opacity=.3 if row["group"]in{"shaft","slab_opening"}else 1
        fill="none"if row.get("outline")else row["color"]
        stroke_width=1.2 if row.get("outline")else .4
        svg.append(f'<path data-layer="{row["group"]}" d="{paths}" fill="{fill}" fill-opacity="{opacity}" stroke="{row["color"]}" stroke-width="{stroke_width}" fill-rule="evenodd"><title>{escape(row["id"])}</title></path>')
    svg.append('</svg>')
    content="\n".join(svg)
    (output/"recognition-plan.svg").write_text(content,encoding="utf-8")
    labels={"walls":"牆體","columns":"柱","facade_glazing":"帷幕玻璃","facade_frame":"帷幕框料",
            "facade_return":"帷幕轉折／不透光部","shaft":"電梯井整孔","slab_opening":"樓板符號孔域",
            "door":"門洞／過梁平面","unresolved":"門窗待核","stair_review":"樓梯孔域待核定位",'stair_opening':'樓梯整間含平台孔域'}
    controls=" ".join(f'<label><input checked type="checkbox" data-group="{group}"><i style="background:{color}"></i>{labels[group]}</label>'for group,color in COLORS.items())
    html='<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><title>DWG 自動辨識檢查</title><style>body{margin:25px;background:#f4f6f7;color:#243947;font:15px "Microsoft JhengHei",sans-serif}label{display:inline-flex;align-items:center;gap:5px;margin:5px 12px 5px 0}i{width:12px;height:12px}svg{width:100%;height:auto;background:white}header{position:sticky;top:0;padding:12px;background:#f4f6f7;z-index:2}</style><header><h2>自動辨識整合檢查</h2><p>可切換構件；游標停留顯示來源追溯用的候選編號。尺寸與未解決項目見 recognition.md。</p>'+controls+'</header>'+content+'<script>document.querySelectorAll("input[data-group]").forEach(input=>input.onchange=()=>document.querySelectorAll(`[data-layer="${input.dataset.group}"]`).forEach(e=>e.style.display=input.checked?"":"none"));</script></html>'
    (output/"recognition.html").write_text(html,encoding="utf-8")
    lines=["# 自動辨識重跑檢查", "", f"來源 SHA256：`{result.get('source_sha256')}`。", "",
           "牆材、完整帷幕、門洞／過梁及樓板孔域來自本次底層辨識，同一份候選資料生成所有檢查圖。", "",
           "![完整整合平面](recognition-plan.svg)", "", "## 自動辨識數量", "", "| 項目 | 數量 |", "|---|---:|"]
    lines += [f"| {escape(str(key))} | {value} |"for key,value in result["counts"].items()]
    lines += ["", "## 門洞與過梁", "", "| 圖塊實例 | 門型 | 完整門扇跨度 mm | 葉片數 | 宿主狀態 |", "|---|---|---:|---:|---|"]
    for door in result.get("door_assemblies",[]):
        lines.append(f"| {door['instance_path']} | {door['opening_type']} | {door.get('leaf_span_mm',0):.2f} | {door.get('leaf_count','—')} | {door.get('host_audit',{}).get('status',door['status'])} |")
    lines += ["", "梁底、梁頂及作用樓板的標高仍須依來源／本案決策綁定。平面辨識通過只代表本圖已找到對應材料與孔界。", "", "## 帷幕來源與閉合", ""]
    for system in result["facade_systems"]:
        lines.append(f"- `{system['instance_path']}`：{system['status']}；{system['counts']}；有紀錄補接 {len(system['repairs'])} 處；{system.get('perimeter_audit',{}).get('status','按既有來源決策保留參考')}。")
    lines += ["", "## 完整稽核", "", "每個材料輪廓、孔界、門扇、宿主尺寸、來源圖層、完整實例 ID、3D 線段與閉合差異保留在 [recognition.json](recognition.json)。", ""]
    lines += ["## 仍需區分的構造資訊", "", "樓梯固定按整間含平台挖空；紫褐色為來源牆內邊及門檻證明的完整孔域。棕色虛框僅標示仍缺精確邊界的位置，不作扣板輪廓，也不再詢問是否保留平台。", "",
              "過梁淨高、構件基底、樓板作用樓層與實際板底標高仍須有依據；牆柱及全高帷幕頂部固定收到當地板底，不另詢問任意牆高或帷幕頂高。", ""]
    if result.get("wall_void_material_interfaces"):
        lines += ["## 內腔與其他來源材料交界", "", "原內圈與實際淨空分別保存；其他來源牆體仍保留，不把它的占位誤報為空氣。", ""]
        lines += [f"- `{row['void_id']}`：原內圈 {row['source_inner_area_mm2']:.3f} mm²，實際淨空 {row['clear_area_mm2']:.3f} mm²；{row['status']}。"for row in result["wall_void_material_interfaces"]]
    (output/"recognition.md").write_text("\n".join(lines),encoding="utf-8")
    files=["recognition.json","recognition.md","recognition-plan.svg","recognition.html"]
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
        from matplotlib.path import Path as PlotPath
        from matplotlib.patches import PathPatch, Patch
        from shapely.geometry.polygon import orient
        names={f.name for f in font_manager.fontManager.ttflist}
        for name in ("Microsoft JhengHei","Noto Sans CJK TC","Arial Unicode MS"):
            if name in names:
                plt.rcParams["font.family"]=name;break
        plt.rcParams["axes.unicode_minus"]=False
        def draw(ax,limits=None):
            for row in records:
                polygon=orient(shape_of(row),sign=1)
                vertices=[];codes=[]
                for boundary in [polygon.exterior,*polygon.interiors]:
                    p=list(boundary.coords);vertices+=p
                    codes += [PlotPath.MOVETO]+[PlotPath.LINETO]*(len(p)-2)+[PlotPath.CLOSEPOLY]
                opacity=.3 if row["group"]in{"shaft","slab_opening"}else 1
                ax.add_patch(PathPatch(PlotPath(vertices,codes),facecolor="none"if row.get("outline")else row["color"],
                                       edgecolor=row["color"],lw=.6 if row.get("outline")else .25,alpha=opacity,
                                       linestyle="--"if row.get("outline")else"-"))
            ax.set_aspect("equal")
            if limits:
                ax.set_xlim(limits[0],limits[2]);ax.set_ylim(limits[1],limits[3])
            else:
                mx=(x1-x0)*.025;my=(y1-y0)*.025
                ax.set_xlim(x0-mx,x1+mx);ax.set_ylim(y0-my,y1+my)
            ax.set_axis_off()
        fig,ax=plt.subplots(figsize=(16,13),dpi=200,facecolor="#FAFBFC")
        draw(ax)
        ax.set_title("自動辨識重跑｜完整帷幕・牆柱・樓板孔・過梁平面",fontsize=17,pad=18)
        ax.legend(handles=[Patch(facecolor=color,label=labels[group])for group,color in COLORS.items()],loc="lower center",bbox_to_anchor=(.5,-.06),ncol=5,frameon=False,fontsize=9)
        fig.tight_layout();fig.savefig(output/"recognition-plan.png",bbox_inches="tight");plt.close(fig)
        files.append("recognition-plan.png")
        openings=[shape_of(row)for row in result.get("slab_openings",{}).get("elevator_shafts",[])]
        if openings:
            bounds=(min(s.bounds[0]for s in openings)-2000,min(s.bounds[1]for s in openings)-3000,
                    max(s.bounds[2]for s in openings)+2000,max(s.bounds[3]for s in openings)+2000)
            fig,ax=plt.subplots(figsize=(15,12),dpi=200,facecolor="#FAFBFC");draw(ax,bounds)
            ax.set_title("核心區檢查｜電梯井整孔、樓板符號及門上段",fontsize=16,pad=15)
            fig.tight_layout();fig.savefig(output/"recognition-core.png",bbox_inches="tight");plt.close(fig)
            files.append("recognition-core.png")
    except ImportError:
        pass
    return files


def audit_recognition(result,index,active):
    checks=[];review=[]
    def check(name,passed,**details):
        checks.append({"check":name,"pass":bool(passed),**details})
    materials=[*result["wall_materials"],*result["columns"],
               *[row for system in result["facade_systems"]for row in system["sections"]]]
    check("all_material_footprints_valid_and_positive",all(shape_of(row).is_valid and shape_of(row).area>0 for row in materials),count=len(materials))
    known=set(index.by_id)
    check("every_material_has_exact_placed_source_ids",all(row["source_entity_ids"]and set(row["source_entity_ids"])<=known for row in materials))
    family_materials=defaultdict(list)
    for wall in result["wall_materials"]:
        for layer in wall["source_layers"]:
            family_materials[layer].append(shape_of(wall))
    void_overlaps=[]
    for void in result["wall_voids"]:
        material=unary_union(family_materials[void["source_layer"]])
        overlap=shape_of(void).intersection(material).area
        if overlap>.1:
            void_overlaps.append({"void_id":void["id"],"overlap_mm2":overlap})
    check("wall_inner_voids_remain_empty_in_their_source_wall_family",not void_overlaps,void_count=len(result["wall_voids"]),failures=void_overlaps)
    foreign=[]
    for void in result["wall_voids"]:
        others=unary_union([shape_of(wall)for wall in result["wall_materials"]if void["source_layer"]not in wall["source_layers"]])
        area=shape_of(void).intersection(others).area
        if area>1:
            foreign.append({"void_id":void["id"],"foreign_material_area_mm2":area})
    if foreign:
        review.append({"issue":"other_source_wall_material_crosses_a_wall_void","items":foreign})
    doors=result.get("door_assemblies",[])
    missing=[d["instance_path"]for d in doors if not d.get("clearance_footprint")]
    check("all_recognized_door_assemblies_have_measured_plan_footprints",not missing,count=len(doors),unresolved_instance_paths=missing)
    leaf_errors=[];depth_errors=[]
    for door in doors:
        if not door.get("axis_world_mm"):
            continue
        axis=LineString(door["axis_world_mm"])
        for leaf in door.get("leaf_matches",[]):
            if not axis.buffer(.1).covers(LineString(leaf["axis"])):
                leaf_errors.append(door["instance_path"])
        if door.get("lintel_footprint"):
            a,b=door["axis_world_mm"];length=math.dist(a,b);normal=(-(b[1]-a[1])/length,(b[0]-a[0])/length)
            values=[(p[0]-a[0])*normal[0]+(p[1]-a[1])*normal[1]for p in shape_of(door["lintel_footprint"]).exterior.coords]
            actual=max(values)-min(values)
            expected=door["host_audit"]["wall_thickness_mm"]
            if abs(actual-expected)>.02:
                depth_errors.append({"instance_path":door["instance_path"],"actual_mm":actual,"host_wall_mm":expected})
    check("door_axes_cover_every_source_leaf_not_only_the_first",not leaf_errors,
          multi_leaf_count=sum(d.get("leaf_count",0)>1 for d in doors),failures=sorted(set(leaf_errors)))
    check("lintel_plan_depth_matches_measured_host_wall_faces",not depth_errors,failures=depth_errors)
    cut_errors=[row for row in result.get("door_wall_cut_audit",[])if row["remaining_opening_overlap_mm2"]>.1]
    wall_ids={w['id']for w in result['wall_materials']};door_ids={d['id']for d in doors}
    cuts=result.get('door_wall_cut_audit',[]);children=result.get('wall_materials_at_door_level',[])
    references=[]
    for row in cuts:
        missing=({row['wall_id']}-wall_ids)|(set(row['door_ids'])-door_ids)
        if missing:references.append({'kind':'cut_audit','wall_id':row['wall_id'],'missing_candidate_ids':sorted(missing)})
    for row in children:
        missing=({row['uncut_wall_material_id']}-wall_ids)|(set(row.get('door_opening_ids',[]))-door_ids)
        if missing:references.append({'kind':'cut_fragment','id':row['id'],'missing_candidate_ids':sorted(missing)})
    check('door_cut_references_resolve_to_current_wall_and_opening_candidates',not references,failures=references)
    from dwg_semantic.recognition.plan_geometry import stable_id
    identities=[r['id']for r in children]
    identity_errors=[r['id']for r in children if r['id']!=r['uncut_wall_material_id']+'/door-cut/'+
        stable_id('DOOR-CUT',[],shape_of(r)).rsplit(':',1)[-1]]
    check('door_cut_fragment_identity_matches_actual_geometry',not identity_errors and len(identities)==len(set(identities)),failures=identity_errors)
    cut_wall_ids=[r['wall_id']for r in cuts]
    expected_cut_walls={w['id']for w in result['wall_materials']if any(d.get('clearance_footprint')and
        shape_of(w).intersection(Polygon(d['clearance_footprint']['outer'])).area>.1 for d in doors)}
    check('door_cut_audit_has_one_row_per_current_cut_wall',len(cut_wall_ids)==len(set(cut_wall_ids))and
        set(cut_wall_ids)==expected_cut_walls,
        audit_wall_ids=sorted(cut_wall_ids))
    check("door_level_wall_material_does_not_refill_recognized_openings",not cut_errors,
          cut_wall_count=len(result.get("door_wall_cut_audit",[])),failures=cut_errors)
    slab=result.get("slab_openings",{})
    canonical=slab.get("canonical_symbol_cut_regions",[])
    shapes=[shape_of(row)for row in canonical]
    overlap=sum(a.intersection(b).area for i,a in enumerate(shapes)for b in shapes[i+1:])
    check("deduplicated_slab_symbol_cut_regions_do_not_overlap",overlap<=.1,count=len(canonical),overlap_area_mm2=overlap)
    check("every_open_bent_mark_has_four_source_supported_sides",all(len(row["side_support_audit"])==4 and min(s["coverage_ratio"]for s in row["side_support_audit"])>=.999 for row in slab.get("open_bent_marks",[])))
    shaft_errors=[]
    for shaft in slab.get("elevator_shafts",[]):
        if not shaft["boundary_source_entity_ids"]or not set(shaft["boundary_source_entity_ids"])<=known:
            shaft_errors.append(shaft["id"])
    check("elevator_cuts_are_bound_to_full_native_shaft_perimeters",not shaft_errors,count=len(slab.get("elevator_shafts",[])),failures=shaft_errors)
    for system in result["facade_systems"]:
        if system["status"].startswith("source_bound_system_"):
            continue
        check("facade_source_hatch_boundaries_are_extracted",not system["hatch_boundary_failures"],system_instance_path=system["instance_path"],profile_count=len(system["hatch_profiles"]))
        bay_air=unary_union([shape_of(row)for row in system.get("bay_air_regions",[])])
        frame_material=unary_union([shape_of(row)for row in system["sections"]if row["semantic_subrole"]=="frame"])
        check("facade_bay_air_is_not_filled_with_frame_material",bay_air.intersection(frame_material).area<=.1,
              system_instance_path=system["instance_path"],bay_air_regions=len(system.get("bay_air_regions",[])))
        if system.get("perimeter_audit",{}).get("status")!="closed_source_perimeter_found":
            review.append({"issue":"facade_perimeter_requires_closure_confirmation","system_instance_path":system["instance_path"]})
    used=defaultdict(list)
    for row in materials:
        for key in row["source_entity_ids"]:
            used[key].append(row["id"])
    for rows in(result["wall_voids"],doors,slab.get("elevator_shafts",[]),slab.get("bounded_marks",[]),slab.get("open_bent_marks",[])):
        for row in rows:
            for key in row["source_entity_ids"]:
                used[key].append(row["id"])
    for system in result["facade_systems"]:
        for row in system.get("bay_air_regions",[]):
            for key in row["source_entity_ids"]:
                used[key].append(row["id"])
    reference_system_ids={key for system in result["facade_systems"]if system["status"].startswith("source_bound_system_")for key in system["source_entity_ids"]}
    accounted=[]
    for key,e in index.by_id.items():
        status=("outside_primary_plan_domain"if key not in active else
                "recognized_candidate_or_boundary"if used[key]else
                "source_bound_reference_system"if key in reference_system_ids else
                "unclassified_geometry_retained_for_review"if index.lines_by_id[key]else
                "annotation_or_non_linear_source_retained")
        accounted.append({"source_entity_id":key,"original_layer":e.get("original_layer",e.get("layer")),
                          "effective_layer":e.get("effective_layer",e.get("layer")),"instance_path":e.get("instance_path"),
                          "type":e.get("type"),"status":status,"candidate_ids":sorted(set(used[key])),
                          "source_z_audit":index.planes[key]})
    check("every_placed_leaf_has_a_source_disposition",len(accounted)==len(index.by_id),count=len(accounted))
    if slab.get("stair_boundary_review_requests"):
        review.append({"issue":"exact_stair_enclosure_boundary_or_slab_owner_pending","candidate_ids":[r["id"]for r in slab["stair_boundary_review_requests"]]})
    return {"all_geometric_invariants_pass":all(c["pass"]for c in checks),"checks":checks,"review_items":review,
            "source_dispositions":accounted,"qualification":"Plan-geometry checks; independent vertical and slab-owner decisions remain visible."}


def select(result,collection):
    if collection=="walls":
        return result["wall_materials"]
    if collection=="door_level_walls":
        return result["wall_materials_at_door_level"]
    if collection=="columns":
        return result["columns"]
    if collection=="doors":
        return result["door_assemblies"]
    if collection.startswith("facade:"):
        role=collection.split(":",1)[1]
        return [row for system in result["facade_systems"]for row in system["sections"]if row["semantic_subrole"]==role]
    if collection=="hatch_profiles":
        return [row for system in result["facade_systems"]for row in system["hatch_profiles"]]
    if collection=="facade_bay_air":
        return [row for system in result["facade_systems"]for row in system.get("bay_air_regions",[])]
    return result["slab_openings"][collection]


def check_recognition(result,reference,document=None):
    if reference.get("source_sha256")!=result.get("source_sha256"):
        raise ValueError("Regression reference belongs to a different source DWG SHA256")
    checks=[]
    for spec in reference["checks"]:
        kind=spec["kind"];collection=spec.get("collection");tolerance=spec.get("tolerance_mm",.1)
        rows=select(result,collection)if collection else[]
        if spec.get("where_center_in_bounds"):
            region=box(*spec["where_center_in_bounds"])
            rows=[row for row in rows if region.covers(shape_of(row).centroid)]
        record={"id":spec["id"],"kind":kind}
        if kind=="count":
            record.update(actual=len(rows),expected=spec["expected"],pass_value=len(rows)==spec["expected"])
        elif kind in{"material_contains","material_equal","material_excludes"}:
            actual=unary_union([shape_of(row)for row in rows])
            expected=shape_of(spec["footprint"])
            if kind=="material_excludes":
                error=actual.intersection(expected.buffer(-tolerance)).area
                record.update(intruding_material_area_mm2=error,pass_value=error<=spec.get("area_tolerance_mm2",.1))
            else:
                missing=expected.difference(actual.buffer(tolerance)).area
                extra=actual.difference(expected.buffer(tolerance)).area if kind=="material_equal"else 0.0
                record.update(missing_area_mm2=missing,extra_area_mm2=extra,
                              pass_value=missing+extra<=spec.get("area_tolerance_mm2",.1))
        elif kind in{"door_covers_reviewed_span","door_cuts_clear"}:
            source_id=spec.get("source_container_entity_id")
            source_ids=set(spec.get("source_entity_ids",[]))
            matched=[row for row in rows if (source_id and source_id in{row.get("source_container_entity_id"),*row.get("source_container_entity_ids",[])})
                     or(source_ids and source_ids<=set(row["source_entity_ids"]))]
            good=[row for row in matched if row.get("clearance_footprint")]
            if kind=="door_covers_reviewed_span":
                target=LineString(spec["axis_world_mm"])
                ok=bool(good)and any(Polygon(row["clearance_footprint"]["outer"]).buffer(tolerance).covers(target)
                    and row.get("leaf_count",0)>=spec.get("minimum_leaf_count",0)for row in good)
                record.update(pass_value=ok,matched_assembly_ids=[row["id"]for row in good])
            else:
                material=unary_union([shape_of(row)for row in result["wall_materials_at_door_level"]])
                overlaps=[material.intersection(Polygon(row["clearance_footprint"]["outer"]).buffer(-tolerance)).area for row in good]
                record.update(pass_value=bool(good)and max(overlaps,default=0)<=.1,remaining_material_mm2=max(overlaps,default=None))
        elif kind=="native_source_geometry":
            if document is None:
                raise ValueError("Native source geometry checks require the extracted document")
            entities=[*document.get("entities",[]),*document.get("resolved_instances",[])]
            matched=[row for row in entities if row.get("entity_id")==spec["source_entity_id"]]
            ok=len(matched)==1
            if ok:
                row=matched[0]
                ok=all(row.get(key)==value for key,value in spec.get("expected_fields",{}).items())
                ok=ok and len(row.get(spec.get("points_field","vertices_world"),[]))==spec["point_count"]
            record.update(pass_value=ok)
        else:
            raise ValueError("Unknown recognition regression check: "+kind)
        record["pass"]=record.pop("pass_value")
        checks.append(record)
    return {"schema":"dwg-recognition-regression-v1","source_sha256":result["source_sha256"],
            "all_pass":all(row["pass"]for row in checks),"passed":sum(row["pass"]for row in checks),
            "total":len(checks),"reference_sources":reference.get("reference_sources",{}),
            "correction_notes":reference.get("correction_notes",[]),"checks":checks}


def write_regression(report,destination):
    destination=Path(destination)
    destination.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    md=["# 先前修正事項回歸檢查", "",f"通過 {report['passed']} / {report['total']}；來源 SHA256：`{report['source_sha256']}`。", "",
        "基準輪廓取自先前已展示的修正檢查資料；辨識引擎不讀取這份基準。", ""]
    md += ["- "+str(note)for note in report.get("correction_notes",[])]
    md += ["", "| 檢查 | 結果 |", "|---|---|"]
    md += [f"| {row['id']} | {'通過'if row['pass']else'需處理'} |"for row in report["checks"]]
    destination.with_suffix(".md").write_text("\n".join(md)+"\n",encoding="utf-8")

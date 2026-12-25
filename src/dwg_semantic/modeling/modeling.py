"""Prepare an auditable model, then write exactly that model with the native API.

Preparation is intentionally conservative. Layer names are provenance, not solid
geometry; unresolved contours remain visible references and block final export.
No semantic inference or geometric repair takes place during write_model.
"""
from __future__ import annotations

import base64
import ctypes as C
import hashlib
import json
import math
import os
import struct
import tempfile
import zlib
from collections import Counter, defaultdict
from html import escape
from itertools import count
from pathlib import Path

from shapely.geometry import box
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import json_sha256 as _json_hash, polygon_parts as _parts
from dwg_semantic.geometry.component_assembly import container_proof
from dwg_semantic.geometry.geometry_support import _audit_footprint
from dwg_semantic.geometry.mesh_audit import _extrusion, _signed_area, _volume
from dwg_semantic.geometry.slabs.saved_slab_geometry import (
    _saved_building_cut_audit,
    _saved_slab_audit,
    _saved_wall_roof_fit_audit,
)
from dwg_semantic.geometry.slabs.slab_audit_geometry import _optional_audit_footprint, _slab_role
from dwg_semantic.geometry.slabs.slab_validation import (
    _solid_overlaps,
    evaluate_slab_joins,
    validate_building_cut_payload,
    validate_slab_payload,
)
from dwg_semantic.native.skp_native import Box, Color, P3, Ref, utf
from dwg_semantic.recognition.source_footprints import _geometry


def _depth_raster(records, width, height):
    """Orthographic triangle z-buffer; average-depth painter order is unsafe."""
    import numpy as np
    rgba=np.zeros((height,width,4),dtype=np.uint8)
    depth=np.full((height,width),-np.inf,dtype=np.float64)
    for record in records:
        p=np.asarray(record['points'],dtype=float)
        left=max(0,int(math.floor(p[:,0].min())))
        right=min(width,int(math.ceil(p[:,0].max())))
        top=max(0,int(math.floor(p[:,1].min())))
        bottom=min(height,int(math.ceil(p[:,1].max())))
        if left>=right or top>=bottom:continue
        x=np.arange(left,right,dtype=float)[None,:]+.5
        y=np.arange(top,bottom,dtype=float)[:,None]+.5
        a,b,c=p
        denominator=(b[1]-c[1])*(a[0]-c[0])+(c[0]-b[0])*(a[1]-c[1])
        if abs(denominator)<1e-12:continue
        w0=((b[1]-c[1])*(x-c[0])+(c[0]-b[0])*(y-c[1]))/denominator
        w1=((c[1]-a[1])*(x-c[0])+(a[0]-c[0])*(y-c[1]))/denominator
        w2=1-w0-w1
        z=w0*record['depths'][0]+w1*record['depths'][1]+w2*record['depths'][2]
        current=depth[top:bottom,left:right]
        visible=(w0>=-1e-9)&(w1>=-1e-9)&(w2>=-1e-9)&(z>current)
        current[visible]=z[visible]
        color=[int(record['fill'][i:i+2],16)for i in (1,3,5)]+[255]
        rgba[top:bottom,left:right][visible]=color
    return rgba


def _rgba_png(rgba):
    """Encode the preview without introducing an optional imaging dependency."""
    height,width,_=rgba.shape
    def chunk(kind,data):
        return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data)&0xffffffff)
    raw=b''.join(b'\x00'+row.tobytes()for row in rgba)
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',width,height,8,6,0,0,0))+
            chunk(b'IDAT',zlib.compress(raw))+chunk(b'IEND',b''))


def _isometric_triangles(mesh):
    sqrt2, sqrt6 = math.sqrt(2), math.sqrt(6)
    points = [point for item in mesh for triangle in item["triangles"] for point in triangle]
    center = [sum(point[index] for point in points) / len(points) for index in range(3)]

    def project(point):
        x, y, z = [point[index] - center[index] for index in range(3)]
        return ((x + y) / sqrt2, (x - y) / sqrt6 - z * math.sqrt(2 / 3))

    overview = []
    for item in mesh:
        for triangle in item["triangles"]:
            a, b, c = triangle
            u, v = [[point[index] - a[index] for index in range(3)] for point in (b, c)]
            normal = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
            norm = math.sqrt(sum(value * value for value in normal))
            if norm <= 1e-12 or normal[0] - normal[1] + normal[2] <= 0:
                continue
            normal = [value / norm for value in normal]
            light = max(0, normal[0] * -.35 + normal[1] * -.45 + normal[2] * .82)
            shade = max(145, min(246, round(173 + 73 * light)))
            color = f"#{shade:02x}{shade:02x}{max(0, shade - 3):02x}"
            depths=[point[0]-point[1]+point[2]for point in triangle]
            overview.append({"points": [project(point) for point in triangle], "fill": color, "depth": sum(depths)/3,
                             "depths":depths,"id": item["id"]})
    overview.sort(key=lambda item: (item["depth"], item["id"]))
    return overview, center


def _render_saved_previews(mesh, saved_solids, destination):
    """Render only geometry read back from the reopened SKP."""
    width, height = 1400, 1000
    categories = sorted({group["category"] for group, _ in saved_solids})
    palette = ["#94a3b8", "#d5a96b", "#73a99b", "#8ab7d0", "#b8a1bd"]
    colors = {category: palette[index % len(palette)] for index, category in enumerate(categories)}
    overview, center = _isometric_triangles(mesh)
    plan = []
    for group, polygon in sorted(saved_solids, key=lambda item: (item[0]["base_z_mm"], item[0]["id"])):
        for part in _parts(polygon):
            plan.append({"rings": [[[point[0] - center[0], -(point[1] - center[1])] for point in ring.coords] for ring in [part.exterior, *part.interiors]], "fill": colors[group["category"]], "id": group["id"]})
    previews = []
    for name, title, records in [("overview", "重新讀入 SKP｜白模總覽", overview), ("plan", "重新讀入 SKP｜平面", plan)]:
        plotted = [point for item in records for ring in item.get("rings", [item.get("points", [])]) for point in ring]
        if not plotted:
            raise RuntimeError(f"Reopened model produced no {name} preview geometry")
        min_x, max_x = min(point[0] for point in plotted), max(point[0] for point in plotted)
        min_y, max_y = min(point[1] for point in plotted), max(point[1] for point in plotted)
        scale = min((width - 140) / max(max_x - min_x, 1), (height - 240) / max(max_y - min_y, 1))
        offset_x = (width - (max_x - min_x) * scale) / 2
        offset_y = 130 + (height - 240 - (max_y - min_y) * scale) / 2
        screen = lambda point: ((point[0] - min_x) * scale + offset_x, (point[1] - min_y) * scale + offset_y)
        svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">', '<rect width="100%" height="100%" fill="#f6f7f8"/>', f'<text x="60" y="54" font-family="Segoe UI, Microsoft JhengHei, sans-serif" font-size="28" fill="#17212e">{escape(title)}</text>', f'<text x="60" y="84" font-family="Segoe UI, sans-serif" font-size="15" fill="#536274">{escape(destination.stem)} · {len(saved_solids)} saved solids · source coordinates in mm</text>']
        rendered = []
        for record in records:
            if "points" in record:
                projected = [screen(point) for point in record["points"]]
                rendered.append({"points": projected, "fill": record["fill"],"depths":record['depths']})
            else:
                rings = [[screen(point) for point in ring] for ring in record["rings"]]
                path = " ".join("M " + " L ".join(f"{x:.3f},{y:.3f}" for x, y in ring) + " Z" for ring in rings)
                svg.append(f'<path d="{path}" fill="{record["fill"]}" fill-opacity="0.85" fill-rule="evenodd" stroke="#344457" stroke-width="0.8"><title>{escape(record["id"])}</title></path>')
                rendered.append({"rings": rings, "fill": record["fill"]})
        depth_image=None
        if name=='overview':
            depth_image=_depth_raster(rendered,width,height)
            encoded=base64.b64encode(_rgba_png(depth_image)).decode('ascii')
            visible_ids=json.dumps(sorted({record['id']for record in records}),ensure_ascii=False)
            svg.append(f'<metadata id="reopened-mesh-component-ids">{escape(visible_ids)}</metadata>')
            svg.append(f'<image x="0" y="0" width="{width}" height="{height}" href="data:image/png;base64,{encoded}"/>')
        legend = " · ".join(categories) if name == "plan" else "Geometry rendered from triangles in the reopened SKP"
        svg.append(f'<text x="60" y="{height - 34}" font-family="Segoe UI, sans-serif" font-size="14" fill="#536274">{escape(legend)}</text></svg>')
        svg_path = destination.with_suffix(f".{name}.svg")
        svg_path.write_text("\n".join(svg), encoding="utf-8")
        previews.append({"view": name, "format": "svg", "path": str(svg_path), "source": "reopened_skp"})
        try:
            import matplotlib
            matplotlib.use("Agg")
            from matplotlib import pyplot as plt
            from matplotlib.path import Path as PlotPath
            from matplotlib.patches import PathPatch
            figure, axes = plt.subplots(figsize=(14, 10), dpi=100)
            figure.patch.set_facecolor("#f6f7f8")
            axes.set_facecolor("#f6f7f8")
            if name == "overview":
                axes.imshow(depth_image,extent=(0,width,height,0),interpolation='nearest')
            else:
                for item in rendered:
                    vertices, codes = [], []
                    for index, ring in enumerate(item["rings"]):
                        # Matplotlib uses nonzero fill; exterior and holes must
                        # have opposite winding, unlike SVG even-odd fill.
                        ring = list(ring)
                        if (_signed_area(ring[:-1]) > 0) != (index == 0):
                            ring.reverse()
                        vertices.extend(ring)
                        codes.extend([PlotPath.MOVETO] + [PlotPath.LINETO] * (len(ring) - 2) + [PlotPath.CLOSEPOLY])
                    axes.add_patch(PathPatch(PlotPath(vertices, codes), facecolor=item["fill"], edgecolor="#344457", linewidth=.6, alpha=.85))
            axes.set_xlim(0, width)
            axes.set_ylim(height, 0)
            axes.set_aspect("equal")
            axes.axis("off")
            axes.text(60, 45, f"Reopened SKP - {name}", fontsize=18, color="#17212e")
            axes.text(60, 78, f"{destination.stem} | {len(saved_solids)} saved solids", fontsize=10, color="#536274")
            axes.text(60, height - 30, legend, fontsize=9, color="#536274")
            figure.subplots_adjust(left=0, right=1, bottom=0, top=1)
            png_path = destination.with_suffix(f".{name}.png")
            figure.savefig(png_path, dpi=100, facecolor=figure.get_facecolor())
            plt.close(figure)
            previews.append({"view": name, "format": "png", "path": str(png_path), "source": "reopened_skp"})
        except ImportError:
            pass
    return previews


def _saved_previews(mesh, saved_solids, destination, *, overhead_visible=False):
    """Default overview omits overhead slabs; add a complete slab assembly view."""
    overhead = {group["id"] for group, _ in saved_solids if group.get("category") == "slab"
                and (_slab_role(group) == "overhead_slab" or group.get("host_slab_role") == "overhead_slab")}
    if not overhead:
        return _render_saved_previews(mesh, saved_solids, destination)
    visible = [(group, footprint) for group, footprint in saved_solids if group["id"] not in overhead]
    previews = (_render_saved_previews(mesh, saved_solids, destination) if overhead_visible else
                _render_saved_previews([item for item in mesh if item["id"] not in overhead], visible, destination) if visible else [])
    assembly_path = destination.with_name(destination.stem + ".slab_assembly" + destination.suffix)
    complete = _render_saved_previews(mesh, saved_solids, assembly_path)
    previews.extend({**item, "view": "slab_assembly_" + item["view"], "includes_overhead_slabs": True} for item in complete)
    if overhead_visible and visible:
        interior_path = destination.with_name(destination.stem + ".interior" + destination.suffix)
        interior = _render_saved_previews([item for item in mesh if item["id"] not in overhead], visible, interior_path)
        previews.extend({**item, "view": "interior_" + item["view"], "includes_overhead_slabs": False} for item in interior)
    return previews


def _component_container(group):
    if group.get("category") == "slab":
        return "overhead_slab" if _slab_role(group) == "slab_step_riser" and group.get("host_slab_role") == "overhead_slab" else _slab_role(group)
    from dwg_semantic.geometry.component_assembly import container_name
    return container_name(group)


def _write_native_geometry(api, model, revision, payload, destination, digest, overhead_visible, qa):
    entities = api.get("SUModelGetEntities", model)
    api.call("SUModelSetName", model, utf(destination.stem))
    api.call("SUModelSetDescription", model, utf(payload["coordinate_policy"]))
    root_metadata = {field: payload.get(field) for field in ("schema", "source_manifest", "source_tag_policy", "tag_mapping", "coordinate_policy", "floor_datum_m", "slab_audit", "slab_join_policy", "base_component_cut_audit", "wall_under_roof_audit", "presentation", "whole_slab_audit", "source_material_partition_audit", "final_source_accounting", "annotation_binding_audit", "modeling_standard", "fixed_standard_audit")}
    root_metadata['source_tag_policy']=payload.get('source_tag_policy','effective')
    for field in ('decision_context', 'initial_component_index', 'opening_height_binding_audit'):
        if field in payload: root_metadata[field] = payload[field]
    root_metadata["payload_sha256"] = digest
    root_group, entities = revision.root_entities(model, root_metadata)
    if overhead_visible:
        api.call('SUDrawingElementSetHidden',api.api.SUGroupToDrawingElement(root_group),False)
    manager = api.get("SUModelGetOptionsManager", model)
    units = Ref()
    api.call("SUOptionsManagerGetOptionsProviderByName", manager, b"UnitsOptions", C.byref(units))
    for key, value in [("LengthUnit", 2), ("LengthFormat", 0), ("LengthPrecision", 2)]:
        api.set_value("SUOptionsProviderSetValue", units, key, value)
    tags = {item["tag"]: api.layer(model, item["tag"]) for item in payload["tag_mapping"]}
    category_entities = {}
    material = api.material(model, "DWG white model", (242, 242, 238))
    construction_transforms={}
    qa['native_geometry_conditioning']=[]
    for group in payload["groups"]:
        category = _component_container(group)
        if revision.retain(group,category):
            construction_transforms[group['id']]=list(api.group_transform(revision.old_leaves[group['id']]).values)
            continue
        if category not in category_entities:
            category_group, category_entities[category] = revision.category_entities(entities, category)
            assembly_proof=container_proof(group)
            if assembly_proof:
                api.metadata(api.api.SUGroupToEntity(category_group),{'component_assembly':assembly_proof})
            if category == "overhead_slab":
                api.call("SUDrawingElementSetHidden", api.api.SUGroupToDrawingElement(category_group), not overhead_visible)
        group_ref, group_entities = revision.leaf(category_entities[category], group["name"], category, tags[group["tag"]], material, {"id": group["id"], "provenance": group, "payload_sha256": digest})
        if category=='overhead_slab' and overhead_visible:
            api.call('SUDrawingElementSetHidden',api.api.SUGroupToDrawingElement(group_ref),False)
            api.call('SULayerSetVisibility',tags[group['tag']],True)
        conditioning=api.solid_geometry(group_ref,group_entities,
            [(face["outer"], face.get("holes", [])) for face in group["faces"]]
            if group.get("mode") == "boundary_mesh" else _extrusion(group),
            minimum_clearance_mm=_audit_footprint(group).minimum_clearance)
        construction_transforms[group['id']]=conditioning['transform']
        if conditioning['scale']!=1:
            qa['native_geometry_conditioning'].append({'id':group['id'],**conditioning})
    for reference in payload.get("references", []):
        if revision.retain(reference,'reference'):continue
        if "reference" not in category_entities:
            reference_group, category_entities["reference"] = revision.category_entities(entities, "reference")
            api.call("SUDrawingElementSetHidden", api.api.SUGroupToDrawingElement(reference_group), True)
        _, reference_entities = revision.leaf(category_entities["reference"], reference["name"], "reference", tags[reference["tag"]], data={"id": reference["id"], "provenance": reference, "payload_sha256": digest})
        z = reference.get("base_z_mm", 0)
        api.geometry(reference_entities, edges=[([*segment["start"], z], [*segment["end"], z]) for segment in reference["segments"]])
        if not api.edges(reference_entities):
            api.reference_anchor(reference_entities)
    revision.finish(model)
    return construction_transforms


def _write_native_scenes(api, model, payload):
    xs = [point[0] for group in payload["groups"] for point in group["outer"]]
    ys = [point[1] for group in payload["groups"] for point in group["outer"]]
    zmax = max(group["base_z_mm"] + group["height_mm"] for group in payload["groups"])
    zmin = min(group["base_z_mm"] for group in payload["groups"])
    center = [(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (zmin + zmax) / 2]
    span = max(max(xs) - min(xs), max(ys) - min(ys), zmax - zmin, 1)
    camera = api.camera([center[0] + span * 1.2, center[1] - span * 1.5, center[2] + span], center, height=span * 1.7)
    api.call("SUModelSetCamera", model, C.byref(camera))
    scene_specs = [("Model overview", [center[0] + span * 1.2, center[1] - span * 1.5, center[2] + span], center, (0, 0, 1)), ("Source plan", [center[0], center[1], zmax + span], [center[0], center[1], zmin], (0, 1, 0))]
    existing_scene_names = [api.string("SUSceneGetName",scene)for scene in api.refs("SUModelGetNumScenes","SUModelGetScenes",model)]
    for name, eye, target, up in scene_specs:
        if name in existing_scene_names:
            continue
        scene = api.create("SUSceneCreate")
        api.call("SUSceneSetName", scene, utf(name))
        api.call("SUModelAddScenes", model, 1, C.byref(scene))
        scene_camera = api.camera(eye, target, up, height=span * 1.7)
        api.call("SUSceneSetCamera", scene, scene_camera)
        api.call("SUCameraRelease", C.byref(scene_camera))
        api.call("SUSceneSetUseCamera", scene, True)
    expected_scene_names = [api.string("SUSceneGetName",scene)for scene in api.refs("SUModelGetNumScenes","SUModelGetScenes",model)]
    return expected_scene_names


def _audit_saved_model(api, model, revision, payload, destination, digest, expected_scene_names, overhead_visible,
                       construction_transforms, qa, check, source_overlay):
    entities = api.get("SUModelGetEntities", model)
    layers = api.refs("SUModelGetNumLayers", "SUModelGetLayers", model)
    actual_tags = {api.string("SULayerGetName", layer) for layer in layers}
    default_tag = api.string("SULayerGetName", layers[0])
    check("source tags preserved", {item["tag"] for item in payload["tag_mapping"]}.issubset(actual_tags))
    scenes = [api.string("SUSceneGetName", scene) for scene in api.refs("SUModelGetNumScenes", "SUModelGetScenes", model)]
    check("extent derived overview and plan scenes preserved", scenes == expected_scene_names)
    preservation=revision.verify(model)
    if preservation is not None:
        qa['native_base_preservation']=preservation
        for field in ('source_file_unchanged','scene_camera_flags_and_layers_preserved',
                      'scene_component_visibility_preserved_by_lineage','all_original_tags_preserved'):
            check('native base '+field,preservation[field])
        if 'protected_originals_preserved' in preservation:
            check('native base protected originals actual geometry sources and parents preserved',preservation['protected_originals_preserved'],
                  preservation['protected_native_fields_preserved'])
    roots = api.refs("SUEntitiesGetNumGroups", "SUEntitiesGetGroups", entities)
    check("single model root", len(roots) == 1)
    check("model approval digest preserved", api.read_metadata(api.api.SUGroupToEntity(roots[0]), "payload_sha256") == digest)
    if payload.get("base_component_cut_audit") is not None:
        check("source-bound RC subtraction audit preserved in saved model", json.loads(api.read_metadata(
            api.api.SUGroupToEntity(roots[0]), "base_component_cut_audit")) == payload["base_component_cut_audit"])
    for field in ("wall_under_roof_audit", "presentation", "whole_slab_audit", "source_material_partition_audit", "final_source_accounting", "annotation_binding_audit", "opening_height_binding_audit", "modeling_standard", "fixed_standard_audit", "decision_context", "initial_component_index"):
        if field in payload:
            check("saved model " + field + " metadata preserved", json.loads(api.read_metadata(
                api.api.SUGroupToEntity(roots[0]), field)) == payload[field])
    entities = api.get("SUGroupGetEntities", roots[0])
    expected = {group["id"]: group for group in payload["groups"]}
    reference_ids = {group["id"] for group in payload.get("references", [])}
    seen = []
    seen_references = []
    saved_solids = []
    saved_mesh = []
    saved_slab_rows = []
    saved_material_rows = []
    whole_reports = []
    _, Polygon, _, unary_union, _ = _geometry()
    for category_group in api.refs("SUEntitiesGetNumGroups", "SUEntitiesGetGroups", entities):
        children = api.get("SUGroupGetEntities", category_group)
        category = api.string("SUGroupGetName", category_group)
        saved_assembly=api.read_optional_metadata(api.api.SUGroupToEntity(category_group),'component_assembly')
        if category == "overhead_slab":
            hidden = C.c_bool()
            api.call("SUDrawingElementGetHidden", api.api.SUGroupToDrawingElement(category_group), C.byref(hidden))
            check("overhead slab parent visibility matches presentation" if overhead_visible else
                  "overhead slab parent hidden in default overview", hidden.value == (not overhead_visible))
        for saved in api.refs("SUEntitiesGetNumGroups", "SUEntitiesGetGroups", children):
            entity_ref = api.api.SUGroupToEntity(saved)
            key = api.read_metadata(entity_ref, "id")
            if category == "reference":
                seen_references.append(key)
                reference = next(item for item in payload["references"] if item["id"] == key)
                check("reference provenance preserved", json.loads(api.read_metadata(entity_ref, "provenance")) == reference, key)
                reference_tag = api.string("SULayerGetName", api.get("SUDrawingElementGetLayer", api.api.SUGroupToDrawingElement(saved)))
                check("reference source tag preserved", reference_tag == reference["tag"], key)
                hidden = C.c_bool()
                api.call("SUDrawingElementGetHidden", api.api.SUGroupToDrawingElement(category_group), C.byref(hidden))
                check("reference parent hidden", hidden.value, key)
                continue
            seen.append(key)
            group = expected.get(key)
            if group is None:
                check("unexpected saved component", False, key)
                continue
            provenance = json.loads(api.read_metadata(entity_ref, "provenance"))
            check("component provenance preserved", provenance == group, key)
            expected_assembly=container_proof(group)
            check('component assembly container intent preserved',
                  (json.loads(saved_assembly) if saved_assembly else None)==expected_assembly,key)
            expected_digest=(revision.protected[key]['attributes']['payload_sha256'] if key in revision.protected else digest)
            check("component approval digest preserved", api.read_metadata(entity_ref, "payload_sha256") == expected_digest, key)
            drawing = api.api.SUGroupToDrawingElement(saved)
            actual_material = Ref()
            material_result = api.api.SUDrawingElementGetMaterial(drawing, C.byref(actual_material))
            material_ok = material_result == 0 and bool(actual_material.ptr)
            material_data = {"id": key, "assigned": material_ok}
            if material_ok:
                color = Color()
                alpha = C.c_double()
                api.call("SUMaterialGetColor", actual_material, C.byref(color))
                api.call("SUMaterialGetOpacity", actual_material, C.byref(alpha))
                name = api.string("SUMaterialGetName", actual_material)
                material_data.update(name=name, rgba=[color.r,color.g,color.b,color.a], opacity=alpha.value)
                material_ok = name == "DWG white model" and [color.r,color.g,color.b] == [242,242,238] and abs(alpha.value-1.) < 1e-8
            check("actual white material assignment color and opacity", material_ok, material_data)
            tag = api.string("SULayerGetName", api.get("SUDrawingElementGetLayer", drawing))
            check("component tag and category", tag == group["tag"] and category == _component_container(group), key)
            ge = api.get("SUGroupGetEntities", saved)
            saved_transform=api.group_transform(saved)
            check('native construction transform preserved',list(saved_transform.values)==construction_transforms[key],key)
            check("physical material leaf has no child groups", api.count("SUEntitiesGetNumGroups", ge) == 0, key)
            faces = api.refs("SUEntitiesGetNumFaces", "SUEntitiesGetFaces", ge)
            face_materials_ok=True
            for face in faces:
                for method in ('SUFaceGetFrontMaterial','SUFaceGetBackMaterial'):
                    face_material=Ref()
                    status=getattr(api.api,method)(face,C.byref(face_material))
                    if status==9:
                        continue
                    if status!=0 or not face_material.ptr:
                        face_materials_ok=False;continue
                    color=Color();alpha=C.c_double()
                    api.call('SUMaterialGetColor',face_material,C.byref(color))
                    api.call('SUMaterialGetOpacity',face_material,C.byref(alpha))
                    if [color.r,color.g,color.b]!=[242,242,238] or abs(alpha.value-1.)>1e-8:
                        face_materials_ok=False
            check('actual face front and back materials cannot override white model appearance',face_materials_ok,key)
            if category=='overhead_slab' and overhead_visible:
                hidden=C.c_bool();tag_visible=C.c_bool();root_hidden=C.c_bool()
                api.call('SUDrawingElementGetHidden',drawing,C.byref(hidden))
                api.call('SULayerGetVisibility',api.get('SUDrawingElementGetLayer',drawing),C.byref(tag_visible))
                api.call('SUDrawingElementGetHidden',api.api.SUGroupToDrawingElement(roots[0]),C.byref(root_hidden))
                check('delivered overhead leaf Tag and root are actually visible',not hidden.value and tag_visible.value and not root_hidden.value,key)
            edges = api.edges(ge)
            incidence = Counter(api.count("SUEdgeGetNumFaces", edge) for edge in edges)
            check("closed solid topology", bool(faces) and set(incidence) == {2}, key)
            raw_tags = set()
            for converter, items in [("SUFaceToDrawingElement", faces), ("SUEdgeToDrawingElement", edges)]:
                for item in items:
                    raw_tags.add(api.string("SULayerGetName", api.get("SUDrawingElementGetLayer", getattr(api.api, converter)(item))))
            check("raw geometry Untagged", raw_tags == {default_tag}, key)
            box = Box()
            api.call("SUDrawingElementGetBoundingBox", drawing, C.byref(box))
            bounds = [[coordinate * 25.4 for coordinate in [point.x, point.y, point.z]] for point in [box.min_point, box.max_point]]
            target_bounds = [[min(point[0] for point in group["outer"]), min(point[1] for point in group["outer"]), group["base_z_mm"]], [max(point[0] for point in group["outer"]), max(point[1] for point in group["outer"]), group["base_z_mm"] + group["height_mm"]]]
            check("source coordinates and heights", max(abs(bounds[i][j] - target_bounds[i][j]) for i in range(2) for j in range(3)) < .01, key)
            triangles = [triangle for face in faces for triangle in api.triangle_mesh(face,saved_transform)]
            volume = _volume(triangles)
            expected_volume = (group["volume_mm3"] if group.get("mode") == "boundary_mesh" else
                (abs(_signed_area(group["outer"])) - sum(abs(_signed_area(hole)) for hole in group.get("holes", [])))) * (1 if group.get("mode") == "boundary_mesh" else group["height_mm"])
            from dwg_semantic.geometry.geometry_support import volume_tolerance
            expected_area=_audit_footprint(group).area
            error = abs(volume - expected_volume) / expected_volume if expected_volume>0 else math.inf
            check("signed solid volume", expected_volume>0 and volume>0 and
                  abs(volume-expected_volume)<volume_tolerance(expected_volume,expected_area,absolute=.001,relative=.001),
                  {"id": key, "relative_error": error})
            bottom_triangles = [Polygon([[point[0], point[1]] for point in triangle]) for triangle in triangles if all(abs(point[2] - bounds[0][2]) < .01 for point in triangle)]
            actual_footprint = unary_union(bottom_triangles)
            whole_report = None
            if group.get("mode") == "boundary_mesh":
                from dwg_semantic.geometry.slabs.whole_slab_qa import verify_saved_whole
                actual_faces = []
                for face in faces:
                    loops = [api.get("SUFaceGetOuterLoop", face),
                             *api.refs("SUFaceGetNumInnerLoops", "SUFaceGetInnerLoops", face)]
                    points = []
                    for loop in loops:
                        ring = []
                        for vertex in api.refs("SULoopGetNumVertices", "SULoopGetVertices", loop):
                            point = P3()
                            api.call("SUVertexGetPosition", vertex, C.byref(point))
                            ring.append(api.transformed_point([point.x*25.4, point.y*25.4, point.z*25.4],saved_transform))
                        points.append(ring)
                    actual_faces.append({"outer": points[0], "holes": points[1:]})
                whole_report = verify_saved_whole(group, triangles, actual_faces)
                qa["checks"].extend(whole_report["checks"])
                actual_footprint = unary_union([_optional_audit_footprint(row["footprint"]) for row in whole_report["actual_sections"]])
                whole_reports.append({"component_id": key, **{name:value for name,value in whole_report.items()
                                                             if name not in {"actual_cells", "virtual_source_rows"}}})
            approved_footprint = Polygon(group["outer"], group.get("holes", []))
            from dwg_semantic.geometry.geometry_support import area_tolerance
            check("saved footprint and holes match approval",
                  actual_footprint.symmetric_difference(approved_footprint).area <
                  area_tolerance(approved_footprint,absolute=.00001,relative=.00001),key)
            actual_group = {**group, "base_z_mm": bounds[0][2], "height_mm": bounds[1][2] - bounds[0][2]}
            if whole_report:
                actual_group["construction_cells"] = whole_report["actual_cells"]
            saved_solids.append((actual_group, actual_footprint))
            if whole_report:
                saved_material_rows.extend(whole_report["virtual_source_rows"])
            else:
                saved_material_rows.append({"id": key, "category": group["category"], "tag": tag, "footprint": actual_footprint,
                                            "base_z_mm": bounds[0][2], "top_z_mm": bounds[1][2], "volume_mm3": volume})
            saved_mesh.append({"id": key, "category": group["category"], "triangles": triangles})
            if group["category"] == "slab" and not whole_report:
                saved_slab_rows.append({"id": key, "category": "slab", "tag": tag, "footprint": actual_footprint,
                                        "base_z_mm": bounds[0][2], "top_z_mm": bounds[1][2], "volume_mm3": volume})
            qa["groups"].append({"id": key, "tag": tag, "bounds_mm": bounds, "volume_mm3": volume, "expected_volume_mm3": expected_volume, "edge_face_incidence": dict(incidence)})
    check("all components preserved", Counter(seen) == Counter(expected.keys()))
    check("all references preserved", Counter(seen_references) == Counter(reference_ids))
    for opening in payload.get("opening_audit", []):
        footprint = Polygon(opening["clearance_footprint"]["outer"], opening["clearance_footprint"].get("holes", []))
        conflicts = []
        bottom, top = opening["base_z_mm"], opening["base_z_mm"] + opening["height_mm"]
        for group, actual_footprint in saved_solids:
            if group.get('mode')=='boundary_mesh':
                cells=group['construction_cells']  # actual reopened sections, not planned CSG
            else:
                cells=[{**group,'outer':list(part.exterior.coords)[:-1],
                        'holes':[list(ring.coords)[:-1]for ring in part.interiors]} for part in _parts(actual_footprint)]
            for cell in cells:
                overlap_z = min(top, cell["base_z_mm"] + cell["height_mm"]) - max(bottom, cell["base_z_mm"])
                cell_footprint=Polygon(cell['outer'],cell.get('holes',[]))
                if overlap_z > .01 and footprint.intersection(cell_footprint).area > area_tolerance(footprint,cell_footprint):
                    conflicts.append(group["id"])
                    break
        check("saved opening remains clear", not conflicts, {"opening_id": opening["id"], "conflicting_solids": conflicts})
    actual_overlaps = _solid_overlaps([group for group, _ in saved_solids], [footprint for _, footprint in saved_solids])
    qa["overlap_audit"] = actual_overlaps
    joins = evaluate_slab_joins([group for group, _ in saved_solids], [footprint for _, footprint in saved_solids], payload.get("slab_join_policy"))
    qa["slab_join_audit"] = joins
    check("saved solids have no unresolved volume overlaps", not joins["unresolved_overlaps"] and not joins["invalid_policy"], joins)
    if saved_slab_rows:
        from dwg_semantic.geometry.slabs.whole_slabs import prism_only_payload
        qa["slab_audit"] = _saved_slab_audit(prism_only_payload(payload), saved_slab_rows)
        qa["checks"].extend(qa["slab_audit"]["checks"])
    if whole_reports:
        qa["whole_slab_audit"] = {"systems": whole_reports, "all_pass": all(row["all_pass"] for row in whole_reports)}
    if (payload.get("base_component_cut_audit") or {}).get("enabled"):
        from dwg_semantic.geometry.slabs.whole_slabs import expanded_payload
        qa["base_component_cut_audit"] = _saved_building_cut_audit(expanded_payload(payload), saved_material_rows)
        qa["checks"].extend(qa["base_component_cut_audit"]["checks"])
    if (payload.get("wall_under_roof_audit") or {}).get("schema") == "dwg-wall-under-roof-v1" and payload["wall_under_roof_audit"].get("enabled"):
        from dwg_semantic.geometry.slabs.whole_slabs import expanded_payload
        qa["wall_under_roof_audit"] = _saved_wall_roof_fit_audit(expanded_payload(payload), saved_material_rows)
        qa["checks"].extend(qa["wall_under_roof_audit"]["checks"])
    qa["previews"] = []
    if source_overlay is not None:
        from dwg_semantic.modeling.delivery_overlay import render_delivery_overlay
        overlay = render_delivery_overlay(source_overlay, payload, saved_mesh, saved_solids, destination)
        qa["delivery_overlay"] = overlay
        qa["previews"].append({key: overlay[key] for key in ("view", "format", "path", "source")})
    native_previews = _saved_previews(saved_mesh, saved_solids, destination, overhead_visible=overhead_visible) if saved_mesh else []
    check("previews rendered from reopened SKP", bool(native_previews))
    qa["previews"].extend(native_previews)


class NativeVerificationError(RuntimeError):
    def __init__(self, qa):
        self.qa = qa
        super().__init__("Reopened SKP failed verification: " +
                         json.dumps([item for item in qa["checks"] if not item["pass"]], ensure_ascii=False))


def write_model(payload: dict, destination: Path | str, *, source_overlay=None) -> dict:
    """Write an approved payload, reopen it and validate the actual saved SKP.

    This low-level operation does not approve decisions. The orchestration layer
    must compare its review/approval digest first. The payload is never changed.
    Existing deliveries are never overwritten, including on validation failure.
    """
    from dwg_semantic.native.skp_native import Native, Ref, Box, P3, Color, utf
    if payload.get("schema") != "dwg-skp-model-v2" or payload.get("units") != "mm":
        raise ValueError("Expected a dwg-skp-model-v2 payload in mm")
    if payload.get("blockers") or not payload.get("groups"):
        raise ValueError("Resolve all preparation blockers before writing SKP")
    from dwg_semantic.modeling.reference_validation import validate_references
    reference_errors = validate_references(payload)
    if reference_errors:
        raise ValueError("Complete reference geometry before writing SKP: " + json.dumps(reference_errors, ensure_ascii=False))
    from dwg_semantic.geometry.component_assembly import validate_groups as validate_assemblies, container_proof
    validate_assemblies(payload['groups'])
    from dwg_semantic.geometry.fixed_standard_validation import validate_fixed_payload
    standard_errors = validate_fixed_payload(payload)
    if standard_errors:
        raise ValueError('Fixed modeling standard validation failed: ' + json.dumps(standard_errors, ensure_ascii=False))
    if any(group.get("mode") != "solid_extrusion" and not(group.get("mode") == "boundary_mesh" and group.get("category") == "slab") for group in payload["groups"]):
        raise ValueError("Unsupported approved geometry mode")
    presentation = payload.get("presentation") or {}
    if not isinstance(presentation, dict):
        raise ValueError("presentation must be an object")
    overhead_visible = presentation.get("overhead_visible", False)
    if not isinstance(overhead_visible, bool):
        raise ValueError("presentation.overhead_visible must be a boolean")
    slab_errors = validate_slab_payload(payload)
    if slab_errors:
        raise ValueError("Complete slab audit and zone dimensions before writing SKP: " + json.dumps(slab_errors, ensure_ascii=False))
    cut_errors = validate_building_cut_payload(payload)
    if cut_errors:
        raise ValueError("Complete source-bound RC subtraction audit before writing SKP: " + json.dumps(cut_errors, ensure_ascii=False))
    destination = Path(destination).resolve()
    if payload.get('additive_preservation'):
        from dwg_semantic.modeling.additive_revision import attach as attach_additive
        attach_additive(payload,{'intake':payload['source_manifest']},{'additive_revision':payload['additive_preservation']})
    if destination.suffix.lower() != ".skp":
        raise ValueError("Destination must have .skp extension")
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite existing model: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = _json_hash(payload)
    fd, temporary_name = tempfile.mkstemp(prefix=".dwg-skp-", suffix=".skp", dir=destination.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    temporary.unlink()
    qa = {"schema": "dwg-skp-qa-v2", "payload_sha256": digest, "all_pass": False, "checks": [], "groups": [], "source_tag_mapping": payload["tag_mapping"]}
    qa_path = destination.with_suffix(".skp.qa.json")
    qa["diagnostics_path"] = str(qa_path)
    from dwg_semantic.core.run_monitor import clock_stamp
    qa.update(native_lifecycle=[], monitor_run_id=os.environ.get('DWG_SKP_MONITOR_RUN_ID'),
              monitor_version=os.environ.get('DWG_SKP_MONITOR_VERSION'))
    def native_stage(stage):
        qa['native_lifecycle'].append({'stage':stage, **clock_stamp()})
    def check(name, passed, detail=None):
        qa["checks"].append({"check": name, "pass": bool(passed), "detail": detail})
    try:
        with Native() as api:
            qa["native_library"] = str(api.library_path)
            from dwg_semantic.native.native_revision import NativeRevision
            revision = NativeRevision(api,payload)
            model = revision.create_model()
            try:
                construction_transforms = _write_native_geometry(api, model, revision, payload, destination, digest, overhead_visible, qa)
                expected_scene_names = _write_native_scenes(api, model, payload)
                api.call("SUModelSaveToFile", model, utf(temporary))
                native_stage('saved')
            finally:
                api.call("SUModelRelease", C.byref(model))
                native_stage('released_written_model')
            from dwg_semantic.core.workflow_observation import _run_begin, _run_end
            model = api.create("SUModelCreateFromFile", utf(temporary))
            native_stage('reopened')
            reopen_activity = _run_begin('checking','native_saved_file_validation_and_previews')
            try:
                _audit_saved_model(api, model, revision, payload, destination, digest, expected_scene_names,
                                   overhead_visible, construction_transforms, qa, check, source_overlay)
                native_stage('reopen_qa_completed')
            finally:
                import sys
                _run_end(reopen_activity,'failed' if sys.exc_info()[0] else 'completed')
                api.call("SUModelRelease", C.byref(model))
                native_stage('released_reopened_model')
        check("payload unchanged by writer", _json_hash(payload) == digest)
        if payload.get('additive_preservation'):
            attach_additive(payload,{'intake':payload['source_manifest']},{'additive_revision':payload['additive_preservation']})
        qa["all_pass"] = all(item["pass"] for item in qa["checks"])
        if not qa["all_pass"]:
            raise NativeVerificationError(qa)
        # Windows rename is fail-if-exists; use a hard link for the same guarantee
        # on POSIX so a concurrent delivery can never be overwritten.
        if os.name == "nt":
            os.rename(temporary, destination)
        else:
            os.link(temporary, destination)
            temporary.unlink()
        qa.update(saved_file=str(destination), sha256=hashlib.sha256(destination.read_bytes()).hexdigest(), bytes=destination.stat().st_size)
        native_stage('published')
        return qa
    except Exception as exc:
        qa.update(all_pass=False, error={"type": type(exc).__name__, "message": str(exc)})
        raise
    finally:
        if temporary.exists():
            temporary.unlink()
        try:
            qa_path.write_text(json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            qa["diagnostics_write_error"] = str(exc)

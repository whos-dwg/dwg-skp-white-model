"""Compare read-back solids with approved slab and roof geometry."""
from __future__ import annotations

from collections import defaultdict

from dwg_semantic.core.primitives import as_finite_number as _number, polygon_parts as _parts
from dwg_semantic.geometry.geometry_support import _audit_footprint, area_tolerance
from dwg_semantic.geometry.slabs.slab_audit_geometry import (
    _edge_aligned,
    _optional_audit_footprint,
    _precision_overlay_regions,
    _slab_geometry_precision_audit,
    _slab_role,
)


def _saved_slab_audit(payload, saved_rows):
    """Compare actual reopened slab footprints, Z ranges and volumes to audit."""
    from dwg_semantic.recognition.source_footprints import _geometry
    _, _, _, unary_union, _ = _geometry()
    planned = {group["id"]: group for group in payload["groups"]}
    saved = {row["id"]: row for row in saved_rows if row["category"] == "slab" and _slab_role(planned[row["id"]]) != "slab_step_riser"}
    report = {"schema": "dwg-saved-slab-qa-v1", "checks": [], "assemblies": [], "zones": [], "openings": []}
    precision = _slab_geometry_precision_audit(payload)
    report["geometry_precision"] = precision
    report["checks"].extend(precision["checks"])

    def check(name, passed, detail):
        report["checks"].append({"check": name, "pass": bool(passed), "detail": detail})

    def compare_footprint(actual, expected, identity):
        error = actual.symmetric_difference(expected).area
        check("saved slab footprint extent and holes", error <= max(.1, expected.area * 1e-5), {"id": identity, "difference_area_mm2": error})
        expected_holes = sum(len(part.interiors) for part in _parts(expected))
        actual_holes = sum(len(part.interiors) for part in _parts(actual))
        check("saved slab hole topology", actual_holes == expected_holes,
              {"id": identity, "expected_holes": expected_holes, "actual_holes": actual_holes})
        return {"bounds_mm": list(actual.bounds), "area_mm2": actual.area, "hole_count": actual_holes}

    for kind in ("assemblies", "zones"):
        for entry in payload["slab_audit"][kind]:
            rows = [saved[key] for key in entry["component_ids"] if key in saved]
            check("saved slab audit components present", len(rows) == len(entry["component_ids"]), {"kind": kind, "id": entry["id"]})
            if not rows:
                continue
            footprint = unary_union([row["footprint"] for row in rows])
            expected = _audit_footprint(entry["footprint"])
            description = {"id": entry["id"], "component_ids": entry["component_ids"], **compare_footprint(footprint, expected, entry["id"])}
            volume = sum(row["volume_mm3"] for row in rows)
            target_volume = entry["expected_volume_mm3"] if kind == "assemblies" else expected.area * entry["thickness_mm"]
            check("saved slab material volume", abs(volume - target_volume) <= max(.1, target_volume * .001),
                  {"id": entry["id"], "actual_volume_mm3": volume, "expected_volume_mm3": target_volume})
            description.update(volume_mm3=volume, expected_volume_mm3=target_volume)
            if kind == "zones":
                check("saved slab zone bottom top and thickness",
                      all(abs(row["base_z_mm"] - entry["base_z_mm"]) < .01
                          and abs(row["top_z_mm"] - entry["top_z_mm"]) < .01
                          and abs(row["top_z_mm"] - row["base_z_mm"] - entry["thickness_mm"]) < .01 for row in rows),
                      {"id": entry["id"], "actual_z_ranges_mm": [[row["base_z_mm"], row["top_z_mm"]] for row in rows],
                       "expected_bottom_mm": entry["base_z_mm"], "expected_top_mm": entry["top_z_mm"], "expected_thickness_mm": entry["thickness_mm"]})
                description.update(actual_z_ranges_mm=[[row["base_z_mm"], row["top_z_mm"]] for row in rows])
            report[kind].append(description)
    by_system = defaultdict(list)
    for row in saved_rows:
        if row["category"] == "slab":
            by_system[planned[row["id"]].get("slab_system_id")].append(row["footprint"])
    for opening in payload["slab_audit"].get("openings", []):
        system = opening["system_id"]
        parts = by_system.get(system, [])
        footprint = _audit_footprint(opening["footprint"])
        intersection = unary_union(parts).intersection(footprint).area
        passed = bool(parts) and intersection <= .1
        check("saved slab opening remains void", passed, {"opening_id": opening["id"], "system_id": system, "obstruction_area_mm2": intersection})
        report["openings"].append({"id": opening["id"], "system_id": system, "obstruction_area_mm2": intersection, "pass": passed})
    if any(not _edge_aligned(entry) for entry in payload["slab_audit"].get("step_risers", [])):
        riser_report = _saved_slab_riser_audit(payload, saved_rows)
        report["step_risers"] = riser_report["step_risers"]
        report["checks"].extend(riser_report["checks"])
    if payload["slab_audit"].get("edge_aligned_replacements"):
        edge_report = _saved_edge_aligned_slab_audit(payload, saved_rows)
        report["edge_aligned_replacements"] = edge_report["replacements"]
        report["checks"].extend(edge_report["checks"])
    report["all_pass"] = all(item["pass"] for item in report["checks"])
    return report


def _saved_slab_riser_audit(payload, saved_rows):
    """Reconstruct gap bridges, contact faces and widths from reopened solids.

    Riser height is the positive gap between horizontal plate surfaces. Its
    horizontal thickness is independently reconstructed from the shared-line
    network; it is never treated as horizontal slab thickness or plate area.
    """
    from dwg_semantic.recognition.source_footprints import _geometry
    from shapely.geometry import MultiLineString
    _, _, _, unary_union, _ = _geometry()
    planned = {group["id"]: group for group in payload["groups"]}
    saved = {row["id"]: row for row in saved_rows}
    report = {"checks": [], "step_risers": []}

    def check(name, passed, detail):
        report["checks"].append({"check": name, "pass": bool(passed), "detail": detail})

    def shape_check(name, actual, expected, identity):
        error = actual.symmetric_difference(expected).area
        check(name, actual.is_valid and error <= max(.1, expected.area * 1e-5),
              {"id": identity, "difference_area_mm2": error, "actual_area_mm2": actual.area,
               "expected_area_mm2": expected.area})

    assemblies = {entry["id"]: _audit_footprint(entry["footprint"]) for entry in payload["slab_audit"]["assemblies"]}
    horizontal = [row for key, row in saved.items() if _slab_role(planned[key]) != "slab_step_riser"]
    for entry in payload["slab_audit"].get("step_risers", []):
        if _edge_aligned(entry):
            continue
        identity = entry["id"]
        lower = [saved[key] for key in entry["lower_horizontal_component_ids"] if key in saved]
        upper = [saved[key] for key in entry["upper_horizontal_component_ids"] if key in saved]
        hosts_present = len(lower) == len(entry["lower_horizontal_component_ids"]) and len(upper) == len(entry["upper_horizontal_component_ids"])
        check("saved step riser horizontal hosts present", hosts_present, identity)
        if not hosts_present:
            continue
        lower_shape = unary_union([row["footprint"] for row in lower])
        upper_shape = unary_union([row["footprint"] for row in upper])
        lines = MultiLineString(entry["shared_boundary"]["lines"])
        shared = lower_shape.boundary.buffer(.01).intersection(upper_shape.boundary.buffer(.01))
        uncovered_host_line = lines.difference(shared).length
        check("saved step shared line belongs to both actual horizontal hosts", uncovered_host_line <= .1,
              {"id": identity, "uncovered_length_mm": uncovered_host_line})
        bottom, top = entry["base_z_mm"], entry["top_z_mm"]
        if entry["status"] == "already_continuous":
            actual_gap = min(row["base_z_mm"] for row in upper) - max(row["top_z_mm"] for row in lower)
            check("saved step already continuous has no positive vertical gap", actual_gap <= .01 and not entry["component_ids"],
                  {"id": identity, "actual_gap_mm": actual_gap})
            report["step_risers"].append({"id": identity, "status": entry["status"], "actual_gap_mm": actual_gap})
            continue
        check("saved step host contact elevations match gap endpoints",
              all(abs(row["top_z_mm"] - bottom) < .01 for row in lower)
              and all(abs(row["base_z_mm"] - top) < .01 for row in upper), identity)
        rows = [saved[key] for key in entry["component_ids"] if key in saved]
        check("saved step riser components present", len(rows) == len(entry["component_ids"]), identity)
        if not rows:
            continue
        requested = _audit_footprint(entry["requested_footprint"])
        band = lines.buffer(entry["horizontal_thickness_mm"] / 2, cap_style=2, join_style=2).intersection(assemblies[entry["system_id"]])
        shape_check("step riser horizontal thickness reconstructed from shared boundary", requested, band, identity)
        slices = entry.get("coverage_slices") or [{"base_z_mm": bottom, "top_z_mm": top,
                  "footprint": entry["footprint"], "component_ids": entry["component_ids"],
                  "existing_horizontal_footprint": {"parts": []}}]
        volume, actual_sections = 0., []
        for index, section in enumerate(slices):
            lo, hi = section["base_z_mm"], section["top_z_mm"]
            active = [saved[key] for key in section["component_ids"] if key in saved
                      and saved[key]["base_z_mm"] <= lo + .01 and saved[key]["top_z_mm"] >= hi - .01]
            check("saved step riser spans its complete event slice", len(active) == len(section["component_ids"]),
                  {"id": identity, "slice": index, "z_mm": [lo, hi]})
            actual = unary_union([row["footprint"] for row in active]).intersection(requested)
            occupied = unary_union([row["footprint"] for row in horizontal
                                    if planned[row["id"]].get("slab_system_id") == entry["system_id"]
                                    and row["base_z_mm"] <= lo + .01 and row["top_z_mm"] >= hi - .01]).intersection(requested)
            shape_check("saved step riser slice required material", actual, _optional_audit_footprint(section["footprint"]),
                        {"id": identity, "slice": index})
            shape_check("saved step riser existing horizontal occupancy", occupied,
                        _optional_audit_footprint(section["existing_horizontal_footprint"]), {"id": identity, "slice": index})
            shape_check("saved step riser completely fills the requested gap band", unary_union([actual, occupied]), requested,
                        {"id": identity, "slice": index})
            uncovered = lines.difference(unary_union([actual, occupied]).buffer(.01)).length
            check("saved step riser continuously covers the shared gap line", uncovered <= .1,
                  {"id": identity, "slice": index, "uncovered_length_mm": uncovered})
            volume += actual.area * (hi - lo)
            actual_sections.append(unary_union([actual, occupied]))
        for side, host_shape, section_shape in (("lower", lower_shape, actual_sections[0]), ("upper", upper_shape, actual_sections[-1])):
            contact = section_shape.intersection(host_shape)
            approved_contact = _audit_footprint(entry[side + "_contact_footprint"])
            shape_check("saved step riser " + side + " horizontal contact face", contact, approved_contact, identity)
            check("saved step riser " + side + " contact has positive area", contact.area > .1,
                  {"id": identity, "contact_area_mm2": contact.area})
        target_volume = entry["expected_volume_mm3"]
        check("saved step riser closed material volume", all(row["volume_mm3"] > 0 for row in rows)
              and abs(volume - target_volume) <= max(.1, target_volume * .001),
              {"id": identity, "actual_volume_mm3": volume, "expected_volume_mm3": target_volume})
        report["step_risers"].append({"id": identity, "status": entry["status"], "component_ids": entry["component_ids"],
                                      "coverage_slice_count": len(slices), "actual_volume_mm3": volume,
                                      "horizontal_thickness_mm": entry["horizontal_thickness_mm"], "gap_z_mm": [bottom, top]})
    # A shared riser part can serve several connections. Check the full actual
    # union at every Z event as well, so clipping per connection cannot conceal
    # extra width, material outside the system or an unrequested vertical tail.
    for system in assemblies:
        rows = [row for key, row in saved.items() if _slab_role(planned[key]) == "slab_step_riser"
                and planned[key].get("slab_system_id") == system]
        sections = [section for entry in payload["slab_audit"].get("step_risers", [])
                    if entry["system_id"] == system and not _edge_aligned(entry) and entry["status"] == "bridged_gap"
                    for section in entry.get("coverage_slices", [])]
        levels = sorted({round(value, 6) for item in [*rows, *sections] for value in (item["base_z_mm"], item["top_z_mm"])})
        for lo, hi in zip(levels, levels[1:]):
            if hi - lo <= .01:
                continue
            mid = (lo + hi) / 2
            actual = unary_union([row["footprint"] for row in rows if row["base_z_mm"] < mid < row["top_z_mm"]])
            expected = unary_union([_optional_audit_footprint(section["footprint"]) for section in sections
                                    if section["base_z_mm"] < mid < section["top_z_mm"]])
            shape_check("saved step riser event union has no extra or missing material", actual, expected,
                        {"system_id": system, "z_mm": [lo, hi]})
    report["all_pass"] = all(row["pass"] for row in report["checks"])
    return report


def _saved_edge_aligned_slab_audit(payload, saved_rows):
    """Verify LOWER-side full panels against the preserved pre-trim DWG edges.

    Z events below are integration samples for QA only. No sliced geometry is
    generated: each panel must span a complete original lower-base/upper-top
    section, and all original material plus the full panels must be preserved.
    """
    from dwg_semantic.recognition.source_footprints import _geometry
    from shapely import set_precision
    from shapely.geometry import GeometryCollection, MultiLineString
    _, _, _, unary_union, _ = _geometry()
    report = {"checks": [], "replacements": []}
    planned = {group["id"]: group for group in payload["groups"]}
    saved = {row["id"]: row for row in saved_rows}

    def check(name, passed, detail):
        report["checks"].append({"check": name, "pass": bool(passed), "detail": detail})

    def same_shape(name, actual, expected, detail):
        difference = actual.symmetric_difference(expected).area
        check(name, actual.is_valid and difference <= max(.1, expected.area * 1e-5),
              {"detail": detail, "difference_area_mm2": difference})

    try:
        replacements = payload["slab_audit"].get("edge_aligned_replacements", [])
        edge_groups = {key for key, group in planned.items() if _slab_role(group) == "slab_step_riser" and _edge_aligned(group)}
        represented_panels = set()
        for replacement in replacements:
            system = replacement["system_id"]
            if not _edge_aligned(replacement):
                raise ValueError("Edge replacement must name its full-depth profile")
            original_list = replacement["original_groups"]
            originals = {group["id"]: group for group in original_list}
            if len(originals) != len(original_list) or not originals:
                raise ValueError("Edge profile requires unique original horizontal snapshots")
            if any(group.get("category") != "slab" or _slab_role(group) not in {"floor_slab", "overhead_slab"}
                   or group.get("slab_system_id") != system for group in original_list):
                raise ValueError("Edge original snapshots must be horizontal plates in the same system")
            grid = replacement.get("geometry_precision_mm")
            precision_record = next((record for record in payload["slab_audit"].get("geometry_precision", [])
                                     if record["system_id"] == system), None)
            canonical_bands = None
            if precision_record is not None and precision_record.get("edge_overlay") is not None:
                original_shapes, canonical_bands = _precision_overlay_regions(precision_record, payload["slab_audit"])
            else:
                original_shapes = {key: (set_precision(_audit_footprint(group), grid, mode="valid_output")
                                         if grid is not None else _audit_footprint(group)) for key, group in originals.items()}
            envelope = unary_union(list(original_shapes.values()))
            same_shape("edge original snapshots preserve the original assembly envelope", envelope,
                       _audit_footprint(replacement["original_assembly"]["footprint"]), system)
            same_shape("edge source envelope snapshot is consistent", _audit_footprint(replacement["original_footprint"]), envelope, system)
            links = [entry for entry in payload["slab_audit"]["step_risers"] if entry["system_id"] == system and _edge_aligned(entry)]
            link_ids = {entry["id"] for entry in links}
            if len(link_ids) != len(links):
                raise ValueError("Full-depth original edge link IDs must be unique")
            bands, sections, trims = {}, {}, defaultdict(list)
            for entry in links:
                identity = entry["id"]
                low_ids, high_ids = entry["original_lower_horizontal_component_ids"], entry["original_upper_horizontal_component_ids"]
                if not low_ids or not high_ids or set(low_ids) & set(high_ids) or any(key not in originals for key in [*low_ids, *high_ids]):
                    raise ValueError("Edge link must bind distinct preserved lower and upper snapshots")
                lower = unary_union([original_shapes[key] for key in low_ids])
                upper = unary_union([original_shapes[key] for key in high_ids])
                shared = lower.boundary.intersection(upper.boundary)
                line = MultiLineString(entry["shared_boundary"]["lines"])
                if grid is not None and canonical_bands is None:
                    line = set_precision(line, grid, mode="valid_output")
                # The overlay uses the declared grid. QA distance buffers must
                # retain their actual 0.00001 mm width instead of themselves
                # collapsing onto that grid.
                measured_line, measured_shared = set_precision(line, 0), set_precision(shared, 0)
                line_error = measured_line.difference(measured_shared.buffer(1e-5)).length + measured_shared.difference(measured_line.buffer(1e-5)).length
                check("edge panel follows the actual original shared DWG boundary", not line.is_empty and line.length > .01 and line_error <= .01,
                      {"id": identity, "boundary_error_mm": line_error})
                width = _number(entry["horizontal_thickness_mm"], "edge horizontal thickness", positive=True)
                band = canonical_bands[identity] if canonical_bands is not None else line.buffer(width, cap_style=2, join_style=2).intersection(lower)
                same_shape("edge panel band has full width only on the original LOWER side", _audit_footprint(entry["requested_footprint"]), band, identity)
                same_shape("edge panel declared footprint equals the LOWER side band", _audit_footprint(entry["footprint"]), band, identity)
                bottom = min(_number(originals[key]["base_z_mm"], "original lower base") for key in low_ids)
                top = max(_number(originals[key]["base_z_mm"], "original upper base") +
                          _number(originals[key]["height_mm"], "original upper thickness", positive=True) for key in high_ids)
                check("edge panel section runs from original lower bottom to original upper top",
                      abs(entry["base_z_mm"] - bottom) < .01 and abs(entry["top_z_mm"] - top) < .01, identity)
                check("edge panel policy contains no intermediate Z slice recipe", not entry.get("coverage_slices"), identity)
                bands[identity], sections[identity] = band, (bottom, top)
                for key in low_ids:
                    trims[key].append(band)
            system_panels = {key for key in edge_groups if planned[key].get("slab_system_id") == system}
            represented_panels.update(system_panels)
            check("edge panel actual closed components are present", all(key in saved for key in system_panels), system)
            horizontal_ids = set()
            replacement_rows = replacement["replacements"]
            if {row["original_component_id"] for row in replacement_rows} != set(originals) or len(replacement_rows) != len(originals):
                raise ValueError("Every original horizontal plate requires exactly one replacement mapping")
            mappings = {row["original_component_id"]: row for row in replacement_rows}
            for mapping in replacement_rows:
                identity = mapping["original_component_id"]
                original = originals[identity]
                ids = mapping["result_horizontal_component_ids"]
                if horizontal_ids & set(ids) or any(key not in saved or _slab_role(planned[key]) == "slab_step_riser" for key in ids):
                    raise ValueError("Replacement horizontal components are missing, shared or misclassified")
                horizontal_ids.update(ids)
                removed = original_shapes[identity].intersection(unary_union(trims[identity]))
                expected = original_shapes[identity].difference(removed)
                actual = unary_union([saved[key]["footprint"] for key in ids])
                same_shape("edge lower horizontal plate is trimmed by exactly its panel bands", actual, expected, identity)
                same_shape("edge declared horizontal remaining material is exact", _optional_audit_footprint(mapping["remaining_footprint"]), expected, identity)
                same_shape("edge declared removed horizontal material is exact", _optional_audit_footprint(mapping["removed_footprint"]), removed, identity)
                check("edge replacement horizontal elevation and original source Tag remain exact",
                      all(abs(saved[key]["base_z_mm"] - original["base_z_mm"]) < .01
                          and abs(saved[key]["top_z_mm"] - original["base_z_mm"] - original["height_mm"]) < .01
                          and saved[key].get("tag", planned[key].get("tag")) == original["tag"] for key in ids), identity)
            actual_horizontal_ids = {key for key, group in planned.items() if group.get("category") == "slab"
                                     and group.get("slab_system_id") == system and _slab_role(group) != "slab_step_riser"}
            check("edge replacement accounts for every actual horizontal group", horizontal_ids == actual_horizontal_ids, system)
            for key in system_panels:
                group, actual = planned[key], saved[key]
                refs = group.get("riser_audit_ids", [])
                if not refs or any(identity not in link_ids for identity in refs):
                    raise ValueError("Edge full panel lost its original shared edge audit IDs")
                low_ids = group["original_lower_horizontal_component_ids"]
                if not low_ids or any(identity not in originals for identity in low_ids):
                    raise ValueError("Edge full panel lost its original LOWER host snapshots")
                allowed = unary_union([bands[identity] for identity in refs])
                check("edge saved panel never crosses the original LOWER side or approved band",
                      actual["footprint"].difference(allowed).area <= .1, key)
                own_sections = [sections[identity] for identity in refs]
                check("edge saved panel is one complete original section without intermediate slicing",
                      any(abs(actual["base_z_mm"] - bottom) < .01 and abs(actual["top_z_mm"] - top) < .01 for bottom, top in own_sections), key)
                check("edge full panel preserves a lower host original source Tag",
                      actual.get("tag", group.get("tag")) in {originals[identity]["tag"] for identity in low_ids}, key)
            for entry in links:
                identity, band = entry["id"], bands[entry["id"]]
                bottom, top = sections[identity]
                ids = entry["component_ids"]
                if any(key not in system_panels or key not in saved for key in ids):
                    raise ValueError("Shared edge references a missing or non-panel component")
                rows = [saved[key] for key in ids]
                full = [row for row in rows if row["base_z_mm"] <= bottom + .01 and row["top_z_mm"] >= top - .01]
                covered = unary_union([row["footprint"] for row in full])
                same_shape("edge original shared edge receives continuous full-depth coverage", covered.intersection(band), band, identity)
                outer = unary_union([row["footprint"].boundary for row in full])
                line = MultiLineString(entry["shared_boundary"]["lines"])
                check("edge saved panel outer face aligns with the original shared edge", line.difference(outer.buffer(.01)).length <= .1, identity)
                for side in ("lower", "upper"):
                    host_ids = entry["original_" + side + "_horizontal_component_ids"]
                    expected_refs = {key for host in host_ids for key in
                                     [*mappings[host]["result_horizontal_component_ids"], *mappings[host]["riser_component_ids"]]}
                    check("edge " + side + " contact references preserve actual original host replacements",
                          set(entry[side + "_replacement_component_ids"]) == expected_refs, identity)
                remaining_lower = unary_union([saved[key]["footprint"] for host in entry["original_lower_horizontal_component_ids"]
                                               for key in mappings[host]["result_horizontal_component_ids"]])
                inner_contact = band.boundary.intersection(remaining_lower.boundary) if not remaining_lower.is_empty else GeometryCollection()
                check("edge panel contacts the actual trimmed lower plate along its full inner face",
                      inner_contact.difference(outer.buffer(.01)).length <= .1, {"id": identity, "contact_length_mm": inner_contact.length})
                upper_ids = entry["upper_replacement_component_ids"]
                if any(key not in saved for key in upper_ids):
                    raise ValueError("Edge panel upper contact replacement is missing")
                upper_boundary = unary_union([saved[key]["footprint"].boundary for key in upper_ids
                                               if saved[key]["top_z_mm"] > bottom + .01 and saved[key]["base_z_mm"] < top - .01])
                check("edge full panel contacts the actual upper replacement along the original edge",
                      line.difference(upper_boundary.buffer(.01)).length <= .1, identity)
            actual_rows = [saved[key] for key in horizontal_ids | system_panels]
            actual_projection = unary_union([row["footprint"] for row in actual_rows])
            same_shape("edge panels and trimmed plates preserve the entire original plan envelope", actual_projection, envelope, system)
            same_shape("edge final projected audit matches saved material", _audit_footprint(replacement["final_projected_footprint"]), actual_projection, system)
            levels = sorted({round(value, 6) for row in actual_rows for value in (row["base_z_mm"], row["top_z_mm"])} |
                            {value for section in sections.values() for value in section} |
                            {value for group in original_list for value in (group["base_z_mm"], group["base_z_mm"] + group["height_mm"])})
            expected_volume = 0.
            for lo, hi in zip(levels, levels[1:]):
                if hi - lo <= 1e-6:
                    continue
                mid = (lo + hi) / 2
                expected = unary_union([shape for key, shape in original_shapes.items()
                                        if originals[key]["base_z_mm"] < mid < originals[key]["base_z_mm"] + originals[key]["height_mm"]] +
                                       [band for key, band in bands.items() if sections[key][0] < mid < sections[key][1]])
                actual = unary_union([row["footprint"] for row in actual_rows if row["base_z_mm"] < mid < row["top_z_mm"]])
                same_shape("edge full sections obey highest-span T junction priority without missing or extra material", actual, expected,
                           {"system_id": system, "z_mm": [lo, hi]})
                expected_volume += expected.area * (hi - lo)
            volume = sum(row["volume_mm3"] for row in actual_rows)
            check("edge actual closed plate and panel volumes equal complete source sections", abs(volume - expected_volume) <= max(.1, expected_volume * .001),
                  {"system_id": system, "actual_volume_mm3": volume, "expected_volume_mm3": expected_volume})
            report["replacements"].append({"system_id": system, "original_horizontal_count": len(originals),
                                            "actual_horizontal_count": len(horizontal_ids), "actual_panel_count": len(system_panels),
                                            "original_edge_count": len(links), "actual_volume_mm3": volume})
        check("all full-depth panels have original horizontal replacement snapshots", represented_panels == edge_groups,
              {"unbound_panel_ids": sorted(edge_groups - represented_panels)})
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        check("edge full-depth audit has complete consistent source snapshots", False, str(error))
    report["all_pass"] = bool(report["checks"]) and all(item["pass"] for item in report["checks"])
    return report


def _saved_wall_roof_fit_audit(payload, saved_rows):
    """Re-evaluate actual lowest RC undersides before explicit height projections."""
    from dwg_semantic.recognition.source_footprints import _geometry
    from shapely.geometry import GeometryCollection
    from shapely.errors import GEOSException
    _, _, _, unary_union, _ = _geometry()
    audit = payload["wall_under_roof_audit"]
    planned = {group["id"]: group for group in payload["groups"]}
    saved = {row["id"]: row for row in saved_rows}
    report = {"schema": "dwg-saved-wall-under-roof-qa-v1", "checks": [], "changes": []}

    def check(name, passed, detail):
        report["checks"].append({"check": name, "pass": bool(passed), "detail": detail})

    try:
        if audit.get("operation") != "fit_to_lowest_overhead_underside" or not audit.get("all_pass"):
            raise ValueError("Wall underside recipe is incomplete")
        originals = {group["id"]: group for group in audit["original_groups"]}
        roofs = {key: row for key, row in saved.items() if _slab_role(planned[key]) == "overhead_slab"
                 or (_slab_role(planned[key]) == "slab_step_riser" and planned[key].get("host_slab_role") == "overhead_slab")}
        check("wall underside source roof snapshots match actual approved RC", all(group["id"] in roofs and planned[group["id"]] == group
                                                                               for group in audit["roofs"]), None)
        projections = audit.get("height_projection_regions", [])
        for region in projections:
            refs = region["roof_component_ids"]
            check("wall height projection references actual horizontal plates at its exact cap", bool(refs)
                  and all(key in roofs and _slab_role(planned[key]) == "overhead_slab"
                          and abs(roofs[key]["base_z_mm"] - region["cap_z_mm"]) < .01 for key in refs), region["id"])
        cap_roofs = defaultdict(list)
        cap_projections = defaultdict(list)
        if audit["changes"]:
            for roof in roofs.values():
                cap_roofs[round(roof["base_z_mm"], 6)].append(roof["footprint"])
            for region in projections:
                cap_projections[round(region["cap_z_mm"], 6)].append(_audit_footprint(region["footprint"]))
        roof_material = [(cap, unary_union(shapes)) for cap, shapes in sorted(cap_roofs.items())]
        projected_material = [(cap, unary_union(shapes)) for cap, shapes in sorted(cap_projections.items())]
        for change in audit["changes"]:
            identity = change["original_component_id"]
            original = originals[identity]
            original_shape = _audit_footprint(original)
            tolerance=area_tolerance(original_shape)
            bottom, nominal_top = original["base_z_mm"], original["base_z_mm"] + original["height_mm"]
            unclaimed, expected = original_shape, defaultdict(list)
            for cap, material in roof_material:
                portion = unclaimed.intersection(material)
                if portion.area <= tolerance:
                    continue
                expected[cap].append(portion)
                unclaimed = unclaimed.difference(portion)
            actual_cover = original_shape.difference(unclaimed)
            for cap, material in projected_material:
                portion = unclaimed.intersection(material)
                if portion.area <= tolerance:
                    continue
                expected[cap].append(portion)
                unclaimed = unclaimed.difference(portion)
            uncovered = unclaimed
            if uncovered.area > tolerance:
                expected[round(nominal_top, 6)].append(uncovered)
            ids = change["result_component_ids"]
            rows = [saved[key] for key in ids if key in saved]
            check("wall underside actual fitted components are present", len(rows) == len(ids), identity)
            check("wall underside preserves original base and source Tag", all(abs(row["base_z_mm"] - bottom) < .01
                  and row.get("tag") == original["tag"] for row in rows), identity)
            expected_volume, trim, extend = 0., 0., 0.
            for cap, shapes in expected.items():
                target = unary_union(shapes)
                actual = unary_union([row["footprint"] for row in rows if abs(row["top_z_mm"] - cap) < .01])
                error = target.symmetric_difference(actual).area
                check("wall actual top follows lowest saved RC or explicit uncovered height projection", error <= area_tolerance(target,absolute=.1,relative=1e-5),
                      {"original_component_id": identity, "cap_z_mm": cap, "difference_area_mm2": error})
                expected_volume += target.area * (cap - bottom)
                trim += target.area * max(0, nominal_top - cap)
                extend += target.area * max(0, cap - nominal_top)
            actual_xy = unary_union([row["footprint"] for row in rows])
            check("wall underside preserves the complete original XY material", actual_xy.symmetric_difference(original_shape).area <= area_tolerance(original_shape,absolute=.1,relative=1e-5), identity)
            check("wall underside has no unaudited cap elevations", all(any(abs(row["top_z_mm"] - cap) < .01 for cap in expected) for row in rows), identity)
            for region in change["cap_regions"]:
                domain = _audit_footprint(region["footprint"])
                if region["coverage"] == "height_projected":
                    check("wall projected height never overrides actual RC material", domain.intersection(actual_cover).area <= area_tolerance(domain,absolute=.1,relative=0), region["id"])
            actual_volume = sum(row["volume_mm3"] for row in rows)
            from dwg_semantic.geometry.geometry_support import volume_tolerance
            tolerance = volume_tolerance(expected_volume,original_shape.area,absolute=.1,relative=.001)
            check("wall actual fitted volume includes exactly the required trims and extensions", abs(actual_volume - expected_volume) <= tolerance
                  and abs(change["trimmed_volume_mm3"] - trim) <= tolerance and abs(change["extended_volume_mm3"] - extend) <= tolerance,
                  {"original_component_id": identity, "actual_volume_mm3": actual_volume, "expected_volume_mm3": expected_volume,
                   "trimmed_volume_mm3": trim, "extended_volume_mm3": extend})
            report["changes"].append({"original_component_id": identity, "result_component_ids": ids,
                                       "actual_top_z_mm": sorted({row["top_z_mm"] for row in rows}), "actual_volume_mm3": actual_volume})
    except (KeyError, TypeError, ValueError, AttributeError, GEOSException) as error:
        check("wall underside audit contains complete actual source references", False, str(error))
    report["all_pass"] = bool(report["checks"]) and all(item["pass"] for item in report["checks"])
    return report


def _saved_building_cut_audit(payload, saved_rows):
    """Independently evaluate original-minus-actual-RC at every actual Z event."""
    from dwg_semantic.recognition.source_footprints import _geometry
    _, _, _, unary_union, _ = _geometry()
    from shapely.geometry import GeometryCollection
    audit = payload["base_component_cut_audit"]
    saved = {row["id"]: row for row in saved_rows}
    originals = {group["id"]: group for group in audit["original_groups"]}
    report = {"schema": "dwg-saved-building-cut-qa-v1", "checks": [], "cuts": []}

    def check(name, passed, detail):
        report["checks"].append({"check": name, "pass": bool(passed), "detail": detail})

    for row in audit["cuts"]:
        identity = row["original_component_id"]
        original = originals[identity]
        parts = [saved[key] for key in row["result_component_ids"] if key in saved]
        cutters = [saved[key] for key in row["rc_cutter_component_ids"] if key in saved]
        check("saved RC subtraction original parts and cutters present", len(parts) == len(row["result_component_ids"])
              and len(cutters) == len(row["rc_cutter_component_ids"]), identity)
        original_shape = _audit_footprint(original)
        bottom, top = original["base_z_mm"], original["base_z_mm"] + original["height_mm"]
        levels = sorted({round(value, 6) for item in [*parts, *cutters] for value in (item["base_z_mm"], item["top_z_mm"])} | {bottom, top})
        expected_volume, actual_union_volume, sections = 0., 0., []
        for lo, hi in zip(levels, levels[1:]):
            if hi - lo <= 1e-6:
                continue
            mid = (lo + hi) / 2
            original_at_z = original_shape if bottom < mid < top else GeometryCollection()
            occupied = unary_union([part["footprint"] for part in cutters if part["base_z_mm"] < mid < part["top_z_mm"]])
            expected = original_at_z.difference(occupied)
            actual = unary_union([part["footprint"] for part in parts if part["base_z_mm"] < mid < part["top_z_mm"]])
            error = actual.symmetric_difference(expected).area
            check("saved RC subtraction retains exactly original material outside actual RC", error <= area_tolerance(original_shape,absolute=.1,relative=1e-5),
                  {"original_component_id": identity, "z_mm": [lo, hi], "difference_area_mm2": error,
                   "expected_area_mm2": expected.area, "actual_area_mm2": actual.area})
            expected_volume += expected.area * (hi - lo)
            actual_union_volume += actual.area * (hi - lo)
            sections.append({"base_z_mm": lo, "top_z_mm": hi, "remaining_area_mm2": actual.area})
        actual_volume = sum(part["volume_mm3"] for part in parts)
        original_volume = original_shape.area * (top - bottom)
        removed_volume = original_volume - expected_volume
        from dwg_semantic.geometry.geometry_support import volume_tolerance
        tolerance=volume_tolerance(original_volume,original_shape.area,absolute=.1,relative=.001)
        check("saved RC subtraction remaining signed volume equals independent difference", abs(actual_volume - expected_volume) <= tolerance
              and abs(actual_union_volume - actual_volume) <= tolerance,
              {"original_component_id": identity, "actual_volume_mm3": actual_volume, "expected_volume_mm3": expected_volume})
        check("saved RC subtraction audit volume is source consistent", abs(row["remaining_volume_mm3"] - expected_volume) <= tolerance
              and abs(row["removed_volume_mm3"] - removed_volume) <= tolerance
              and abs(row["original_volume_mm3"] - original_volume) <= tolerance, identity)
        check("saved RC subtraction preserves original primary Tag", all(part.get("tag") == original["tag"] for part in parts), identity)
        report["cuts"].append({"original_component_id": identity, "result_component_ids": row["result_component_ids"],
                               "original_volume_mm3": original_volume, "actual_remaining_volume_mm3": actual_volume,
                               "removed_volume_mm3": removed_volume, "actual_z_sections": sections})
    report["all_pass"] = all(item["pass"] for item in report["checks"])
    return report

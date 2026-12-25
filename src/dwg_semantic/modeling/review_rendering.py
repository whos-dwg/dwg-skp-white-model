"""Render review evidence without starting a review."""
from __future__ import annotations

import html
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from dwg_semantic.core.workflow_io import _read
from dwg_semantic.modeling.source_inventory import _model_entities
from dwg_semantic.recognition.source_geometry import entity_segments


def _short(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def render_review(job: Path, document: dict, decisions: dict, payload: dict, review: dict, *, display=None, _publication=None) -> None:
    from dwg_semantic.core.workflow_observation import measured
    from dwg_semantic.modeling.review_display import DISPLAY_FILE, read_display
    if display is None:
        display = read_display(job / DISPLAY_FILE) if (job / DISPLAY_FILE).is_file() else {}
    layers = _publication.read('layers.json') if _publication is not None else _read(job / "layers.json")
    rows = ["# DWG → SKP 待核定方案", "", f"狀態：{review['status']}；立體構件：{review['group_count']}；單位：mm。", "", "先確認彩色平面、原圖層用途、建模範圍、輪廓與尺寸。紅色表示尚未指定用途。", "", "![來源與候選輪廓](review.svg)", "", "| 原圖層／有效圖層 | 物件數 | 建議／指定用途 | 高度 mm | 輪廓已確認 |", "|---|---:|---|---:|---|"]
    if display.get('title'):
        rows[0] = '# ' + display['title'].replace('\n', ' ')
    if display.get('caption'):
        rows[2:2] = [display['caption'], '']
    if isinstance(decisions.get('notes'), str):
        rows += ['', '## 本版說明', '', decisions['notes']]
    if decisions.get('modeling_standard'):
        rows[2:2]=['固定白模規範：樓板整片等厚，原外框及孔界不動；牆柱與全高帷幕到當地板底；樓梯整間含平台挖空；防火門／捲簾本體不建，2D洞口及門檻證據保留。', '']
    if review.get("source_profile"):
        identity = review["source_profile"]
        rows[2:2] = [f"來源規則：{identity.get('selector') or identity.get('profile_id') or 'explicit legacy file'}；版本：{identity['version']}；SHA-256：{identity['profile_sha256']}。", ""]
    for layer in layers:
        config = decisions.get("layer_mapping", {}).get(layer["layer"], {})
        escape = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
        rows.append(f"| {escape(layer['layer'])} | {layer['count']} | {escape(config.get('category') or '待確認')} | {config.get('height_mm') or decisions.get('default_height_mm') or '待確認'} | {'是' if config.get('footprint_confirmed') else '否／不適用'} |")
    rows += ["", "## 實際候選構件與尺寸", "", "下表是將要建成的有效尺寸，已套用逐物件覆寫。圖層表只列預設值，請以下表核對例外。", "", "| 構件 ID | 分類 | 原圖層／主要 Tag | 基底 Z mm | 高度 mm | 頂部 Z mm |", "|---|---|---|---:|---:|---:|"]
    for group in payload.get("groups", []):
        base, height = group.get("base_z_mm", 0), group.get("height_mm")
        top = base + height if isinstance(base, (int, float)) and isinstance(height, (int, float)) else "待確認"
        clean = lambda value: str(value).replace("|", "\\|").replace("\n", " ")
        rows.append(f"| {clean(group.get('id'))} | {clean(group.get('category'))} | {clean(group.get('source_layer'))} / {clean(group.get('tag', group.get('source_layer')))} | {base} | {height} | {top} |")
    rows += ["", "## 尺寸、輪廓與個別決策", "", f"預設高度：{decisions.get('default_height_mm')} mm；開口高度：{decisions.get('opening_height_mm')} mm；地坪標高：{decisions.get('floor_datum_m', '未指定')} m；來源圖層政策：{decisions.get('source_tag_policy', 'effective')}。", ""]
    for layer, config in decisions.get("layer_mapping", {}).items():
        rows.append(f"- 圖層 `{layer}`：{_short(config)}")
    for key, config in decisions.get("object_overrides", {}).items():
        rows.append(f"- 單件覆寫 `{key}`：{_short(config)}")
    if decisions.get("opening_patches"):
        rows += ["", "## AutoCAD 選取開口修訂", "", "下列開口來自使用者在來源 DWG 的明確 Pickfirst 選取；仍須核對宿主、平面範圍、基底及高度。", "", "| 修訂 ID | CAD Handle | 宿主 | 基底 Z mm | 高度 mm | 輪廓依據 |", "|---|---|---|---:|---:|---|"]
        for patch in decisions.get("opening_patches", []):
            clean = lambda value: str(value).replace("|", "\\|").replace("\n", " ")
            rows.append(f"| {clean(patch.get('id'))} | {clean(patch.get('selection_handle'))} | {clean(', '.join(patch.get('host_ids', [])))} | {patch.get('base_z_mm')} | {patch.get('height_mm')} | {clean(patch.get('footprint_basis'))} |")
    if decisions.get("slabs", {}).get("enabled"):
        rows += ["", "## RC 樓板新增範圍", "", "原建築構件保留，以下樓板決策屬本次新增方案；舊版確認不代表已核定新增樓板。", "", "```json", json.dumps(decisions["slabs"], ensure_ascii=False, indent=2), "```", "", "完整板域、分區、留洞與尺寸依據見 model.plan.json 的 slab_audit；無特別條件時缺少板厚採可覆寫的白模預設 200 mm，缺少標高仍需確認。"]
    rows += ["", "## 阻擋項目", ""] + ([f"- {_short(item)}" for item in review["blockers"]] or ["無。等待使用者明確核定本版本。"])
    rows += ["", "## 提醒與未建模內容", ""] + ([f"- {_short(item)}" for item in [*review.get("warnings", []), *review.get("unsupported", []), *payload.get("excluded", [])]] or ["沒有額外警告，參考物件與排除清單如下。"])
    rows += ["", f"保留參考物件：{len(payload.get('references', []))}；排除物件：{len(payload.get('excluded', []))}。完整逐物件清單見 model.plan.json 及 review.json。"]
    reference_counts = Counter((str(item.get("source_layer")), str(item.get("reason"))) for item in payload.get("references", []))
    rows += [f"- 參考圖層 `{layer}`：{count} 件；原因：{reason}。" for (layer, reason), count in sorted(reference_counts.items())]
    rows += ["", "## 核定方式", "", "由使用者在對話中確認方案；Codex 再依原話保存核定紀錄。請勿把產生草稿或舊案例核定當作本次核定。", "", "修改 decisions.json 後重新執行 review。核定後來源、決策、輪廓或程式有變，都需要新版本重新檢查。", ""]
    if _publication is None:
        (job / "review.md").write_text("\n".join(rows), encoding="utf-8")
    else:
        _publication.text('review.md', "\n".join(rows))
    measured('presentation_coordinate_draw', draw_svg, job / "review.svg", document, decisions, payload,
             display=display, **({'_publication': _publication} if _publication is not None else {}))


def _points(value: Any) -> list[list[float]]:
    output = []
    for point in value or []:
        point = point.get("point", point) if isinstance(point, dict) else point
        if isinstance(point, dict):
            point = [point.get("x"), point.get("y")]
        try:
            x, y = float(point[0]), float(point[1])
            if math.isfinite(x) and math.isfinite(y):
                output.append([x, y])
        except (TypeError, ValueError, IndexError):
            continue
    return output


def draw_svg(path: Path, document: dict, decisions: dict, payload: dict, *, display=None, _publication=None) -> None:
    paths = []
    extents = []
    for entity in _model_entities(document):
        original = str(entity.get("original_layer", entity.get("layer", "0")))
        effective = str(entity.get("effective_layer") or entity.get("layer") or "0")
        layer = effective if original in {"0", "Layer0"} and decisions.get("source_tag_policy", "effective") == "effective" else original
        category = decisions.get("object_overrides", {}).get(str(entity.get("entity_id") or entity.get("id") or entity.get("handle")), {}).get("category", decisions.get("layer_mapping", {}).get(layer, {}).get("category"))
        points = _points(entity.get("curve_points_world"))
        if not points:
            try:
                segments = entity_segments(entity)
                for segment in segments:
                    paths.append(([list(segment.p1), list(segment.p2)], layer, category))
                    extents.extend([segment.p1, segment.p2])
            except (ValueError, TypeError, KeyError):
                pass
        else:
            paths.append((points, layer, category))
            extents.extend(points)
    for group in payload.get("groups", []):
        extents.extend(_points(group.get("outer")))
    if extents:
        x0, y0 = min(p[0] for p in extents), min(p[1] for p in extents)
        x1, y1 = max(p[0] for p in extents), max(p[1] for p in extents)
    else:
        x0, y0, x1, y1 = 0, 0, 100, 100
    scale = min(1120 / max(x1-x0, 1), 690 / max(y1-y0, 1))
    def coordinates(points: list) -> str:
        return " ".join(f"{40+(p[0]-x0)*scale:.3f},{780-(p[1]-y0)*scale:.3f}" for p in points)
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="840" viewBox="0 0 1200 840">', '<rect width="1200" height="840" fill="#f8f7f4"/>', '<text x="40" y="34" font-family="sans-serif" font-size="20" fill="#273342">DWG / SOURCE LAYERS + MODEL FOOTPRINTS</text>', '<text x="40" y="58" font-family="sans-serif" font-size="12" fill="#657080">Plan view · units mm · candidate geometry, requires user confirmation</text>']
    if (display or {}).get('title'):
        svg[2] = '<text x="40" y="34" font-family="sans-serif" font-size="20" fill="#273342">' + html.escape(display['title']) + '</text>'
    if (display or {}).get('caption'):
        svg[3] = '<text x="40" y="58" font-family="sans-serif" font-size="12" fill="#657080">' + html.escape(display['caption']) + '</text>'
    for points, layer, category in paths:
        svg.append(f'<polyline points="{coordinates(points)}" fill="none" stroke="{COLORS.get(category, COLORS[None])}" stroke-width="0.8" opacity="0.7"><title>{html.escape(layer)} / {html.escape(str(category or "UNRESOLVED"))}</title></polyline>')
    for group in payload.get("groups", []):
        rings = [_points(group.get("outer")), *[_points(ring) for ring in group.get("holes", [])]]
        parts = []
        for ring in rings:
            if ring:
                pairs = coordinates(ring).split()
                parts.append("M " + " L ".join(pairs) + " Z")
        category = group.get("category")
        color = COLORS.get(category, "#5b7286")
        label = f"{group.get('name', group.get('id'))} / {group.get('source_layer')} / z={group.get('base_z_mm')} + {group.get('height_mm')} mm"
        svg.append(f'<path d="{" ".join(parts)}" fill="{color}" fill-opacity="0.25" stroke="{color}" stroke-width="1.1" fill-rule="evenodd"><title>{html.escape(label)}</title></path>')
    for opening in payload.get("selection_opening_audit", []):
        footprint = opening.get("clearance_footprint") or {}
        rings = [_points(footprint.get("outer")), *[_points(ring) for ring in footprint.get("holes", [])]]
        parts = []
        for ring in rings:
            if ring:
                pairs = coordinates(ring).split()
                parts.append("M " + " L ".join(pairs) + " Z")
        if parts:
            label = f"CAD selection opening {opening.get('selection_handle')} / z={opening.get('base_z_mm')} + {opening.get('height_mm')} mm"
            svg.append(f'<path d="{" ".join(parts)}" fill="#77b3d7" fill-opacity="0.72" stroke="#1f628c" stroke-width="1.8" fill-rule="evenodd"><title>{html.escape(label)}</title></path>')
    svg.append('<text x="40" y="818" font-family="sans-serif" font-size="12" fill="#657080">Original XY retained. Red: unresolved use. Filled regions: proposed model footprint. Check review.md for scope and heights.</text></svg>')
    if _publication is None:
        path.write_text("\n".join(svg), encoding="utf-8")
    else:
        _publication.text(path.name, "\n".join(svg))


COLORS = {"architectural_wall": "#ce5882", "structural_wall": "#cd912d", "column": "#168b76", "curtain": "#3376bd", "curtain_accessory": "#728d96", "slab": "#538caa", "opening": "#77b3d7", "reference": "#adb4bf", "exclude": "#d2d5da", None: "#c34238"}

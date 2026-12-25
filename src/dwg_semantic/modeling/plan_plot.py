"""Render source linework and evidence overlays as a two-dimensional plan."""
from collections import defaultdict

from shapely.geometry import Point
from shapely.geometry.polygon import orient

from dwg_semantic.core.primitives import polygon_parts
from dwg_semantic.core.workflow_io import _write_bytes_if_changed


def _label_grid(labels):
    """Index dense candidate clusters in a grid, preserving every hole ID."""
    if len(labels) <= 80:
        return labels, [], [], []
    count = 8
    x, y = zip(*[(point.x, point.y) for _, point in labels])
    min_x, min_y = min(x), min(y)
    dx = max(max(x) - min_x, 1) / count
    dy = max(max(y) - min_y, 1) / count
    cells = defaultdict(list)
    for name, point in labels:
        column = min(count - 1, int((point.x - min_x) / dx))
        row = min(count - 1, int((point.y - min_y) / dy))
        cells[row, column].append(name)
    cell_labels, index = [], []
    for (row, column), names in sorted(cells.items()):
        cell = f"{chr(65 + row)}{column + 1}"
        cell_labels.append((cell, Point(min_x + (column + .5) * dx, min_y + (row + .5) * dy)))
        for start in range(0, len(names), 7):
            index.append(f"{cell if start == 0 else '  ':>2}   {' '.join(names[start:start + 7])}")
    return cell_labels, index, [min_x + i * dx for i in range(count + 1)], [min_y + i * dy for i in range(count + 1)]


def render_plan(path, index, layers, *, title, labels=(), inside_labels=(), markers=()):
    import matplotlib
    matplotlib.use("Agg", force=True)
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import LineCollection
    from matplotlib.figure import Figure
    from matplotlib.font_manager import fontManager
    from matplotlib.lines import Line2D
    from matplotlib.path import Path as PlotPath
    from matplotlib.patches import PathPatch

    labels, label_index, grid_x, grid_y = _label_grid(list(labels))
    sides = defaultdict(list)
    installed = {font.name for font in fontManager.ttflist}
    fonts = [name for name in ("Microsoft JhengHei", "SimHei", "DejaVu Sans") if name in installed]
    with matplotlib.rc_context({"font.family": fonts or ["sans-serif"], "axes.unicode_minus": False}):
        index_rows = (len(label_index) + 3) // 4
        index_height = .55 + index_rows * .16 if label_index else 0
        map_height = max(9, len(labels) * .19 + 2)
        height = map_height + index_height
        figure = Figure(figsize=(14, height), dpi=155, facecolor="white")
        canvas = FigureCanvasAgg(figure)
        axes = figure.add_axes([.1, (1.0 + index_height) / height, .8, (map_height - 1.6) / height], aspect="equal")
        axes.set_axis_off()
        axes.set_title(title, fontsize=17, pad=14, color="#202831")
        raw = [list(line.coords) for line in index.lines]
        axes.add_collection(LineCollection(raw, colors="#bfc3c8", linewidths=.45, zorder=1), autolim=False)
        handles = [Line2D([], [], color="#bfc3c8", label="Original CAD")]
        bounds = [(point[0], point[1], point[0], point[1]) for point, _ in markers]
        for name, geometries, color, fill, linestyle in layers:
            shown = False
            for geometry in geometries:
                if geometry.is_empty:
                    continue
                shown = True
                bounds.append(geometry.bounds)
                for polygon in polygon_parts(geometry):
                    polygon = orient(polygon)
                    rings = [PlotPath(ring.coords, closed=True) for ring in (polygon.exterior, *polygon.interiors)]
                    axes.add_patch(PathPatch(PlotPath.make_compound_path(*rings), edgecolor=color,
                                             facecolor=fill, linestyle=linestyle, linewidth=1.15, zorder=2))
                lines = polygon_parts(geometry, "LineString")
                if lines:
                    axes.add_collection(LineCollection([list(line.coords) for line in lines], colors=color,
                                                       linestyles=linestyle, linewidths=1.45, zorder=3))
            if shown:
                handles.append(Line2D([], [], color=color, linestyle=linestyle, label=name))
        for point, color in markers:
            axes.plot(*point, marker="+", color=color, markersize=8, zorder=4)
        for x in grid_x:
            axes.plot([x, x], [grid_y[0], grid_y[-1]], linestyle=":", color="#647891", linewidth=.55, zorder=3)
        for y in grid_y:
            axes.plot([grid_x[0], grid_x[-1]], [y, y], linestyle=":", color="#647891", linewidth=.55, zorder=3)
        if not bounds:
            bounds = [line.bounds for line in index.lines]
        if bounds:
            x1, y1 = (min(row[i] for row in bounds) for i in (0, 1))
            x2, y2 = (max(row[i] for row in bounds) for i in (2, 3))
            pad = max(x2 - x1, y2 - y1, 1) * .065
            axes.set_xlim(x1 - pad, x2 + pad)
            axes.set_ylim(y1 - pad, y2 + pad)
            for name, point in labels:
                sides[point.x > (x1 + x2) / 2].append((name, point))
        # Each gutter has its own evenly spaced label lanes, independent of plan aspect.
        for right, rows in sides.items():
            for i, (name, point) in enumerate(sorted(rows, key=lambda row: (row[1].y, row[1].x, row[0]))):
                lane_y = (index_height + map_height * (.14 + .70 * (i + .5) / len(rows))) / height
                axes.annotate(name, xy=(point.x, point.y), xytext=(.925 if right else .075, lane_y),
                              textcoords="figure fraction", ha="left" if right else "right", va="center",
                              fontsize=8, color="#8e243c", zorder=5,
                              bbox={"facecolor": "white", "edgecolor": "none", "pad": 1},
                              arrowprops={"arrowstyle": "-", "lw": .55, "color": "#a73a54"})
        for name, point in inside_labels:
            axes.text(point.x, point.y, name, ha="center", va="center", fontsize=8, color="#8e243c", zorder=6,
                      bbox={"facecolor": "white", "edgecolor": "none", "pad": 1})
        figure.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, (.22 + index_height) / height),
                      ncol=min(4, len(handles)),
                      frameon=False, fontsize=9)
        if label_index:
            figure.text(.06, (index_height - .12) / height, "Penetrations by grid cell", fontsize=10, va="top")
            for i, line in enumerate(label_index):
                column, row = divmod(i, index_rows)
                figure.text(.06 + .235 * column, (index_height - .43 - .16 * row) / height,
                            line, fontsize=7, family="DejaVu Sans Mono", va="top", color="#8e243c")
        from io import BytesIO
        buffer = BytesIO()
        canvas.print_png(buffer)
        _write_bytes_if_changed(path, buffer.getvalue())

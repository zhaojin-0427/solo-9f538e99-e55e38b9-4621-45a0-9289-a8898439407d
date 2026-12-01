"""Black-and-white SVG rendering for proof pages.

Each chart is rendered as one main panel containing the non-extracted series
plus one small side panel per extracted series appearing in that chart.
A legend (line style + marker + series name) is drawn above the panels.
"""

from __future__ import annotations

from xml.sax.saxutils import escape

from .solver import LINE_STYLES

# Distinct markers so series stay distinguishable in a pure black-and-white
# handout even where two lines happen to use the same style.
MARKERS = ("circle", "square", "triangle", "diamond", "cross", "plus")

STYLE_DASHARRAY = {
    "solid": None,
    "dashed": "9,6",
    "dotted": "2,5",
}


def _marker_def(marker, x, y, size=4, stroke_width=1.4):
    sw = stroke_width
    if marker == "circle":
        return f'<circle cx="{x}" cy="{y}" r="{size}" fill="none" stroke="#000" stroke-width="{sw}"/>'
    if marker == "square":
        return (f'<rect x="{x - size}" y="{y - size}" width="{2 * size}" '
                f'height="{2 * size}" fill="none" stroke="#000" stroke-width="{sw}"/>')
    if marker == "triangle":
        d = f"M {x} {y - size - 1} L {x + size + 1} {y + size} L {x - size - 1} {y + size} Z"
        return f'<path d="{d}" fill="none" stroke="#000" stroke-width="{sw}"/>'
    if marker == "diamond":
        d = f"M {x} {y - size - 1} L {x + size + 1} {y} L {x} {y + size + 1} L {x - size - 1} {y} Z"
        return f'<path d="{d}" fill="none" stroke="#000" stroke-width="{sw}"/>'
    if marker == "cross":
        return (f'<path d="M {x - size} {y - size} L {x + size} {y + size} '
                f'M {x + size} {y - size} L {x - size} {y + size}" '
                f'stroke="#000" stroke-width="{sw}"/>')
    # plus
    return (f'<path d="M {x - size} {y} L {x + size} {y} '
            f'M {x} {y - size} L {x} {y + size}" '
            f'stroke="#000" stroke-width="{sw}"/>')


def _polyline_points(values, x0, w, y0, h, ymin, ymax):
    n = len(values)
    span = (ymax - ymin) or 1
    pts = []
    for i, v in enumerate(values):
        x = x0 + (w * i / (n - 1) if n > 1 else w / 2)
        y = y0 + h - (v - ymin) / span * h
        pts.append((x, y))
    return pts


# A4 content column width used by the handout sheets; panels share this width
# so the proof geometry is preserved and every height maps 1:1 to millimetres.
PRINT_WIDTH_MM = 174
PRINT_HEADER_MM = 24


def _panel_geometry(width, height, pad_l, pad_r, pad_t, pad_b):
    return pad_l, pad_t, width - pad_l - pad_r, height - pad_t - pad_b


def _value_range(values_by_series):
    all_values = [v for entry in values_by_series.values() for v in entry[3]]
    if not all_values:
        all_values = [0, 1]
    ymin, ymax = min(all_values), max(all_values)
    if ymin == ymax:
        ymin -= 1
        ymax += 1
    # pad the value range slightly so markers are not clipped
    margin = (ymax - ymin) * 0.08
    return ymin - margin, ymax + margin


def _draw_panel_body(values_by_series, x0, y0, w, h, ymin, ymax,
                     marker_scale=1.0, label_size=10, line_width=1.8,
                     marker_stroke=1.4):
    """Axes, grid, polylines and markers inside a panel box of size w x h."""
    parts = [
        f'<rect x="{x0}" y="{y0}" width="{w}" height="{h}" '
        f'fill="#fff" stroke="#000" stroke-width="1.2"/>',
    ]
    steps = 4
    for k in range(steps + 1):
        val = ymin + (ymax - ymin) * k / steps
        gy = y0 + h - h * k / steps
        parts.append(
            f'<line x1="{x0}" y1="{gy:.2f}" x2="{x0 + w}" y2="{gy:.2f}" '
            f'stroke="#bbb" stroke-width="0.6" stroke-dasharray="3,4"/>'
        )
        parts.append(
            f'<text x="{x0 - 5}" y="{gy + 3.5:.2f}" text-anchor="end" '
            f'font-size="{label_size}" fill="#000">{val:.0f}</text>'
        )
    n = max((len(entry[3]) for entry in values_by_series.values()), default=2)
    n = max(n, 2)
    for i in range(n):
        gx = x0 + w * i / (n - 1)
        parts.append(
            f'<line x1="{gx:.2f}" y1="{y0 + h}" x2="{gx:.2f}" '
            f'y2="{y0 + h + 4}" stroke="#000" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{gx:.2f}" y="{y0 + h + 16}" text-anchor="middle" '
            f'font-size="{label_size}" fill="#000">{i + 1}</text>'
        )

    for sid, (name, style, marker, values) in values_by_series.items():
        pts = _polyline_points(values, x0, w, y0, h, ymin, ymax)
        pstr = " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)
        dash = STYLE_DASHARRAY.get(style)
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(
            f'<polyline points="{pstr}" fill="none" stroke="#000" '
            f'stroke-width="{line_width}"{dash_attr}/>'
        )
        for x, y in pts:
            parts.append(_marker_def(
                marker, x, y, size=4 * marker_scale,
                stroke_width=marker_stroke,
            ))
    return "".join(parts)


def render_print_panel_svg(values_by_series, height_mm, title,
                           width_mm=PRINT_WIDTH_MM):
    """Render one handout panel with its drawing area exactly ``height_mm`` mm.

    The SVG box is height_mm millimetres tall; internal padding is fixed in
    millimetres so the plotted drawing region occupies the requested height.
    ``values_by_series`` entries are (name, style, marker, values), the same
    tuples used by the on-screen proof preview, so the signed-off y-values,
    line styles and extraction results are reused unchanged.
    """
    pad_l, pad_r, pad_t, pad_b = 9.0, 3.5, 6.0, 7.0
    x0, y0 = pad_l, pad_t
    w = width_mm - pad_l - pad_r
    h = height_mm - pad_t - pad_b
    ymin, ymax = _value_range(values_by_series)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width_mm}mm" height="{height_mm}mm" '
        f'viewBox="0 0 {width_mm} {height_mm}" role="img" '
        f'aria-label="{escape(str(title))}">',
        _draw_panel_body(
            values_by_series, x0, y0, w, h, ymin, ymax,
            marker_scale=0.9, label_size=2.8, line_width=0.5,
            marker_stroke=0.4,
        ),
        f'<text x="{x0}" y="{y0 - 1.6:.2f}" font-size="3.4" '
        f'font-weight="bold" fill="#000">{escape(str(title))}</text>',
        "</svg>",
    ]
    return "".join(parts)


def render_print_legend_svg(items, width_mm=PRINT_WIDTH_MM,
                            height_mm=PRINT_HEADER_MM, chart_label=""):
    """Render the 24 mm chart-number + legend band for one side of a sheet.

    ``items`` is the (name, style, marker) tuples of every series that this
    side shows for the chart. Markers and dash patterns come from the frozen
    proof, so the handout legend matches the signed-off preview.
    """
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width_mm}mm" height="{height_mm}mm" '
        f'viewBox="0 0 {width_mm} {height_mm}" role="img">',
        f'<rect x="0" y="0" width="{width_mm}" height="{height_mm}" '
        f'fill="#fff" stroke="#000" stroke-width="0.3"/>',
        f'<text x="2" y="4.6" font-size="3.8" font-weight="bold" '
        f'fill="#000">{escape(str(chart_label))}</text>',
    ]
    columns = 3
    row_h = 5.2
    col_w = width_mm / columns
    for idx, (name, style, marker) in enumerate(items):
        col, row = idx % columns, idx // columns
        bx = col * col_w + 2
        by = 9.2 + row * row_h
        dash = STYLE_DASHARRAY.get(style)
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(
            f'<line x1="{bx}" y1="{by}" x2="{bx + 9}" y2="{by}" '
            f'stroke="#000" stroke-width="0.6"{dash_attr}/>'
        )
        parts.append(_marker_def(
            marker, bx + 4.5, by, size=1.2, stroke_width=0.4,
        ))
        parts.append(
            f'<text x="{bx + 11}" y="{by + 1.3:.2f}" font-size="3.2" '
            f'fill="#000">{escape(str(name))}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _draw_panel(values_by_series, width, height, title=None):
    """Render one coordinate panel; returns an SVG <g> snippet string."""
    pad_l, pad_r, pad_t, pad_b = 34, 12, 22, 26
    x0, y0, w, h = _panel_geometry(
        width, height, pad_l, pad_r, pad_t, pad_b
    )
    ymin, ymax = _value_range(values_by_series)
    parts = [_draw_panel_body(
        values_by_series, x0, y0, w, h, ymin, ymax
    )]
    if title:
        parts.append(
            f'<text x="{x0}" y="{y0 - 7}" font-size="12" '
            f'font-weight="bold" fill="#000">{escape(title)}</text>'
        )
    return "".join(parts)


def _legend_svg(items, width):
    """items: list of (name, style, marker)."""
    line_h = 18
    height = line_h * max(1, (len(items) + 3) // 4) + 8
    col_w = width / 4
    parts = [f'<rect x="0" y="0" width="{width}" height="{height}" fill="#fff"/>']
    for idx, (name, style, marker) in enumerate(items):
        col, row = idx % 4, idx // 4
        bx = col * col_w + 6
        by = row * line_h + 12
        dash = STYLE_DASHARRAY.get(style)
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(
            f'<line x1="{bx}" y1="{by}" x2="{bx + 34}" y2="{by}" '
            f'stroke="#000" stroke-width="1.8"{dash_attr}/>'
        )
        parts.append(_marker_def(marker, bx + 17, by, size=3.5))
        parts.append(
            f'<text x="{bx + 42}" y="{by + 4}" font-size="11" '
            f'fill="#000">{escape(str(name))}</text>'
        )
    return f'<g>{"".join(parts)}</g>', height


def split_chart_rows(rows, proof):
    """Split a chart's rows into combined-panel and extracted-panel data.

    Returns (main, sides, legend_items) where each panel mapping is
    ``{series_id: (name, style, marker, values)}`` and legend items are
    ``(name, style, marker)`` tuples. Signed-off proof data (y-values, line
    styles, extraction result) is used verbatim.
    """
    styles = {int(k): v for k, v in proof["styles"].items()}
    extracted_styles = {
        int(k): v for k, v in proof.get("extracted_styles", {}).items()
    }
    extracted = set(proof["extracted"])
    markers = {int(k): v for k, v in proof["markers"].items()}

    main, sides, legend_items = {}, {}, []
    for row in rows:
        sid = row["series_id"]
        name = row["series_name"]
        values = row["y_values"]
        marker = markers.get(sid, MARKERS[sid % len(MARKERS)])
        # Rows only exist for series that appear on this chart; an extracted
        # series therefore gets a small panel here only when it has y-values.
        if sid in extracted:
            style = extracted_styles.get(sid, LINE_STYLES[0])
            sides[sid] = (name, style, marker, values)
        else:
            # Series added after the current proof get a safe default until
            # the next proof assigns a real style.
            style = styles.get(sid, LINE_STYLES[0])
            main[sid] = (name, style, marker, values)
        legend_items.append((name, style, marker))
    return main, sides, legend_items


def render_chart_svg(chart_name, rows, proof, n_points, width=760):
    """rows: list of dicts with series_id, series_name, y_values (this chart).
    proof: proof payload containing styles/extracted/markers.
    """
    main, sides, legend_items = split_chart_rows(rows, proof)

    legend_g, legend_h = _legend_svg(legend_items, width)

    panel_h = 300
    side_h = 170
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'viewBox="0 0 {width} 1000" role="img">',
        f'<g transform="translate(0,0)">{legend_g}</g>',
        f'<g transform="translate(0,{legend_h + 6})">',
        _draw_panel(main, width, panel_h, title=f"{chart_name}（合绘）"),
    ]
    y_cursor = panel_h + 12
    for sid, (name, style, marker, values) in sides.items():
        parts.append(
            f'<g transform="translate(0,{y_cursor})">'
            + _draw_panel(
                {sid: (name, style, marker, values)},
                width, side_h,
                title=f"拆出：{name}",
            )
            + "</g>"
        )
        y_cursor += side_h + 12

    total_h = legend_h + 6 + y_cursor
    parts.append("</g>")
    parts.append(f'<rect x="0" y="0" width="{width}" height="{total_h}" fill="none"/>')
    parts.append("</svg>")
    svg = "".join(parts)
    # Set the real height now that all panels are known.
    return svg.replace('viewBox="0 0 760 1000" height="1000"',
                       f'viewBox="0 0 {width} {total_h}" height="{total_h}"')

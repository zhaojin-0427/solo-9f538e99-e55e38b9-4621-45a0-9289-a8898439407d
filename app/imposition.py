"""A4 duplex imposition solver for signed-off chart handouts.

Domain rules (from the brief):

* The teaching assistant ticks the charts to print and gives, for every chart,
  an integer millimetre height for its combined main panel and for each small
  panel pulled out of it. The drawing area is placed at exactly that height.
* The main panel and all small panels of one chart must be printed on the
  SAME physical sheet. Main panels go on the front; small panels may be split
  across the front and the back.
* Each side offers ``SIDE_CAPACITY_MM`` millimetres of usable height.
* Whenever a side uses a chart, a fixed ``CHART_HEADER_MM`` band is reserved
  on that side for the chart number and legend, charged only once per chart
  per side, no matter how many of its panels sit there.
* A chart that cannot fit even when it occupies a whole sheet on its own is
  reported as blocking and printing stops.
* Among all feasible arrangements the one using the fewest sheets is wanted.

With at most four charts per manuscript the search can stay exhaustive: set
partitions of the selected charts are enumerated for an increasing number of
sheets, and each candidate sheet is filled by a memoised backtracking search
(front tried before the back, main panels forced to the front). The first
feasible partition therefore minimises sheet count, and every tie is resolved
deterministically.
"""

from __future__ import annotations

SIDE_CAPACITY_MM = 260
CHART_HEADER_MM = 24
# A panel can never be taller than a side minus the header band that the
# chart it belongs to must reserve.
PANEL_LIMIT_MM = SIDE_CAPACITY_MM - CHART_HEADER_MM

FRONT = "front"
BACK = "back"
MAIN = "main"
SMALL = "small"


def _panel(chart_id, kind, height_mm, series_id=None, series_name=None):
    return {
        "chart_id": chart_id,
        "kind": kind,
        "series_id": series_id,
        "series_name": series_name,
        "height_mm": height_mm,
    }


def _chart_panels(chart):
    """Panels of one chart in fixed render order: main then smalls."""
    panels = [_panel(chart["id"], MAIN, chart["main_height"])]
    for small in chart["smalls"]:
        panels.append(_panel(
            chart["id"], SMALL, small["height_mm"],
            series_id=small["series_id"], series_name=small.get("name"),
        ))
    return panels


def _side_charge(used_mm, chart_set, chart_id):
    """Height after adding a panel, including the header if first on side."""
    header = 0 if chart_id in chart_set else CHART_HEADER_MM
    return used_mm + header, header


def assign_sheet(panels):
    """Try to place ``panels`` on the two sides of one sheet.

    Main panels are forced onto the front; small panels may take either side.
    Returns ``(front_panels, back_panels)`` in the original panel order, or
    ``None`` when nothing fits.
    """
    memo = set()

    def dfs(index, front_used, back_used, front_charts, back_charts,
            front, back):
        if index == len(panels):
            return list(front), list(back)
        state = (
            index, front_used, back_used,
            tuple(sorted(front_charts)), tuple(sorted(back_charts)),
        )
        if state in memo:
            return None
        panel = panels[index]
        cid = panel["chart_id"]

        # Front is always tried first so the deterministic solution keeps as
        # much as possible on the front side.
        charged, _ = _side_charge(front_used, front_charts, cid)
        if charged + panel["height_mm"] <= SIDE_CAPACITY_MM:
            result = dfs(
                index + 1,
                charged + panel["height_mm"], back_used,
                front_charts | {cid}, back_charts,
                front + [panel], back,
            )
            if result is not None:
                return result

        if panel["kind"] != MAIN:
            charged, _ = _side_charge(back_used, back_charts, cid)
            if charged + panel["height_mm"] <= SIDE_CAPACITY_MM:
                result = dfs(
                    index + 1,
                    front_used, charged + panel["height_mm"],
                    front_charts, back_charts | {cid},
                    front, back + [panel],
                )
                if result is not None:
                    return result

        memo.add(state)
        return None

    return dfs(0, 0, 0, frozenset(), frozenset(), [], [])


def _partitions(items, k):
    """Yield set partitions of ``items`` into exactly ``k`` non-empty tuples.

    Blocks are sorted tuples ordered by their smallest element, and the
    sequence of blocks is yielded in lexicographic order, so callers get a
    deterministic enumeration.
    """
    items = tuple(sorted(items))

    def grow(prefix, remaining, k):
        if k == 1:
            if remaining:
                yield tuple(prefix + [remaining])
            return
        if not remaining or len(remaining) < k:
            # Not enough elements left to open the remaining blocks.
            return
        # The smallest remaining element must open the next block.
        head = remaining[0]
        rest = remaining[1:]
        for mask in range(1 << len(rest)):
            block = [head]
            tail = []
            for pos, value in enumerate(rest):
                if mask & (1 << pos):
                    block.append(value)
                else:
                    tail.append(value)
            block = tuple(block)
            yield from grow(prefix + [block], tuple(tail), k - 1)

    yield from grow([], items, k)


def _blocking_reasons(chart):
    """Reasons why this chart cannot fit even alone on one sheet, or []."""
    reasons = []
    if chart["main_height"] > PANEL_LIMIT_MM:
        reasons.append(
            f"合绘主图高度 {chart['main_height']} 毫米超过单面上限 "
            f"{PANEL_LIMIT_MM} 毫米（每面可用 {SIDE_CAPACITY_MM} 毫米，"
            f"本图还要留 {CHART_HEADER_MM} 毫米图号图例）"
        )
    for small in chart["smalls"]:
        if small["height_mm"] > PANEL_LIMIT_MM:
            name = small.get("name", small["series_id"])
            reasons.append(
                f"拆出小图「{name}」高度 "
                f"{small['height_mm']} 毫米超过单面上限 {PANEL_LIMIT_MM} 毫米"
            )
    if reasons:
        return reasons
    if assign_sheet(_chart_panels(chart)) is None:
        small_total = sum(s["height_mm"] for s in chart["smalls"])
        reasons.append(
            f"主图 {chart['main_height']} 毫米与 {len(chart['smalls'])} 幅"
            f"小图（合计 {small_total} 毫米）即使分到两面也排不下：每面可用 "
            f"{SIDE_CAPACITY_MM} 毫米，且本图在每一面都要留 "
            f"{CHART_HEADER_MM} 毫米图号图例"
        )
    return reasons


def _side_payload(panels):
    chart_ids = sorted({p["chart_id"] for p in panels})
    panel_mm = sum(p["height_mm"] for p in panels)
    header_mm = CHART_HEADER_MM * len(chart_ids)
    return {
        "items": [dict(p) for p in panels],
        "chart_ids": chart_ids,
        "panel_mm": panel_mm,
        "header_mm": header_mm,
        "used_mm": panel_mm + header_mm,
    }


def plan_imposition(charts):
    """Compute the minimum-sheet duplex arrangement.

    ``charts`` is a list of dictionaries::

        {"id": int, "name": str, "main_height": int,
         "smalls": [{"series_id": int, "name": str,
                     "height_mm": int}, ...]}

    Heights must be positive integers. Returns one of::

        {"ok": True, "sheet_count": k, "sheets": [sheet, ...], "blocked": []}
        {"ok": False, "sheet_count": 0, "sheets": [], "blocked": [
            {"chart_id", "chart_name", "reasons": [str, ...]}, ...]}

    Each sheet is ``{"sheet_no", "front": side, "back": side}`` where a side
    payload lists panels in render order plus the chart ids it carries (and
    therefore the number of 24 mm header bands it owes).
    """
    charts = sorted(charts, key=lambda c: c["id"])
    for chart in charts:
        if not isinstance(chart["main_height"], int) or chart["main_height"] <= 0:
            raise ValueError("图高必须是正整数毫米")
        for small in chart["smalls"]:
            if (not isinstance(small["height_mm"], int)
                    or small["height_mm"] <= 0):
                raise ValueError("图高必须是正整数毫米")

    blocked = []
    for chart in charts:
        reasons = _blocking_reasons(chart)
        if reasons:
            blocked.append({
                "chart_id": chart["id"],
                "chart_name": chart["name"],
                "reasons": reasons,
            })
    if blocked:
        return {
            "ok": False, "sheet_count": 0, "sheets": [],
            "blocked": blocked,
        }

    ids = [chart["id"] for chart in charts]
    by_id = {chart["id"]: chart for chart in charts}
    for sheet_count in range(1, len(ids) + 1):
        for groups in _partitions(ids, sheet_count):
            sheets = []
            for group in groups:
                panels = []
                for cid in group:
                    panels.extend(_chart_panels(by_id[cid]))
                assignment = assign_sheet(panels)
                if assignment is None:
                    break
                front_panels, back_panels = assignment
                sheets.append({
                    "front": _side_payload(front_panels),
                    "back": _side_payload(back_panels),
                })
            else:
                for number, sheet in enumerate(sheets, start=1):
                    sheet["sheet_no"] = number
                return {
                    "ok": True, "sheet_count": sheet_count,
                    "sheets": sheets, "blocked": [],
                }

    # Unreachable: the solo check above guarantees every chart fits alone.
    raise RuntimeError("imposition search exhausted without a plan")

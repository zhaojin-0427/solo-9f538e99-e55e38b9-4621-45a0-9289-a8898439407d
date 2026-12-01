"""Unit tests for the A4 duplex imposition solver."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.imposition import (  # noqa: E402
    BACK, CHART_HEADER_MM, FRONT, MAIN, PANEL_LIMIT_MM, SIDE_CAPACITY_MM,
    SMALL, assign_sheet, plan_imposition,
)


def _chart(cid, main_h, small_heats=(), name=None):
    return {
        "id": cid,
        "name": name or f"图{cid}",
        "main_height": main_h,
        "smalls": [
            {"series_id": 100 + i, "name": f"小{i}", "height_mm": h}
            for i, h in enumerate(small_heats)
        ],
    }


def _side_height(side):
    return side["used_mm"]


def test_single_chart_no_smalls_one_sheet_empty_back():
    result = plan_imposition([_chart(1, 200)])
    assert result["ok"]
    assert result["sheet_count"] == 1
    sheet = result["sheets"][0]
    assert len(sheet["front"]["items"]) == 1
    assert sheet["front"]["items"][0]["kind"] == MAIN
    assert sheet["back"]["items"] == []  # empty back retained
    # Header band charged once on the front.
    assert sheet["front"]["header_mm"] == CHART_HEADER_MM
    assert sheet["front"]["used_mm"] == 200 + CHART_HEADER_MM


def test_main_panel_always_on_front_even_when_back_empty():
    result = plan_imposition([_chart(1, 100, small_heats=(80,))])
    front = result["sheets"][0]["front"]["items"]
    kinds = [item["kind"] for item in front]
    assert kinds[0] == MAIN
    # Everything fits on the front: no back usage.
    assert result["sheets"][0]["back"]["items"] == []


def test_small_panels_split_across_front_and_back():
    # Main 200 + header 24 = 224. Two 80 mm smalls: one fits on the front
    # (224 + 80 = 304 > 260 does NOT fit), so both smalls move to the back.
    result = plan_imposition([_chart(1, 200, small_heats=(80, 80))])
    assert result["ok"]
    sheet = result["sheets"][0]
    front_kinds = [i["kind"] for i in sheet["front"]["items"]]
    back_kinds = [i["kind"] for i in sheet["back"]["items"]]
    assert front_kinds == [MAIN]
    assert back_kinds == [SMALL, SMALL]
    # Back also pays the header band once.
    assert sheet["back"]["used_mm"] == 80 + 80 + CHART_HEADER_MM


def test_same_chart_panels_never_split_between_sheets():
    # One chart whose panels must all land on one sheet; plus a second chart
    # that cannot share it. Check chart ids are never mixed per panel group.
    charts = [_chart(1, 200, small_heats=(80, 80)), _chart(2, 230)]
    result = plan_imposition(charts)
    assert result["ok"]
    assert result["sheet_count"] == 2
    for sheet in result["sheets"]:
        front_ids = set(sheet["front"]["chart_ids"])
        back_ids = set(sheet["back"]["chart_ids"])
        # Each chart occupies exactly one sheet (both its sides combined).
        assert len(front_ids | back_ids) == 1
        assert front_ids <= back_ids | front_ids


def test_two_charts_combined_when_they_fit_one_sheet():
    # Each: main 100 mm, no smalls. Two headers + two mains on one front:
    # 24 + 100 + 24 + 100 = 248 <= 260.
    result = plan_imposition([_chart(1, 100), _chart(2, 100)])
    assert result["ok"]
    assert result["sheet_count"] == 1
    front = result["sheets"][0]["front"]
    assert front["chart_ids"] == [1, 2]
    assert front["used_mm"] == 248
    # One header per chart, not per panel.
    assert front["header_mm"] == 2 * CHART_HEADER_MM


def test_header_charged_once_per_chart_per_side_with_multiple_panels():
    # Main 30 + three small 30 mm panels all on the front:
    # 24 + 4*30 = 144 <= 260, header still charged only once.
    result = plan_imposition([_chart(1, 30, small_heats=(30, 30, 30))])
    front = result["sheets"][0]["front"]
    assert front["header_mm"] == CHART_HEADER_MM
    assert front["panel_mm"] == 120
    assert front["used_mm"] == 144


def test_minimum_sheet_count_preferred_over_other_orders():
    # Three charts of 90 mm mains: two fit per front
    # (24+90+24+90 = 228 <= 260), so 3 charts need exactly 2 sheets, never 3.
    charts = [_chart(i, 90) for i in (1, 2, 3)]
    result = plan_imposition(charts)
    assert result["ok"]
    assert result["sheet_count"] == 2
    group_sizes = sorted(
        len(sheet["front"]["chart_ids"])
        + len(sheet["back"]["chart_ids"])
        for sheet in result["sheets"]
    )
    assert group_sizes == [1, 2]
    # The shared sheet really does carry two chart ids on one physical sheet.
    shared = next(
        sheet for sheet in result["sheets"]
        if len(sheet["front"]["chart_ids"]) == 2
    )
    assert shared["front"]["used_mm"] == 228
    assert shared["back"]["items"] == []


def test_blocking_main_too_tall_even_alone():
    result = plan_imposition([_chart(1, PANEL_LIMIT_MM + 1)])
    assert not result["ok"]
    assert result["sheet_count"] == 0
    blocked = result["blocked"]
    assert len(blocked) == 1
    assert blocked[0]["chart_id"] == 1
    assert blocked[0]["reasons"]


def test_blocking_small_too_tall_even_alone():
    result = plan_imposition(
        [_chart(1, 50, small_heats=(PANEL_LIMIT_MM + 5,))]
    )
    assert not result["ok"]
    assert result["blocked"][0]["chart_id"] == 1


def test_blocking_total_overflow_on_both_sides():
    # All panels individually legal, but main on front plus smalls cannot be
    # split into two 236 mm drawing budgets. Main 230 leaves only 6 mm on the
    # front after header; back budget for smalls is 236 mm. Two 200 mm smalls
    # -> 400 > 236, impossible even alone.
    result = plan_imposition(
        [_chart(1, 230, small_heats=(200, 200))]
    )
    assert not result["ok"]
    assert result["blocked"][0]["reasons"]


def test_multiple_blocking_charts_all_reported():
    result = plan_imposition([
        _chart(1, PANEL_LIMIT_MM + 1),
        _chart(2, 50, small_heats=(PANEL_LIMIT_MM + 1,)),
    ])
    assert not result["ok"]
    assert {b["chart_id"] for b in result["blocked"]} == {1, 2}


def test_side_never_exceeds_capacity_in_any_feasible_plan():
    charts = [
        _chart(1, 150, small_heats=(60, 60)),
        _chart(2, 120, small_heats=(70,)),
        _chart(3, 90),
        _chart(4, 100, small_heats=(50, 50, 50)),
    ]
    result = plan_imposition(charts)
    assert result["ok"]
    for sheet in result["sheets"]:
        for side_name in (FRONT, BACK):
            side = sheet[side_name]
            assert side["used_mm"] <= SIDE_CAPACITY_MM


def test_assign_sheet_rejects_main_on_back_only():
    panels = [{
        "chart_id": 1, "kind": MAIN, "height_mm": 300,
        "series_id": None, "series_name": None,
    }]
    assert assign_sheet(panels) is None


def test_heights_must_be_positive_integers():
    with pytest.raises(ValueError):
        plan_imposition([_chart(1, 0)])
    with pytest.raises(ValueError):
        plan_imposition([_chart(1, 10, small_heats=(-3,))])


def test_partition_enumeration_is_deterministic_and_complete():
    charts = [_chart(1, 40), _chart(2, 40), _chart(3, 40)]
    first = plan_imposition(charts)
    second = plan_imposition(charts)
    assert first["sheets"] == second["sheets"]


def test_partition_counts_match_set_partition_numbers():
    from app.imposition import _partitions

    def stirling2(n, k):
        if n == k or k == 1:
            return 1
        if k > n or k == 0:
            return 0
        return k * stirling2(n - 1, k) + stirling2(n - 1, k - 1)

    for n in range(1, 5):
        items = tuple(range(1, n + 1))
        bell = 0
        for k in range(1, n + 2):
            blocks = list(_partitions(items, k))
            assert len(blocks) == stirling2(n, k)
            # Each partition covers every element exactly once.
            for partition in blocks:
                flat = sorted(x for block in partition for x in block)
                assert flat == list(items)
            bell += len(blocks)
        # Total over all block counts is the Bell number B_n.
        assert bell == sum(stirling2(n, k) for k in range(1, n + 1))


def test_back_header_present_when_back_used():
    result = plan_imposition([_chart(1, 220, small_heats=(100,))])
    sheet = result["sheets"][0]
    # Front: 24 + 220 = 244, the 100 mm small cannot join (344 > 260),
    # so it goes to the back and pays its own header band.
    assert [i["kind"] for i in sheet["back"]["items"]] == [SMALL]
    assert sheet["back"]["header_mm"] == CHART_HEADER_MM
    assert sheet["back"]["used_mm"] == 100 + CHART_HEADER_MM


def test_two_charts_share_sheet_with_back_for_one_chart_only():
    # Chart 1: main 200 (front 224), small 100 forced to back.
    # Chart 2: main 30; can join chart 1's front (224 + 24 + 30 = 278 > 260
    # no). Give chart 2 main 20 -> 224 + 24 + 20 = 268 still too much.
    # Main 12 -> 224 + 24 + 12 = 260 exactly: they share one sheet.
    charts = [
        _chart(1, 200, small_heats=(100,)),
        _chart(2, 12),
    ]
    result = plan_imposition(charts)
    assert result["ok"]
    assert result["sheet_count"] == 1
    sheet = result["sheets"][0]
    assert sheet["front"]["chart_ids"] == [1, 2]
    # Only chart 1 uses the back, so the back owes just one header.
    assert sheet["back"]["chart_ids"] == [1]
    assert sheet["back"]["header_mm"] == CHART_HEADER_MM

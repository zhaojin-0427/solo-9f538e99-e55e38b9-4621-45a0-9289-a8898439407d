"""End-to-end tests for the A4 handout imposition and print pages."""

import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app import db  # noqa: E402
from app.imposition import CHART_HEADER_MM, SIDE_CAPACITY_MM  # noqa: E402


@pytest.fixture()
def app():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    application = create_app(database_path=tmp.name)
    application.config.update(TESTING=True)
    yield application
    os.unlink(tmp.name)


@pytest.fixture()
def client(app):
    return app.test_client()


def _create(client, n_points=5):
    resp = client.post("/manuscripts/new", data={
        "name": "打印讲义", "n_points": str(n_points),
    }, follow_redirects=True)
    assert resp.status_code == 200
    return 1


def _series(client, ms_id, names):
    for name in names:
        client.post(f"/manuscripts/{ms_id}/series", data={"name": name},
                    follow_redirects=True)


def _chart(client, ms_id, name):
    client.post(f"/manuscripts/{ms_id}/charts", data={"name": name},
                follow_redirects=True)


def _save(client, chart_id, data):
    return client.post(f"/charts/{chart_id}", data=data, follow_redirects=True)


def _proof(client, ms_id):
    return client.post(f"/manuscripts/{ms_id}/proof", follow_redirects=True)


def _approve(client, chart_id):
    return client.post(f"/charts/{chart_id}/approve", follow_redirects=True)


def _plan(client, ms_id, data):
    return client.post(
        f"/manuscripts/{ms_id}/print-plan", data=data, follow_redirects=True
    )


def _setup_two_signed_charts(client, ms_id):
    """Two non-conflicting charts, both signed off with no extractions."""
    _series(client, ms_id, ["甲", "乙"])
    _chart(client, ms_id, "图1")
    _chart(client, ms_id, "图2")
    _save(client, 1, {"y_1": "0 1 2 3 4", "y_2": "9 8 7 6 5"})
    _save(client, 2, {"y_1": "1 1 1 1 1", "y_2": "4 4 4 4 4"})
    _proof(client, ms_id)
    _approve(client, 1)
    _approve(client, 2)


def test_print_plan_combines_two_charts_on_one_sheet(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)

    resp = _plan(client, ms_id, {
        "select_1": "on", "select_2": "on",
        "h_main_1": "100", "h_main_2": "100",
    })
    body = resp.get_data(as_text=True)
    assert "排版完成" in body and "1 张 A4" in body

    with db.get_conn(app.db_path()) as conn:
        plan = db.get_print_plan(conn, ms_id)
    assert plan["ok"] is True
    assert plan["sheet_count"] == 1
    front = plan["sheets"][0]["front"]
    assert front["chart_ids"] == [1, 2]
    assert front["header_mm"] == 2 * CHART_HEADER_MM
    assert front["used_mm"] == 100 + 100 + 2 * CHART_HEADER_MM
    assert front["used_mm"] <= SIDE_CAPACITY_MM
    # Empty back is retained.
    assert plan["sheets"][0]["back"]["items"] == []


def test_print_preview_lists_front_and_back_and_keeps_empty_back(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)
    _plan(client, ms_id, {
        "select_1": "on", "select_2": "on",
        "h_main_1": "200", "h_main_2": "200",
    })
    with db.get_conn(app.db_path()) as conn:
        plan = db.get_print_plan(conn, ms_id)
    # 200+24 twice cannot share a front -> two sheets, each with an empty back.
    assert plan["sheet_count"] == 2
    resp = client.get(f"/manuscripts/{ms_id}/print")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "第 1 张 · 正面" in body and "第 2 张 · 背面" in body
    assert "空背面随张保留" in body
    assert 'width="174mm" height="200mm"' in body
    assert "window.print()" in body


def test_blocking_chart_stops_printing_and_names_the_chart(app, client):
    """A legal-but-too-tall panel is marked as blocking, not silently rejected.

    Main 240 mm is a valid integer <= 260 mm, but once the mandatory 24 mm
    header band is added the side needs 264 mm, so the chart cannot fit even
    on a sheet of its own: the solver names the chart and printing stops.
    """
    ms_id = _create(client, n_points=5)
    _series(client, ms_id, ["甲", "乙"])
    _chart(client, ms_id, "图1")
    _save(client, 1, {"y_1": "0 1 2 3 4", "y_2": "9 8 7 6 5"})
    _proof(client, ms_id)
    _approve(client, 1)

    resp = _plan(client, ms_id, {"select_1": "on", "h_main_1": "240"})
    body = resp.get_data(as_text=True)
    assert "已停印" in body and "图1" in body
    with db.get_conn(app.db_path()) as conn:
        plan = db.get_print_plan(conn, ms_id)
    assert plan["ok"] is False
    assert plan["blocked"][0]["chart_id"] == 1
    assert plan["sheet_count"] == 0
    # The print page refuses to open while a plan is blocking.
    resp = client.get(f"/manuscripts/{ms_id}/print", follow_redirects=True)
    assert "排不下" in resp.get_data(as_text=True)
    # Lowering the height clears the blocking state and printing resumes.
    resp = _plan(client, ms_id, {"select_1": "on", "h_main_1": "200"})
    assert "排版完成" in resp.get_data(as_text=True)
    resp = client.get(f"/manuscripts/{ms_id}/print")
    assert resp.status_code == 200


def test_blocking_aggregate_overflow_between_two_sides(app, client):
    """Two extracted small panels overflow the back even though each fits."""
    ms_id = _create(client, n_points=3)
    _series(client, ms_id, ["甲", "乙", "丙", "丁"])
    _chart(client, ms_id, "图1")
    # Two disjoint coincident pairs force both 甲 and 丙 to be extracted.
    _save(client, 1, {
        "y_1": "1 2 3", "y_2": "1 2 9",
        "y_3": "4 5 6", "y_4": "4 5 0",
    })
    _proof(client, ms_id)
    with db.get_conn(app.db_path()) as conn:
        extracted = db.current_proof(conn, ms_id)["extracted"]
    assert len(extracted) == 2
    _approve(client, 1)
    s1, s2 = extracted

    # Main 230 + header 24 = 254 leaves 6 mm on the front; both 130 mm small
    # panels must share the back: 24 + 130 + 130 = 284 > 260, impossible.
    resp = _plan(client, ms_id, {
        "select_1": "on", "h_main_1": "230",
        f"h_small_1_{s1}": "130", f"h_small_1_{s2}": "130",
    })
    body = resp.get_data(as_text=True)
    assert "已停印" in body and "图1" in body
    with db.get_conn(app.db_path()) as conn:
        plan = db.get_print_plan(conn, ms_id)
    assert plan["ok"] is False
    assert plan["blocked"][0]["chart_id"] == 1
    # Smaller small panels (24 + 100 + 100 = 224) make it printable.
    resp = _plan(client, ms_id, {
        "select_1": "on", "h_main_1": "230",
        f"h_small_1_{s1}": "100", f"h_small_1_{s2}": "100",
    })
    assert "排版完成" in resp.get_data(as_text=True)


def test_unsigned_chart_cannot_be_selected_for_print(app, client):
    ms_id = _create(client)
    _series(client, ms_id, ["甲", "乙"])
    _chart(client, ms_id, "图1")
    _save(client, 1, {"y_1": "0 1 2 3 4", "y_2": "9 8 7 6 5"})
    _proof(client, ms_id)
    # No sign-off.
    resp = _plan(client, ms_id, {"select_1": "on", "h_main_1": "100"})
    assert "只有已签样的图才能印" in resp.get_data(as_text=True)
    with db.get_conn(app.db_path()) as conn:
        assert db.get_print_plan(conn, ms_id) is None


def test_height_validation_rejects_non_integer_and_side_overflow(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)
    resp = _plan(client, ms_id, {"select_1": "on", "h_main_1": "abc"})
    assert "整数毫米" in resp.get_data(as_text=True)
    # Above the full side capacity is not even a legal input.
    resp = _plan(client, ms_id, {
        "select_1": "on", "h_main_1": str(SIDE_CAPACITY_MM + 1),
    })
    assert f"1–{SIDE_CAPACITY_MM}" in resp.get_data(as_text=True)
    with db.get_conn(app.db_path()) as conn:
        assert db.get_print_plan(conn, ms_id) is None


def test_at_least_one_chart_must_be_ticked(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)
    resp = _plan(client, ms_id, {"h_main_1": "100"})
    assert "至少勾选一张" in resp.get_data(as_text=True)


def test_extracted_small_panels_render_and_split_sides(app, client):
    ms_id = _create(client, n_points=5)
    _series(client, ms_id, ["甲", "乙", "丙", "丁"])
    _chart(client, ms_id, "图1")
    # K4 touch graph -> exactly one series extracted.
    _save(client, 1, {
        "y_1": "1 3 2 4 5", "y_2": "5 4 2 3 1",
        "y_3": "2 5 2 1 4", "y_4": "4 2 2 5 3",
    })
    _proof(client, ms_id)
    with db.get_conn(app.db_path()) as conn:
        proof = db.current_proof(conn, ms_id)
        extracted = proof["extracted"]
    assert len(extracted) == 1
    _approve(client, 1)
    small_sid = extracted[0]

    # Tall main forces the small panel onto the back.
    resp = _plan(client, ms_id, {
        "select_1": "on", "h_main_1": "220",
        f"h_small_1_{small_sid}": "100",
    })
    assert "排版完成" in resp.get_data(as_text=True)
    with db.get_conn(app.db_path()) as conn:
        plan = db.get_print_plan(conn, ms_id)
    sheet = plan["sheets"][0]
    assert [i["kind"] for i in sheet["front"]["items"]] == ["main"]
    assert [i["kind"] for i in sheet["back"]["items"]] == ["small"]
    assert sheet["back"]["used_mm"] == 100 + CHART_HEADER_MM

    resp = client.get(f"/manuscripts/{ms_id}/print")
    body = resp.get_data(as_text=True)
    assert 'height="100mm"' in body and 'height="220mm"' in body
    # Legend bands exist on both sides (one per side).
    assert body.count("图号：图1") == 2


def test_plan_goes_stale_after_a_new_proof(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)
    _plan(client, ms_id, {
        "select_1": "on", "h_main_1": "100",
    })
    # Re-proof changes the current proof id (data unchanged, new proof row).
    _save(client, 2, {"y_1": "2 2 2 2 2", "y_2": "5 5 5 5 5"})
    _proof(client, ms_id)
    resp = client.get(f"/manuscripts/{ms_id}")
    assert "重新排版后再打印" in resp.get_data(as_text=True)
    with db.get_conn(app.db_path()) as conn:
        plan = db.get_print_plan(conn, ms_id)
        # The stored plan still points at the older proof.
        assert plan["proof_id"] != db.current_proof(conn, ms_id)["id"]
    # Print page blocks until re-planned.
    resp = client.get(f"/manuscripts/{ms_id}/print", follow_redirects=True)
    assert "重新排版" in resp.get_data(as_text=True)


def test_replanning_after_stale_state_restores_printing(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)
    _plan(client, ms_id, {"select_1": "on", "h_main_1": "100"})
    _proof(client, ms_id)  # new proof -> stale
    resp = _plan(client, ms_id, {"select_1": "on", "h_main_1": "110"})
    assert "排版完成" in resp.get_data(as_text=True)
    resp = client.get(f"/manuscripts/{ms_id}/print")
    assert resp.status_code == 200
    assert 'height="110mm"' in resp.get_data(as_text=True)


def test_print_without_plan_redirects_to_manuscript(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)
    resp = client.get(f"/manuscripts/{ms_id}/print", follow_redirects=True)
    assert "还没有排过版" in resp.get_data(as_text=True)


def test_manuscript_page_shows_print_section_for_signed_charts(app, client):
    ms_id = _create(client)
    _setup_two_signed_charts(client, ms_id)
    resp = client.get(f"/manuscripts/{ms_id}")
    body = resp.get_data(as_text=True)
    assert "讲义排版" in body and "h_main_1" in body
    # Signed chart checkbox enabled; labels mention the 260 mm capacity.
    assert str(SIDE_CAPACITY_MM) in body

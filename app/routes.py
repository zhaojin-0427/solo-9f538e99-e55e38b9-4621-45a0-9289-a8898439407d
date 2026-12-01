"""HTTP routes for the black-and-white proof-sheet app."""

from __future__ import annotations

import json

from flask import (
    Blueprint, abort, flash, redirect, render_template, request, url_for,
)

from . import db
from .imposition import (
    CHART_HEADER_MM, MAIN, PANEL_LIMIT_MM, SIDE_CAPACITY_MM, plan_imposition,
)
from .render import (
    MARKERS, render_chart_svg, render_print_legend_svg,
    render_print_panel_svg, split_chart_rows,
)
from .solver import LINE_STYLES, solve

bp = Blueprint("main", __name__)


# ---------------------------------------------------------------- helpers

def _parse_int_list(raw, n_points, label):
    tokens = [t.strip() for t in raw.replace(",", " ").split()]
    if len(tokens) != n_points:
        raise ValueError(f"{label}：需要 {n_points} 个整数纵值，实际 {len(tokens)} 个")
    values = []
    for tok in tokens:
        try:
            values.append(int(tok))
        except ValueError:
            raise ValueError(f"{label}：纵值必须是整数（发现 “{tok}”）")
    return values


def _read_chart_form(form, series, n_points):
    """Return {series_id: [int]} for the rows present in the chart form."""
    values_by_series = {}
    for s in series:
        raw = form.get(f"y_{s['id']}", "")
        if not raw.strip():
            continue
        values_by_series[s["id"]] = _parse_int_list(
            raw, n_points, f"系列「{s['name']}」"
        )
    if not values_by_series:
        raise ValueError("图中至少要录入一个系列的纵值")
    return values_by_series


def _load_manuscript_or_404(conn, manuscript_id):
    manuscript = db.get_manuscript(conn, manuscript_id)
    if manuscript is None:
        abort(404)
    return manuscript


def _run_proof(conn, manuscript):
    """Run the solver against current chart data, honouring freezes.

    On success the new proof becomes the current proof. On failure the
    previous current proof (if any) is retained and the conflict is logged.
    Returns (result_dict, conflict_payload_or_None).
    """
    manuscript_id = manuscript["id"]
    charts = db.manuscript_chart_values(conn, manuscript_id)
    if not charts:
        raise ValueError("请至少录入一张图后再校样")
    series = db.list_series(conn, manuscript_id)
    series_ids = [s["id"] for s in series]
    frozen = db.freeze_map(conn, manuscript_id)

    result = solve(charts, series_ids, frozen)
    if not result["ok"]:
        series_names = {s["id"]: s["name"] for s in series}
        chart_names = {c["id"]: c["name"]
                       for c in db.list_charts(conn, manuscript_id)}
        conflict = {
            "conflicts": _annotate(result["conflicts"], series_names,
                                   chart_names),
            "kept_current_proof_id": (
                db.current_proof(conn, manuscript_id) or {}
            ).get("id"),
        }
        db.save_conflict(conn, manuscript_id, conflict)
        return None, conflict

    markers = {sid: MARKERS[i % len(MARKERS)]
               for i, sid in enumerate(sorted(series_ids))}
    payload = {
        "styles": {str(sid): style for sid, style in result["styles"].items()},
        "extracted_styles": {
            str(sid): style
            for sid, style in result["extracted_styles"].items()
        },
        "extracted": result["extracted"],
        "markers": {str(sid): m for sid, m in markers.items()},
        "line_styles": list(LINE_STYLES),
    }
    proof_id = db.save_proof(conn, manuscript_id, payload)
    payload["id"] = proof_id
    return payload, None


def _annotate(conflicts, series_names, chart_names):
    out = []
    for c in conflicts:
        item = dict(c)
        item["series_names"] = [series_names.get(sid, f"#{sid}")
                                for sid in c["series"]]
        item["chart_names"] = [chart_names.get(cid, f"#{cid}")
                               for cid in c["chart_ids"]]
        if "edges" in item:
            for edge in item["edges"]:
                edge["series_names"] = [
                    series_names.get(sid, f"#{sid}") for sid in edge["series"]
                ]
                edge["chart_names"] = [
                    chart_names.get(cid, f"#{cid}")
                    for cid in edge["chart_ids"]
                ]
        out.append(item)
    return out


# ---------------------------------------------------------------- pages

@bp.route("/")
def index():
    with db.get_conn() as conn:
        return render_template("index.html",
                               manuscripts=db.list_manuscripts(conn))


@bp.route("/manuscripts/new", methods=["POST"])
def create_manuscript():
    name = request.form.get("name", "").strip() or "未命名讲义"
    try:
        n_points = int(request.form.get("n_points", ""))
    except (TypeError, ValueError):
        flash("横坐标点数必须是整数", "error")
        return redirect(url_for(".index"), code=303)
    if not db.MIN_POINTS <= n_points <= db.MAX_POINTS:
        flash(f"等距横坐标点数须在 {db.MIN_POINTS}–{db.MAX_POINTS} 之间", "error")
        return redirect(url_for(".index"), code=303)
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO manuscript (name, n_points) VALUES (?, ?)",
            (name, n_points),
        )
        manuscript_id = cur.lastrowid
    flash("已创建稿件，请录入系列和图", "ok")
    return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)


@bp.route("/manuscripts/<int:manuscript_id>")
def manuscript(manuscript_id):
    with db.get_conn() as conn:
        m = _load_manuscript_or_404(conn, manuscript_id)
        series = db.list_series(conn, manuscript_id)
        charts = db.list_charts(conn, manuscript_id)
        if len(series) > db.MAX_SERIES or len(charts) > db.MAX_CHARTS:
            abort(500)
        chart_rows_map = {}
        for chart in charts:
            rows = []
            for row in db.chart_rows(conn, chart["id"]):
                row_obj = dict(row)
                row_obj["y_values"] = json.loads(row_obj["y_values"])
                rows.append(row_obj)
            chart_rows_map[chart["id"]] = rows
        proof = db.current_proof(conn, manuscript_id)
        frozen = db.freeze_map(conn, manuscript_id)
        approved = set(db.approved_chart_ids(conn, manuscript_id))
        conflict = db.latest_conflict(conn, manuscript_id)
        proof_stale = False
        if proof is not None:
            covered = {int(k) for k in proof["styles"]} | set(
                proof["extracted"]
            )
            proof_stale = any(s["id"] not in covered for s in series)

        svgs = {}
        if proof:
            for chart in charts:
                svgs[chart["id"]] = render_chart_svg(
                    chart["name"], chart_rows_map[chart["id"]], proof,
                    m["n_points"]
                )
        print_ctx = _load_print_context(conn, manuscript_id)
        return render_template(
            "manuscript.html",
            m=m, series=series, charts=charts,
            chart_rows_map=chart_rows_map,
            proof=proof, frozen=frozen, approved=approved,
            conflict=conflict, svgs=svgs, proof_stale=proof_stale,
            max_charts=db.MAX_CHARTS, max_series=db.MAX_SERIES,
            line_styles=LINE_STYLES,
            print_plan=print_ctx["plan"], plan_stale=print_ctx["plan_stale"],
            print_infos=print_ctx["chart_infos"],
            side_capacity=SIDE_CAPACITY_MM, header_mm=CHART_HEADER_MM,
            panel_limit=PANEL_LIMIT_MM,
        )


@bp.route("/manuscripts/<int:manuscript_id>/series", methods=["POST"])
def add_series(manuscript_id):
    with db.get_conn() as conn:
        _load_manuscript_or_404(conn, manuscript_id)
        if len(db.list_series(conn, manuscript_id)) >= db.MAX_SERIES:
            flash(f"每份稿件最多 {db.MAX_SERIES} 个系列", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        name = request.form.get("name", "").strip()
        if not name:
            flash("系列名称不能为空", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        try:
            conn.execute(
                "INSERT INTO series (manuscript_id, name) VALUES (?, ?)",
                (manuscript_id, name),
            )
        except Exception:
            flash(f"系列「{name}」已存在", "error")
        else:
            flash(f"已添加系列「{name}」", "ok")
    return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)


@bp.route("/charts/<int:chart_id>", methods=["POST"])
def update_chart(chart_id):
    with db.get_conn() as conn:
        chart = db.get_chart(conn, chart_id)
        if chart is None:
            abort(404)
        manuscript_id = chart["manuscript_id"]
        if db.is_chart_approved(conn, chart_id):
            flash(f"图「{chart['name']}」已签样，线型与拆出状态已固定，不能再修改",
                  "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        manuscript = db.get_manuscript(conn, manuscript_id)
        series = db.list_series(conn, manuscript_id)
        try:
            values_by_series = _read_chart_form(
                request.form, series, manuscript["n_points"]
            )
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        conn.execute("DELETE FROM chart_series WHERE chart_id = ?", (chart_id,))
        for sid, values in values_by_series.items():
            conn.execute(
                "INSERT INTO chart_series (chart_id, series_id, y_values) "
                "VALUES (?, ?, ?)",
                (chart_id, sid, json.dumps(values)),
            )
        conn.execute(
            "UPDATE chart SET updated_at = datetime('now') WHERE id = ?",
            (chart_id,),
        )
        flash(f"图「{chart['name']}」已保存（未签样，可继续替换重校）", "ok")
    return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)


@bp.route("/manuscripts/<int:manuscript_id>/charts", methods=["POST"])
def add_chart(manuscript_id):
    with db.get_conn() as conn:
        _load_manuscript_or_404(conn, manuscript_id)
        if len(db.list_charts(conn, manuscript_id)) >= db.MAX_CHARTS:
            flash(f"每份稿件最多 {db.MAX_CHARTS} 张图", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        name = request.form.get("name", "").strip()
        if not name:
            flash("图名不能为空", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        try:
            conn.execute(
                "INSERT INTO chart (manuscript_id, name) VALUES (?, ?)",
                (manuscript_id, name),
            )
        except Exception:
            flash(f"图「{name}」已存在", "error")
        else:
            flash(f"已添加图「{name}」，请在下方录入纵值", "ok")
    return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)


@bp.route("/manuscripts/<int:manuscript_id>/proof", methods=["POST"])
def make_proof(manuscript_id):
    with db.get_conn() as conn:
        manuscript = _load_manuscript_or_404(conn, manuscript_id)
        try:
            proof, conflict = _run_proof(conn, manuscript)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        if conflict is None:
            extracted_names = [
                s["name"] for s in db.list_series(conn, manuscript_id)
                if s["id"] in set(proof["extracted"])
            ]
            if extracted_names:
                flash(
                    "校样完成，拆出系列（已保证全稿拆出数最少）："
                    + "、".join(extracted_names), "ok"
                )
            else:
                flash("校样完成：无需拆出系列，三种线型已全稿统一分配", "ok")
        else:
            if conflict.get("kept_current_proof_id"):
                flash("重新校样排不开，已保留上一次校样；冲突明细见下方", "error")
            else:
                flash("当前数据排不开，尚无可用校样；冲突明细见下方", "error")
    return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)


@bp.route("/charts/<int:chart_id>/approve", methods=["POST"])
def approve_chart(chart_id):
    with db.get_conn() as conn:
        chart = db.get_chart(conn, chart_id)
        if chart is None:
            abort(404)
        manuscript_id = chart["manuscript_id"]
        proof = db.current_proof(conn, manuscript_id)
        if proof is None:
            flash("还没有校样，无法签样", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        if db.is_chart_approved(conn, chart_id):
            flash("该图已签样", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        rows = db.chart_rows(conn, chart_id)
        if not rows:
            flash("空图不能签样", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        styles = {int(k): v for k, v in proof["styles"].items()}
        styles.update({int(k): v for k, v in proof["extracted_styles"].items()})
        extracted = set(proof["extracted"])
        db.write_freeze(conn, chart_id, proof["id"], styles, extracted)
        flash(f"图「{chart['name']}」已签样：系列线型与拆出状态从此固定", "ok")
    return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)


# ---------------------------------------------------------------- printing

def _parse_height(raw, label):
    """Validate raw form input.

    Input sanity reaches the full side height (260 mm); panels between
    PANEL_LIMIT_MM + 1 and the side height are legal integers but can never
    fit because a 24 mm header is always owed, so the solver marks such a
    chart as blocking instead of printing it.
    """
    try:
        height = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{label}：高度必须是整数毫米")
    if not 1 <= height <= SIDE_CAPACITY_MM:
        raise ValueError(
            f"{label}：高度须为 1–{SIDE_CAPACITY_MM} 毫米的整数"
            f"（每面可用 {SIDE_CAPACITY_MM} 毫米；超过 "
            f"{PANEL_LIMIT_MM} 毫米时连本图的 {CHART_HEADER_MM} "
            "毫米图号图例都放不下，将被判为排不下而停印）"
        )
    return height


def _chart_print_rows(conn, chart, proof):
    """Return (main_rows, small_rows) for a chart using the current proof."""
    rows = []
    for row in db.chart_rows(conn, chart["id"]):
        row_obj = dict(row)
        row_obj["y_values"] = json.loads(row_obj["y_values"])
        rows.append(row_obj)
    main, sides, _ = split_chart_rows(rows, proof)
    return rows, main, sides


def _load_print_context(conn, manuscript_id):
    """Shared data for the manuscript page and the print-sheet page."""
    manuscript = db.get_manuscript(conn, manuscript_id)
    if manuscript is None:
        abort(404)
    proof = db.current_proof(conn, manuscript_id)
    charts = db.list_charts(conn, manuscript_id)
    approved = set(db.approved_chart_ids(conn, manuscript_id))
    plan = db.get_print_plan(conn, manuscript_id)

    chart_infos = []
    for chart in charts:
        info = {"id": chart["id"], "name": chart["name"],
                "approved": chart["id"] in approved,
                "main_rows": [], "smalls": []}
        if proof is not None:
            rows, main, sides = _chart_print_rows(conn, chart, proof)
            info["main_rows"] = rows
            info["main"] = main
            info["sides"] = sides
            info["smalls"] = [
                {"series_id": sid,
                 "name": sides[sid][0]}
                for sid in sorted(sides)
            ]
        chart_infos.append(info)

    plan_stale = False
    if plan is not None and proof is not None:
        if plan.get("proof_id") != proof["id"]:
            plan_stale = True
        info_by_id = {info["id"]: info for info in chart_infos}
        for cid in plan.get("selected", []):
            info = info_by_id.get(cid)
            if info is None or not info["approved"]:
                plan_stale = True
                break
    return {
        "manuscript": manuscript, "proof": proof, "charts": charts,
        "approved": approved, "plan": plan, "plan_stale": plan_stale,
        "chart_infos": chart_infos,
    }


@bp.route("/manuscripts/<int:manuscript_id>/print-plan", methods=["POST"])
def save_print_plan(manuscript_id):
    with db.get_conn() as conn:
        _load_manuscript_or_404(conn, manuscript_id)
        proof = db.current_proof(conn, manuscript_id)
        if proof is None:
            flash("还没有校样，不能排版讲义", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        approved = set(db.approved_chart_ids(conn, manuscript_id))
        all_charts = {c["id"]: c
                      for c in db.list_charts(conn, manuscript_id)}
        try:
            selected = [
                cid for cid in sorted(all_charts)
                if request.form.get(f"select_{cid}") == "on"
            ]
            if not selected:
                raise ValueError("请至少勾选一张要印的图")
            unapproved = [all_charts[cid]["name"]
                          for cid in selected if cid not in approved]
            if unapproved:
                raise ValueError(
                    "只有已签样的图才能印，未签样：" + "、".join(unapproved)
                )
            imposition_input = []
            heights = {}
            for cid in selected:
                chart = all_charts[cid]
                _, main, sides = _chart_print_rows(conn, chart, proof)
                main_height = _parse_height(
                    request.form.get(f"h_main_{cid}", ""),
                    f"图「{chart['name']}」合绘主图",
                )
                smalls = []
                for sid in sorted(sides):
                    h = _parse_height(
                        request.form.get(f"h_small_{cid}_{sid}", ""),
                        f"图「{chart['name']}」拆出小图「{sides[sid][0]}」",
                    )
                    smalls.append({
                        "series_id": sid, "name": sides[sid][0],
                        "height_mm": h,
                    })
                heights[str(cid)] = {
                    "main": main_height,
                    "smalls": {str(s["series_id"]): s["height_mm"]
                               for s in smalls},
                }
                imposition_input.append({
                    "id": cid, "name": chart["name"],
                    "main_height": main_height, "smalls": smalls,
                })
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)

        result = plan_imposition(imposition_input)
        payload = {
            "ok": result["ok"],
            "selected": selected,
            "heights": heights,
            "sheet_count": result["sheet_count"],
            "sheets": result["sheets"],
            "blocked": result["blocked"],
            "proof_id": proof["id"],
            "side_capacity_mm": SIDE_CAPACITY_MM,
            "header_mm": CHART_HEADER_MM,
            "panel_limit_mm": PANEL_LIMIT_MM,
        }
        db.save_print_plan(conn, manuscript_id, proof["id"], payload)
        if result["ok"]:
            flash(
                f"排版完成：{len(selected)} 张图共用 {result['sheet_count']} "
                "张 A4 纸，可在下方预览并打印", "ok"
            )
        else:
            names = "、".join(b["chart_name"] for b in result["blocked"])
            flash(
                "以下图即使单用一张纸也排不下，已停印：" + names
                + "；请调低图高后重新排版", "error"
            )
    return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)


def _render_sheet_pages(conn, ctx):
    """Turn the stored plan into rendered side payloads for the templates."""
    plan = ctx["plan"]
    info_by_id = {info["id"]: info for info in ctx["chart_infos"]}
    chart_name = {c["id"]: c["name"] for c in ctx["charts"]}

    pages = []
    for sheet in plan["sheets"]:
        page = {"sheet_no": sheet["sheet_no"], "front": None, "back": None}
        for side_name in ("front", "back"):
            side = sheet[side_name]
            if not side["items"]:
                continue
            rendered_side = {
                "chart_ids": side["chart_ids"],
                "used_mm": side["used_mm"],
                "header_mm": side["header_mm"],
                "panel_mm": side["panel_mm"],
                "groups": [],
            }
            for cid in side["chart_ids"]:
                info = info_by_id[cid]
                main, sides = info["main"], info["sides"]
                # One legend per chart per side, showing exactly the series
                # that the panels of this side draw.
                side_series = [
                    item for item in side["items"] if item["chart_id"] == cid
                ]
                legend = []
                panel_svgs = []
                for item in side_series:
                    if item["kind"] == MAIN:
                        data = main
                        title = f"{chart_name[cid]} · 合绘主图"
                        for sid in sorted(main):
                            legend.append((main[sid][0], main[sid][1],
                                           main[sid][2]))
                    else:
                        sid = item["series_id"]
                        data = {sid: sides[sid]}
                        title = f"{chart_name[cid]} · 拆出小图：{sides[sid][0]}"
                        legend.append((sides[sid][0], sides[sid][1],
                                       sides[sid][2]))
                    panel_svgs.append(render_print_panel_svg(
                        data, item["height_mm"], title,
                    ))
                rendered_side["groups"].append({
                    "chart_id": cid,
                    "chart_name": chart_name[cid],
                    "legend_svg": render_print_legend_svg(
                        legend,
                        chart_label=f"图号：{chart_name[cid]}",
                    ),
                    "panel_svgs": panel_svgs,
                })
            page[side_name] = rendered_side
        pages.append(page)
    return pages


@bp.route("/manuscripts/<int:manuscript_id>/print")
def print_sheets(manuscript_id):
    with db.get_conn() as conn:
        ctx = _load_print_context(conn, manuscript_id)
        plan = ctx["plan"]
        if plan is None:
            flash("还没有排过版，请先在稿件页勾选图并填写图高", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        if not plan.get("ok"):
            flash("上次排版停印（有图排不下），请先在稿件页调整图高", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        if ctx["plan_stale"]:
            flash("排版之后校样或签样有变化，请回稿件页重新排版", "error")
            return redirect(url_for(".manuscript", manuscript_id=manuscript_id), code=303)
        pages = _render_sheet_pages(conn, ctx)
        return render_template(
            "print.html",
            m=ctx["manuscript"], pages=pages, plan=plan,
        )

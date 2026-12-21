"""Read-only views of the monthly Tainan 1999 open-data snapshots."""

import os
import re
from datetime import date

from fastapi import APIRouter, Depends, Query

from ops.core import Actor, current_actor, get_db, one, require, rows

router = APIRouter(prefix="/api")
CASE_NO = re.compile(r"A_TB_\d{4}_\d+", re.I)
MONTH = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])")
FACILITIES = {
    "street_lamp": "路灯故障",
    "signal": "交通信号灯故障",
    "transit_display": "公交动态显示屏故障",
}


def enabled():
    return os.environ.get("OPS_PUBLIC_DISPATCH") == "1"


def permitted(actor):
    return enabled() and actor.role == "admin"


def authorize(actor):
    require(enabled(), "本实例未启用公开派工台账。", 404)
    require(permitted(actor), "当前账号无权读取公开派工台账。")


def sources(db):
    return rows(
        db,
        """SELECT source_month AS period, source_month AS source_id, source_url, source_page,
        min_received_on,max_received_on,raw_rows,empty_rows,detail_rows,distinct_cases,sha256
        FROM tainan_sources ORDER BY source_month""",
    )


def conditions(spec):
    parts, params = [], {}
    for key, column in (
        ("period", "source_month"),
        ("district", "district"),
        ("facility", "facility"),
        ("category", "category"),
        ("case_no", "case_no"),
        ("item", "item"),
    ):
        if spec.get(key):
            parts.append(f"{column}=:{key}")
            params[key] = spec[key]
    if spec.get("from"):
        parts.append("received_on>=:start_on AND received_on<=:end_on")
        params.update(start_on=spec["from"], end_on=spec["to"])
    if spec.get("closure") in ("recorded", "missing"):
        parts.append(
            "closed_on IS " + ("NOT NULL" if spec["closure"] == "recorded" else "NULL")
        )
    if term := spec.get("q"):
        if CASE_NO.fullmatch(term):
            parts.append("case_no=:term")
            params["term"] = term.upper()
        else:
            parts.append(
                "(LOCATE(:term,item)>0 OR LOCATE(:term,case_no)>0 OR LOCATE(:term,agency)>0 "
                "OR LOCATE(:term,category)>0 OR LOCATE(:term,district)>0)"
            )
            params["term"] = term
    return (" AND ".join(parts) or "TRUE"), params


def case_page(db, spec, page, size):
    where, params = conditions(spec)
    totals = one(
        db,
        f"""SELECT COUNT(DISTINCT case_no) AS total,COUNT(*) AS dispatch_count
        FROM tainan_dispatches WHERE {where}""",
        **params,
    )
    total = totals["total"]
    page = max(1, min(page, (total + size - 1) // size))
    items = (
        rows(
            db,
            f"""SELECT case_no AS id,case_no,MIN(district) AS district,
        MIN(received_on) AS reported_date,COUNT(*) AS dispatch_count,COUNT(closed_on) AS closed_count
        FROM tainan_dispatches WHERE {where} GROUP BY case_no
        ORDER BY reported_date DESC,case_no ASC LIMIT :size OFFSET :skip""",
            **params,
            size=size,
            skip=(page - 1) * size,
        )
        if total
        else []
    )
    return dict(items=items, **totals, page=page, size=size)


@router.get("/workbench/lists/public_cases")
def ledger(
    q: str = Query("", max_length=120),
    district: str = Query("", max_length=48),
    category: str = Query("", max_length=120),
    period: str = "",
    facility: str = "",
    page: int = Query(1, ge=1),
    size: int = Query(25, ge=1, le=100),
    actor: Actor = Depends(current_actor),
    db=Depends(get_db),
):
    authorize(actor)
    require(not period or MONTH.fullmatch(period), "月份格式为 YYYY-MM。", 422)
    require(not facility or facility in FACILITIES, "无法识别设施类别。", 422)
    result = case_page(
        db,
        dict(
            q=q.strip(),
            category=category,
            district=district,
            period=period,
            facility=facility,
        ),
        page,
        size,
    )
    return dict(
        **result,
        states=[],
        coverage=sources(db),
        districts=[
            x["district"]
            for x in rows(
                db,
                """SELECT DISTINCT district
                    FROM tainan_dispatches WHERE district IS NOT NULL ORDER BY district""",
            )
        ],
        categories=[
            x["category"]
            for x in rows(
                db,
                """SELECT DISTINCT category
                    FROM tainan_dispatches WHERE category IS NOT NULL ORDER BY category""",
            )
        ],
    )


@router.get("/public-dispatch/cases/{case_no}")
def case_detail(
    case_no: str, actor: Actor = Depends(current_actor), db=Depends(get_db)
):
    authorize(actor)
    require(CASE_NO.fullmatch(case_no), "找不到这个公开案号。", 404)
    case_no = case_no.upper()
    details = rows(
        db,
        """SELECT source_month,source_row,case_no,agency,received_on,closed_on AS closed_date,
        category,item,district,source_district,facility FROM tainan_dispatches WHERE case_no=:case_no
        ORDER BY source_month,source_row""",
        case_no=case_no,
    )
    require(details, "找不到这个公开案号。", 404)
    periods = {r["source_month"] for r in details}
    return dict(
        id=case_no,
        case_no=case_no,
        district=min((r["district"] for r in details if r["district"]), default=None),
        reported_date=min(r["received_on"] for r in details),
        dispatch_count=len(details),
        closed_count=sum(r["closed_date"] is not None for r in details),
        dispatches=details,
        sources=[s for s in sources(db) if s["period"] in periods],
        allowed_actions=[],
    )


def coverage(spec, available):
    loaded = {row["period"] for row in available}
    if start := spec.get("from"):
        day = date.fromisoformat(start).replace(day=1)
        end = date.fromisoformat(spec["to"])
        wanted = set()
        while day <= end:
            wanted.add(day.strftime("%Y-%m"))
            day = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    elif spec.get("period"):
        wanted = {spec["period"]}
    else:
        wanted = loaded
    present = wanted & loaded
    status = (
        "uncovered" if not present else ("partial" if wanted - loaded else "covered")
    )
    return (
        status,
        [s for s in available if s["period"] in present],
        sorted(wanted - loaded),
    )

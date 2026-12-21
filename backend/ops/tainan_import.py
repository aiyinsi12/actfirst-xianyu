"""Load the pinned 2026 Tainan 1999 monthly CSVs into the public-data test database."""

import argparse
import csv
import hashlib
import io
import json
import os
import re
from datetime import date
from itertools import zip_longest
from pathlib import Path


MANIFEST = Path(__file__).with_name("tainan_2026.json")
DEFAULT_SNAPSHOTS = Path(__file__).resolve().parents[2] / "data" / "tainan" / "2026"
DISTRICTS = frozenset(
    "中西區 東區 南區 北區 安平區 安南區 永康區 歸仁區 新化區 左鎮區 玉井區 楠西區 南化區 "
    "仁德區 關廟區 龍崎區 官田區 麻豆區 佳里區 西港區 七股區 將軍區 學甲區 北門區 新營區 "
    "後壁區 白河區 東山區 六甲區 下營區 柳營區 鹽水區 善化區 大內區 山上區 新市區 安定區 不分區".split()
)
FACILITIES = {
    "9盞以下路燈故障": "street_lamp",
    "10盞以上路燈故障": "street_lamp",
    "號誌故障": "signal",
    "公車動態LED跑馬燈故障": "transit_display",
}
DISTRICT_ALIASES = {
    "東區東區": "東區", "北區北區": "北區", "南區南區": "南區",
    "於東區": "東區", "台南中西區": "中西區",
}
REQUIRED_COLUMNS = {"案件編號", "承辦機關", "建議日期", "除管日期", "案件類型", "案件事項", "區別"}
DETAIL_COLUMNS = (
    "source_month", "source_row", "case_no", "agency", "received_on", "closed_on",
    "category", "item", "district", "facility", "source_district",
)


def selected_months(spec, available):
    match = re.fullmatch(r"(\d{1,2})(?:-(\d{1,2}))?", spec)
    if not match:
        raise ValueError("请输入月份或月份范围，例如 10、8-10 或 1-10")
    first, last = int(match[1]), int(match[2] or match[1])
    if not 1 <= first <= last <= 12:
        raise ValueError("月份范围无效")
    months = [f"2026-{month:02}" for month in range(first, last + 1)]
    missing = set(months).difference(available)
    if missing:
        raise ValueError("快照未收录月份 " + ", ".join(sorted(missing)))
    return months


def source_date(value):
    if not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError("日期应为 YYYYMMDD")
    return date.fromisoformat(value)


def districts(label):
    if not label:
        return None, None
    if label in DISTRICTS:
        return label, label
    if label in DISTRICT_ALIASES:
        return DISTRICT_ALIASES[label], label
    # Two April rows append a road to an explicit district. Keep only that district.
    for district in DISTRICTS:
        if label.startswith(district) and "路" in label[len(district):]:
            return district, None
    raise ValueError("来源行政区字段出现未经核对的标签")


def read_month(directory, month, source):
    # Check the same bytes passed to the CSV reader, including the original UTF-8 BOM.
    content = (directory / f"{month}.csv").read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != source["sha256"] or len(content) != source["bytes"]:
        raise ValueError(f"{month} 文件长度或 SHA-256 与官方快照清单不一致")
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    if not REQUIRED_COLUMNS.issubset(reader.fieldnames or []):
        raise ValueError(f"{month} CSV 缺少业务列")

    details, empty_rows = [], 0
    for index, row in enumerate(reader, 1):
        if None in row or any(row.get(key) is None for key in REQUIRED_COLUMNS):
            raise ValueError(f"{month} 第 {index} 条 CSV 字段数异常")
        fields = {key: row[key].strip() for key in REQUIRED_COLUMNS}
        case_no = fields["案件編號"]
        if not case_no:
            if any(fields.values()):
                raise ValueError(f"{month} 第 {index} 条有业务内容却缺少案号")
            empty_rows += 1
            continue
        try:
            received = source_date(fields["建議日期"])
            closed = source_date(fields["除管日期"]) if fields["除管日期"] else None
            if received.isoformat()[:7] != month or (closed and closed < received):
                raise ValueError("受理日期超出月份或除管日期早于受理日期")
        except ValueError as error:
            raise ValueError(f"{month} 第 {index} 条日期异常") from error
        item = fields["案件事項"]
        district, public_label = districts(fields["區別"])
        details.append({
            "source_month": month, "source_row": index, "case_no": case_no,
            "agency": fields["承辦機關"], "received_on": received, "closed_on": closed,
            "category": fields["案件類型"], "item": item,
            "district": district, "facility": FACILITIES.get(item), "source_district": public_label,
        })
    if not details:
        raise ValueError(f"{month} 快照没有可追溯的派工明细")
    days = [row["received_on"] for row in details]
    summary = {
        "source_month": month, "sha256": digest, "source_url": source["source_url"],
        "source_page": source["source_page"], "min_received_on": min(days),
        "max_received_on": max(days), "raw_rows": len(details) + empty_rows,
        "empty_rows": empty_rows, "detail_rows": len(details),
        "distinct_cases": len({row["case_no"] for row in details}),
    }
    return summary, details


def import_months(snapshots):
    database = os.getenv("OPS_DATABASE", "")
    if not re.fullmatch(r"store_ops_tainan(?:_[a-z0-9]+)*", database):
        raise ValueError("公开派工导入需要单独的 store_ops_tainan 测试库")
    from sqlalchemy import text
    from ops.core import engine

    results = []
    detail_fields = ", ".join(DETAIL_COLUMNS)
    detail_params = ", ".join(":" + col for col in DETAIL_COLUMNS)
    insert_detail = text(f"INSERT INTO tainan_dispatches ({detail_fields}) VALUES ({detail_params})")
    with engine.begin() as connection:
        if connection.execute(text("SELECT DATABASE()")).scalar_one() != database:
            raise ValueError("连接的目标库与已选择的测试库不符")
        # All writers acquire month locks in calendar order. The selected range is one transaction.
        for summary, details in snapshots:
            month = summary["source_month"]
            cols = ", ".join(summary)
            params = ", ".join(":" + col for col in summary)
            connection.execute(text(
                f"INSERT INTO tainan_sources ({cols}, imported_at) VALUES ({params}, UTC_TIMESTAMP(6)) "
                "ON DUPLICATE KEY UPDATE source_month=tainan_sources.source_month"
            ), summary)
            prior = connection.execute(text(
                f"SELECT {cols} FROM tainan_sources WHERE source_month=:month FOR UPDATE"
            ), {"month": month}).one()
            if tuple(prior) == tuple(summary.values()):
                saved = connection.execute(text(
                    f"SELECT {detail_fields} FROM tainan_dispatches WHERE source_month=:month ORDER BY source_row"
                ), {"month": month})
                expected = (tuple(row[key] for key in DETAIL_COLUMNS) for row in details)
                with saved:
                    matches = all(left == right for left, right in zip_longest(saved, expected))
                if matches:
                    results.append({"month": month, "action": "already_loaded", "rows": len(details)})
                    continue
            connection.execute(text(
                "DELETE FROM tainan_dispatches WHERE source_month=:month"
            ), {"month": month})
            for first in range(0, len(details), 500):
                connection.execute(insert_detail, details[first:first + 500])
            update = ", ".join(f"{col}=:{col}" for col in summary if col != "source_month")
            connection.execute(text(
                f"UPDATE tainan_sources SET {update}, imported_at=UTC_TIMESTAMP(6) WHERE source_month=:source_month"
            ), summary)
            results.append({"month": month, "action": "loaded", "rows": len(details)})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["verify", "import"])
    parser.add_argument("--months", default="1-10", help="10 | 8-10 | 1-10")
    parser.add_argument("--snapshot-dir", type=Path, default=DEFAULT_SNAPSHOTS)
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    months = selected_months(args.months, manifest["months"])
    snapshots = [read_month(args.snapshot_dir, month, manifest["months"][month]) for month in months]
    if args.action == "import":
        output = import_months(snapshots)
    else:
        output = [summary for summary, _ in snapshots]
    print(json.dumps(output, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()

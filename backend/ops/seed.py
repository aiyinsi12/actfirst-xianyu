"""Reproducible store/equipment inventory and isolated business scenarios."""

import hashlib
import os
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path

from ops.core import one, execute, now_business
from ops.security import hash_password


def evidence_dir():
    return Path(os.environ.get("OPS_ATTACHMENT_DIR", "/var/lib/storeops/files"))


def _fixture_png(code):
    # Synthetic seven-segment readings. No external photographs or personal data.
    strokes = {
        "a": (5, 2, 22, 5),
        "b": (21, 5, 24, 20),
        "c": (21, 23, 24, 38),
        "d": (5, 37, 22, 40),
        "e": (3, 23, 6, 38),
        "f": (3, 5, 6, 20),
        "g": (5, 20, 22, 23),
    }
    strokes["point"] = (6, 36, 9, 40)
    digits = {"0": "abcdef", "1": "bc", "2": "abdeg", "4": "bcfg", "8": "abcdefg", ".": ["point"]}
    w, h = 144, 64
    pixels = bytearray([17, 35, 40] * (w * h))
    for i, digit in enumerate(code):
        for stroke in digits[digit]:
            x1, y1, x2, y2 = strokes[stroke]
            for y in range(y1 + 10, y2 + 10):
                for x in range(x1 + 12 + i * 30, x2 + 12 + i * 30):
                    pos = 3 * (y * w + x)
                    pixels[pos : pos + 3] = b"\x84\xeb\xbe"

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + pixels[y * w * 3 : (y + 1) * w * 3] for y in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def provision_evidence(db):
    folder = evidence_dir()
    folder.mkdir(parents=True, exist_ok=True)
    fixtures = [
        ("att-seed-reading", "inspection", "IN-DEMO-001", "clerk", "12.8", "冷柜异常读数-合成样例.png"),
        ("att-seed-finish", "work_order", "WO-DEMO-001", "vendor", "4.2", "返修测温记录-合成样例.png"),
    ]
    for ident, kind, obj, user, code, name in fixtures:
        data = _fixture_png(code)
        path = folder / ident
        path.write_bytes(data)
        execute(
            db,
            "INSERT INTO attachments(id,resource_type,resource_id,filename,mime,actor_id,created_at,file_size,sha256,uploader_vendor_id)"
            " VALUES (:id,:kind,:obj,:name,'image/png',:user,:created,:size,:digest,:vendor)",
            id=ident,
            kind=kind,
            obj=obj,
            name=name,
            user=user,
            created=now_business(db),
            size=len(data),
            digest=hashlib.sha256(data).hexdigest(),
            vendor="V01" if user == "vendor" else None,
        )


def initialize(db, demo):
    base = datetime.fromisoformat(os.getenv("DEMO_BASE_TIME", "2026-11-20T01:00:00Z").replace("Z", "+00:00"))
    if base.tzinfo is None:
        raise ValueError("DEMO_BASE_TIME requires a UTC offset")
    base = base.astimezone(timezone.utc).replace(tzinfo=None)
    mode = "demo" if demo else "live"
    execute(
        db,
        "INSERT INTO installation(id,instance_mode,clock_mode,clock_time) VALUES(1,:mode,:clock,:base) "
        "ON DUPLICATE KEY UPDATE id=id",
        mode=mode,
        clock="fixed" if demo else "real",
        base=base,
    )
    instance = one(db, "SELECT * FROM installation WHERE id=1 FOR UPDATE")
    if instance["instance_mode"] != mode:
        raise RuntimeError("目标库实例模式不匹配")
    if instance["seed_version"]:
        return
    if not demo:
        password = os.environ["OPS_INITIAL_ADMIN_PASSWORD"]
        if len(password) < 12:
            raise ValueError("首次创建真实时钟实例时必须提供 OPS_INITIAL_ADMIN_PASSWORD（至少 12 字符）")
        execute(
            db,
            "INSERT INTO accounts(id,name,role,password_hash) VALUES('admin','管理员','admin',:password)",
            password=hash_password(password),
        )
    else:
        seed_sample(db)
        if os.getenv("OPS_SAMPLE_PROFILE", "standard") == "varied":
            from ops.varied_seed import seed_varied

            seed_varied(db, now_business(db))
        provision_evidence(db)
    execute(db, "UPDATE installation SET seed_version=1 WHERE id=1")


def seed_sample(db):
    from ops.business_seed import seed_business

    for i, region in enumerate(["浦东片区", "浦西片区", "城北片区"], 1):
        execute(db, "INSERT INTO regions VALUES(:id,:name)", id=f"R{i:02}", name=region)
    store_names = [
        "滨江",
        "世纪大道",
        "金桥",
        "张江",
        "静安",
        "徐汇",
        "虹桥",
        "长宁",
        "五角场",
        "江湾",
        "大宁",
        "宝山",
    ]
    assets = [
        ("制冷", "鲜肉冷柜"),
        ("制冷", "乳品风幕柜"),
        ("空调", "中央空调"),
        ("收银", "收银终端"),
        ("用电", "低压配电箱"),
        ("制冷", "冷库机组"),
        ("空调", "新风机"),
        ("收银", "自助收银台"),
        ("用电", "备用电源"),
        ("制冷", "冰品卧柜"),
    ]
    for idx, name in enumerate(store_names):
        store = f"ST{idx + 1:03}"
        execute(
            db,
            "INSERT INTO stores VALUES(:id,:name,:region,:address)",
            id=store,
            name=name + "店",
            region=f"R{idx // 4 + 1:02}",
            address=f"上海 · {name}商区 {idx + 11} 号（样本）",
        )
        for j, (category, label) in enumerate(assets):
            num = idx * 10 + j + 1
            execute(
                db,
                "INSERT INTO equipment VALUES(:id,:name,:store,:category,:sn)",
                id=f"EQ{num:04}",
                name=label,
                store=store,
                category=category,
                sn=f"SF-26-{num:06}",
            )
    roster = [
        ("clerk", "林禾", "clerk", "ST001", "R01", None),
        ("manager", "唐宁", "manager", "ST001", "R01", None),
        ("dispatcher", "沈川", "dispatcher", None, "R01", None),
        ("regional", "许岚", "regional", None, "R01", None),
        ("technician", "周衡", "technician", None, "R01", None),
        ("vendor", "锐冷服务", "vendor", None, None, "V01"),
        ("finance", "吴敏", "finance", None, "R01", None),
        ("admin", "系统管理员", "admin", None, None, None),
        ("clerk2", "赵青", "clerk", "ST005", "R02", None),
        ("manager2", "程一", "manager", "ST005", "R02", None),
        ("vendor2", "新锐维保", "vendor", None, None, "V02"),
    ]
    for uid, name, role, store, region, vendor in roster:
        execute(
            db,
            "INSERT INTO accounts(id,name,role,password_hash,store_id,region_id,vendor_id) "
            "VALUES(:id,:name,:role,:pwd,:store,:region,:vendor)",
            id=uid,
            name=name,
            role=role,
            pwd=hash_password(os.environ["DEMO_PASSWORD"]),
            store=store,
            region=region,
            vendor=vendor,
        )
    seed_business(db, now_business(db))

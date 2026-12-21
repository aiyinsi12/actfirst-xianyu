"""Deterministic, relational demonstration cases. Called once inside the seed transaction."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from random import Random

from ops.core import execute, one, rows
from ops.business_common import event
from ops.business_inspections import generate_period


def seed_business(db, now):
    if one(db, "SELECT id FROM work_orders WHERE id='WO-DEMO-001'"):
        return
    rng = Random(614)
    for region in range(1, 4):
        for supplier, name in ((1, "青杉机电"), (2, "云岭维保")):
            rid, vid = f"R{region:02d}", f"V{supplier:02d}"
            execute(
                db,
                """INSERT INTO contracts(id,name,region_id,vendor_id,category,ceiling,unit_limit,
                valid_from,valid_until) VALUES(:id,:name,:r,:v,'*',:budget,:unit,:start,:end)""",
                id=f"CT-{rid}-{vid}",
                name=name + " · 区域维保框架",
                r=rid,
                v=vid,
                budget=10000 if supplier == 1 else 3000,
                unit=480 if supplier == 1 else 350,
                start=now.date() - timedelta(days=120),
                end=now.date() + timedelta(days=120),
            )
            execute(
                db,
                """INSERT INTO contract_authorizations(contract_id,revision_no,approved_by,approved_at)
                VALUES(:id,1,'regional',:at)""",
                id=f"CT-{rid}-{vid}",
                at=now - timedelta(days=120),
            )
    execute(
        db,
        """INSERT INTO technician_skills(technician_id,category)
        SELECT DISTINCT 'technician',category FROM equipment""",
    )
    stores = rows(db, "SELECT id,region_id FROM stores ORDER BY id")
    for i, store in enumerate(stores):
        eq = f"EQ{i * 10 + 1:04d}"
        tid = f"IT-DEMO-{i + 1:03d}"
        execute(
            db,
            """INSERT INTO inspection_templates(id,store_id,equipment_id,title,frequency_days,limit_value,
            anchor_date,created_by) VALUES(:id,:s,:eq,'冷藏陈列柜温度',1,8,:date,'regional')""",
            id=tid,
            s=store["id"],
            eq=eq,
            date=now.date() - timedelta(days=89),
        )
        for day in range(89):
            at = now - timedelta(days=89 - day)
            if i == 0 and day == 80:
                continue
            reading = Decimal(rng.randint(25, 70)) / 10
            execute(
                db,
                """INSERT INTO inspections(id,template_id,store_id,equipment_id,title,period_key,limit_value,
                due_at,status,reading,note,inspector_id,inspected_at) VALUES(:id,:tid,:s,:eq,'冷藏陈列柜温度',:d,8,
                :due,'passed',:reading,'巡店测量，温度在规定范围内。','seed.operator',:at)""",
                id=f"IN-H{day:02d}-{i + 1:03d}",
                tid=tid,
                s=store["id"],
                eq=eq,
                d=at.date(),
                due=datetime.combine(at.date(), time(12)),
                reading=reading,
                at=at,
            )
        generate_period(db, one(db, "SELECT * FROM inspection_templates WHERE id=:id", id=tid), now)
    fixture_order(db, now)
    # Human-readable outstanding cases for role dashboards and SLA demonstrations.
    for idx in range(2, 26):
        st = stores[(idx - 2) % len(stores)]
        eqno = ((idx - 2) % len(stores)) * 10 + 2
        eq = f"EQ{eqno:04d}"
        oid = f"WO-DEMO-{idx:03d}"
        title = ("冷柜门封松动", "排水槽积水", "照明模块闪烁")[idx % 3]
        at = now - timedelta(hours=rng.randint(1, 42))
        execute(
            db,
            """INSERT INTO work_orders(id,store_id,equipment_id,title,priority,status,reporter_id,
            created_at,updated_at,due_at) VALUES(:id,:s,:eq,:title,:priority,'open','seed.operator',:at,:at,:due)""",
            id=oid,
            s=st["id"],
            eq=eq,
            title=title,
            priority="urgent" if idx % 3 == 0 else "normal",
            at=at,
            due=now + timedelta(minutes=90) if idx == 2 else at + timedelta(hours=8),
        )
        execute(db, "INSERT INTO repair_rounds(order_id,round_no,status) VALUES(:id,1,'open')", id=oid)
        event(db, oid, st["id"], "report", "seed.operator", False, title, at, 1)
    # Ready-to-operate queue across the three workbenches.
    for oid, status, assignee in (
        ("WO-DEMO-014", "dispatched", "technician"),
        ("WO-DEMO-015", "in_progress", "technician"),
    ):
        execute(
            db, "UPDATE work_orders SET status=:s,assignee_id=:t WHERE id=:id", s=status, t=assignee, id=oid
        )
        execute(
            db,
            "UPDATE repair_rounds SET status=:s,technician_id=:t WHERE order_id=:id",
            s=status,
            t=assignee,
            id=oid,
        )
    execute(
        db,
        "UPDATE work_orders SET status='sourcing',contract_id='CT-R01-V01',vendor_id='V01',financial_status='pending' WHERE id='WO-DEMO-003'",
    )
    execute(
        db,
        """INSERT INTO quotes(id,order_id,round_no,revision_no,contract_id,vendor_id,kind,amount,note,
        status,submitted_by,created_at) VALUES('QT-DEMO-003','WO-DEMO-003',1,1,'CT-R01-V01','V01','initial',
        320,'门封备件及人工','pending','vendor',:at)""",
        at=now - timedelta(hours=2),
    )


def fixture_order(db, now):
    opened = now - timedelta(days=9)
    at = lambda n: opened + timedelta(hours=n)
    execute(
        db,
        """INSERT INTO work_orders(id,store_id,equipment_id,title,priority,status,financial_status,
        settlement_status,version,round_no,reporter_id,contract_id,vendor_id,created_at,updated_at,due_at,
        accepted_at,escalated_at) VALUES ('WO-DEMO-001','ST001','EQ0001','冷柜温度异常维修','urgent','closed',
        'rejected','settled',12,2,'clerk','CT-R01-V01','V01',:opened,:updated,:due,:accepted,:escalated)""",
        opened=opened,
        updated=at(39),
        due=at(2),
        accepted=at(24),
        escalated=at(2),
    )
    for n, decision, note in (
        (1, "returned", "运行两小时温度回升，退回返修。"),
        (2, "accepted", "复测 4.2°C，稳定运行，验收通过。"),
    ):
        execute(
            db,
            """INSERT INTO repair_rounds(order_id,round_no,status,vendor_id,work_note,evidence_id,completed_by,
            completed_at,decision,decision_by,decision_at,decision_note) VALUES('WO-DEMO-001',:n,:s,'V01',:note,:fid,
            'vendor',:done,:s,'manager',:decided,:review)""",
            n=n,
            s=decision,
            note="清洁换热系统" if n == 1 else "更换风机接头并复测",
            fid="att-seed-finish" if n == 2 else None,
            done=at(5 if n == 1 else 22),
            decided=at(8 if n == 1 else 24),
            review=note,
        )
    for rev, kind, status, amount, note in (
        (1, "initial", "approved", 480, "原价维修授权"),
        (2, "rework_extra", "rejected", 120, "返修加价未批准，保留原价履约"),
    ):
        execute(
            db,
            """INSERT INTO quotes(id,order_id,round_no,revision_no,contract_id,vendor_id,kind,amount,note,
            status,submitted_by,created_at,decision_by,decision_at,decision_note) VALUES(:id,'WO-DEMO-001',:rev,:rev,
            'CT-R01-V01','V01',:kind,:amt,:note,:status,'vendor',:at,'regional',:decision,:note)""",
            id=f"QT-DEMO-001-{rev}",
            rev=rev,
            kind=kind,
            amt=amount,
            note=note,
            status=status,
            at=at(1 if rev == 1 else 12),
            decision=at(2 if rev == 1 else 14),
        )
    execute(
        db,
        """INSERT INTO cost_items(id,order_id,round_no,kind,quote_id,contract_id,vendor_id,amount,status,
        version,approved_by,approval_version,accepted_round,created_at) VALUES('CI-DEMO-001','WO-DEMO-001',1,'initial',
        'QT-DEMO-001-1','CT-R01-V01','V01',480,'settled',5,'regional',1,2,:at)""",
        at=at(2),
    )
    for k, h in (("reserve", 3), ("spend", 39)):
        execute(
            db,
            """INSERT INTO funding_entries(id,contract_id,cost_item_id,kind,amount,actor_id,created_at)
            VALUES(:id,'CT-R01-V01','CI-DEMO-001',:k,480,:actor,:at)""",
            id="LE-DEMO-" + k,
            k=k,
            actor="dispatcher" if k == "reserve" else "finance",
            at=at(h),
        )
    execute(db, "UPDATE contracts SET spent_amount=480 WHERE id='CT-R01-V01'")
    execute(
        db,
        """INSERT INTO settlement_lines(id,cost_item_id,amount,approved_version,acceptance_round,finance_id,
        created_at) VALUES('SL-DEMO-001','CI-DEMO-001',480,1,2,'finance',:at)""",
        at=at(39),
    )
    execute(
        db,
        """INSERT INTO inspections(id,template_id,store_id,equipment_id,title,period_key,limit_value,due_at,
        status,reading,note,evidence_id,inspector_id,inspected_at,recheck_value,recheck_note,reviewer_id,reviewed_at,
        order_id,version) VALUES('IN-DEMO-001','IT-DEMO-001','ST001','EQ0001','冷藏陈列柜温度',:d,8,:due,'resolved',12.8,
        '冷柜持续高温','att-seed-reading','clerk',:at,4.2,'温度恢复','manager',:done,'WO-DEMO-001',3)""",
        d=opened.date(),
        due=at(4),
        at=opened,
        done=at(26),
    )
    for idx, (action, actor, description, h, agent) in enumerate(
        [
            ("report", "clerk", "巡检异常关联维修工单", 0, 1),
            ("approve_quote", "regional", "批准初修报价 480.00 元", 2, 0),
            ("sla_escalated", "scheduler", "超时升级至区域调度", 2, 0),
            ("dispatch", "dispatcher", "匹配合同并预占 480.00 元", 3, 1),
            ("complete", "vendor", "初修完成，提交验收", 5, 0),
            ("return_repair", "manager", "退回返修", 8, 0),
            ("reject_quote", "regional", "驳回增量 120.00 元，维持原价", 14, 0),
            ("complete", "vendor", "返修完工并上传现场照片", 22, 0),
            ("verify", "manager", "验收通过", 24, 0),
            ("recheck", "manager", "复查通过", 26, 0),
            ("draft_settlement", "finance", "编制对账草案", 38, 1),
            ("settle", "finance", "确认费用 480.00 元", 39, 0),
        ]
    ):
        obj = (
            "CI-DEMO-001"
            if action in ("draft_settlement", "settle")
            else ("IN-DEMO-001" if action == "recheck" else "WO-DEMO-001")
        )
        event(db, obj, "ST001", action, actor, bool(agent), description, at(h), 2 if h >= 8 else 1, "V01")
        rec = f"RC-SEED-{idx:03d}"
        execute(
            db,
            """INSERT INTO receipts(id,actor_id,action,target,object_id,store_id,vendor_id,is_agent,
            message,payload,created_at) VALUES(:id,:actor,:action,:target,:obj,'ST001','V01',:agent,:msg,
            JSON_OBJECT('sample',TRUE),:at)""",
            id=rec,
            actor=actor,
            action=action,
            target=obj,
            obj=obj,
            agent=agent,
            msg=description,
            at=at(h),
        )
        execute(
            db,
            """INSERT INTO audit_events(actor_id,action,object_id,store_id,receipt_id,created_at)
            VALUES(:actor,:action,:obj,'ST001',:id,:at)""",
            actor=actor,
            action=action,
            obj=obj,
            id=rec,
            at=at(h),
        )

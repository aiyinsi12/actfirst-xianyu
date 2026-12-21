"""Optional fresh-demo data. Existing installations never enter this code."""

from datetime import timedelta

from ops.core import execute
from ops.business_common import event
from ops.maintenance import seed_maintenance


def seed_varied(db, at):
    # Keep all original identifiers, including the equipment cited by historical jobs.
    for store, extra in ((2, 3), (3, 6), (5, 2), (11, 12)):
        for index in range(1, extra + 1):
            code = f"{store:02}{index:02}"
            execute(
                db,
                "INSERT INTO equipment VALUES(:id,:name,:store,'制冷',:sn)",
                id="EQ9" + code,
                name=f"立式冷柜 {index:02}",
                store=f"ST{store:03}",
                sn="SF-V-" + code,
            )
    local_first = (at + timedelta(hours=8)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    ) - timedelta(hours=8)
    for index, store, amount, settled in (
        (1, 2, 260, local_first - timedelta(days=5)),
        (2, 3, 310, local_first - timedelta(days=3)),
        (3, 3, 210, at - timedelta(hours=1)),
    ):
        oid, cid, qid = f"WO-VAR-{index:03}", f"CI-VAR-{index:03}", f"QT-VAR-{index:03}"
        args = dict(
            oid=oid,
            cid=cid,
            qid=qid,
            store=f"ST{store:03}",
            eq=f"EQ{(store - 1) * 10 + 2:04}",
            amount=amount,
            start=settled - timedelta(days=2),
            done=settled - timedelta(hours=6),
            at=settled,
        )
        execute(
            db,
            """INSERT INTO work_orders(id,store_id,equipment_id,title,priority,status,financial_status,
            settlement_status,reporter_id,contract_id,vendor_id,created_at,updated_at,due_at,accepted_at)
            VALUES(:oid,:store,:eq,'冷柜传感器检修','normal','closed','approved','settled','seed.operator',
            'CT-R01-V01','V01',:start,:at,:at,:at)""",
            **args,
        )
        execute(
            db,
            """INSERT INTO repair_rounds(order_id,round_no,status,vendor_id,work_note,completed_by,
            completed_at,decision,decision_by,decision_at) VALUES(:oid,1,'closed','V01','更换传感器并复测','vendor',
            :done,'accepted','seed.manager',:at)""",
            **args,
        )
        execute(
            db,
            """INSERT INTO quotes(id,order_id,round_no,revision_no,contract_id,vendor_id,kind,amount,note,
            status,submitted_by,created_at,decision_by,decision_at) VALUES(:qid,:oid,1,1,'CT-R01-V01','V01',
            'initial',:amount,'传感器配件与安装','approved','vendor',:start,'regional',:start)""",
            **args,
        )
        execute(
            db,
            """INSERT INTO cost_items(id,order_id,round_no,kind,quote_id,contract_id,vendor_id,amount,status,
            approved_by,approval_version,accepted_round,created_at) VALUES(:cid,:oid,1,'initial',:qid,'CT-R01-V01',
            'V01',:amount,'settled','regional',1,1,:start)""",
            **args,
        )
        execute(
            db,
            """INSERT INTO settlement_lines VALUES(:id,:cid,:amount,1,1,'finance',:at)""",
            id=f"SL-VAR-{index:03}",
            **args,
        )
        for kind, stamp, uid in (
            ("reserve", args["start"], "regional"),
            ("spend", settled, "finance"),
        ):
            execute(
                db,
                "INSERT INTO funding_entries VALUES(:id,'CT-R01-V01',:cid,:kind,:amount,:uid,:stamp)",
                id=f"LE-VAR-{index}-{kind}",
                kind=kind,
                uid=uid,
                stamp=stamp,
                **args,
            )
        execute(
            db,
            "UPDATE contracts SET spent_amount=spent_amount+:amount WHERE id='CT-R01-V01'",
            amount=amount,
        )
        event(
            db,
            oid,
            args["store"],
            "verify",
            "seed.manager",
            False,
            "传感器复测通过。",
            settled,
            1,
            "V01",
        )
    seed_maintenance(db, at)

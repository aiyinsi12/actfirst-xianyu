"""Shared transaction, identity, clock and tool receipt boundary."""

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

DB_NAME = os.getenv("OPS_DATABASE", "store_ops_demo")
DEMO_MODE = os.getenv("OPS_MODE", "demo") == "demo"
DB_HOST = os.getenv("MYSQL_HOST", "mysql")
DB_PORT = int(os.getenv("MYSQL_PORT", "3306"))


def db_url(user, password, database=None):
    return URL.create(
        "mysql+pymysql",
        username=user,
        password=password,
        host=DB_HOST,
        port=DB_PORT,
        database=database,
        query={"charset": "utf8mb4"},
    )


engine = create_engine(
    db_url(os.getenv("OPS_DB_USER", "store_ops_app"), os.environ["OPS_DB_PASSWORD"], DB_NAME),
    pool_pre_ping=True,
    isolation_level="READ COMMITTED",
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_db():
    with SessionLocal() as db:
        yield db


def execute(db, sql, **params):
    return db.execute(text(sql), params)


def one(db, sql, **params):
    row = execute(db, sql, **params).mappings().first()
    return dict(row) if row is not None else None


def rows(db, sql, **params):
    return [dict(row) for row in execute(db, sql, **params).mappings()]


def require(condition, message, status=403):
    if not condition:
        raise HTTPException(status, message)


def real_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def now_business(db):
    clock = one(db, "SELECT clock_mode,clock_time FROM installation WHERE id=1")
    return clock["clock_time"] if clock["clock_mode"] == "fixed" else real_now()


@dataclass(frozen=True)
class Actor:
    id: str
    name: str
    role: str
    store_id: str | None
    region_id: str | None
    vendor_id: str | None
    version: int


def actor_by_id(db, account_id, *, lock=False):
    suffix = " FOR SHARE" if lock else ""
    record = one(
        db,
        "SELECT id,name,role,store_id,region_id,vendor_id,version FROM accounts "
        "WHERE id=:uid AND enabled=1" + suffix,
        uid=account_id,
    )
    require(record, "登录已失效，请重新登录", 401)
    return Actor(**record)


COOKIE = "store_ops_session"


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def current_actor(request: Request, db: Session = Depends(get_db)) -> Actor:
    token = request.cookies.get(COOKIE)
    require(token, "请先登录", 401)
    session = one(
        db,
        "SELECT account_id FROM login_sessions WHERE token_hash=:token AND expires_at>:now",
        token=token_hash(token),
        now=real_now(),
    )
    require(session, "会话已失效，请重新登录", 401)
    return actor_by_id(db, session["account_id"])


def visible_stores(db, actor):
    if actor.role == "admin":
        found = rows(db, "SELECT id FROM stores ORDER BY id")
    elif actor.role == "vendor":
        found = rows(
            db,
            "SELECT DISTINCT store_id AS id FROM work_orders WHERE vendor_id=:vendor ORDER BY id",
            vendor=actor.vendor_id,
        )
    elif actor.role in {"clerk", "manager"}:
        return [actor.store_id] if actor.store_id else []
    else:
        found = rows(db, "SELECT id FROM stores WHERE region_id=:region ORDER BY id", region=actor.region_id)
    return [store["id"] for store in found]


def can_store(db, actor, store_id):
    return bool(store_id and store_id in visible_stores(db, actor))


def receipt_view(record):
    result = dict(record)
    data = result.pop("payload", {})
    result["data"] = json.loads(data) if isinstance(data, str) else data
    return result


def visible_receipt(db, actor, receipt):
    from ops.business import can_view_result

    actor = actor_by_id(db, actor.id)
    if receipt["action"] == "access_change":
        return actor.role == "admin"
    return can_view_result(db, actor, receipt["object_id"], receipt.get("store_id"), receipt.get("vendor_id"))


HUMAN_ONLY = {
    "access_change",
    "verify",
    "approve_quote",
    "reject_quote",
    "settle",
    "quote",
    "complete",
    "inspect",
    "recheck",
    "accept",
    "return_repair",
    "verify_prior_cost",
    "reject_prior_cost",
}


def _access_change(db, actor, target, params):
    require(actor.role == "admin", "权限变更需要管理员")
    require(target != actor.id, "管理员不能修改自己的授权", 409)
    subject = one(db, "SELECT * FROM accounts WHERE id=:id FOR UPDATE", id=target)
    require(subject, "账号不存在", 404)
    require(subject["version"] == params.get("version"), "权限版本已变更", 409)
    role = params.get("role")
    require(
        role in {"clerk", "manager", "regional", "dispatcher", "technician", "vendor", "finance", "admin"},
        "角色无效",
        422,
    )
    store, region, vendor = params.get("store_id"), params.get("region_id"), params.get("vendor_id")
    if role in {"clerk", "manager"}:
        location = one(db, "SELECT region_id FROM stores WHERE id=:store", store=store)
        require(location, "门店无效", 422)
        region, vendor = location["region_id"], None
    elif role in {"regional", "dispatcher", "technician", "finance"}:
        require(one(db, "SELECT id FROM regions WHERE id=:region", region=region), "区域无效", 422)
        store, vendor = None, None
    elif role == "vendor":
        require(vendor in {"V01", "V02"}, "服务商无效", 422)
        region, store = None, None
    else:
        region = store = vendor = None
    execute(
        db,
        "UPDATE accounts SET role=:role,store_id=:store,region_id=:region,vendor_id=:vendor,"
        "version=version+1 WHERE id=:target",
        role=role,
        store=store,
        region=region,
        vendor=vendor,
        target=target,
    )
    return {
        "object_id": target,
        "store_id": None,
        "message": "账号授权已更新",
        "data": {"version": subject["version"] + 1},
    }


def run_command(
    db, actor, action, target, params, *, key, agent=False, thread_id=None, subtask_id=None, commit=True
):
    from ops.business import perform

    require(isinstance(key, str) and 0 < len(key) <= 160, "请求标识无效", 422)
    # Shared installation lock permits concurrent commands and excludes a demo reset.
    execute(db, "SELECT id FROM installation WHERE id=1 FOR SHARE")
    actor = actor_by_id(db, actor.id, lock=True)
    require(not agent or action not in HUMAN_ONLY, "此操作仅可由授权人员确认")
    args = json.dumps(
        [action, target, params, agent, thread_id, subtask_id],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(args.encode()).hexdigest()
    execute(
        db,
        "INSERT INTO idempotency_keys (actor_id,op_key,arg_hash) VALUES (:uid,:key,:digest) "
        "ON DUPLICATE KEY UPDATE op_key=op_key",
        uid=actor.id,
        key=key,
        digest=digest,
    )
    op = one(
        db,
        "SELECT arg_hash,receipt_id FROM idempotency_keys WHERE actor_id=:uid AND op_key=:key FOR UPDATE",
        uid=actor.id,
        key=key,
    )
    require(op["arg_hash"] == digest, "同一请求标识对应不同的操作参数", 409)
    if op["receipt_id"]:
        existing = one(db, "SELECT * FROM receipts WHERE id=:id", id=op["receipt_id"])
        require(visible_receipt(db, actor, existing), "当前范围无法读取此回执")
        if commit:
            db.commit()
        return receipt_view(existing)

    result = (
        _access_change(db, actor, target, params)
        if action == "access_change"
        else perform(db, actor, action, target, params, agent=agent)
    )
    rid = "RC-" + uuid.uuid4().hex
    stamp = now_business(db)
    record = dict(
        id=rid,
        actor_id=actor.id,
        action=action,
        target=target,
        object_id=result["object_id"],
        store_id=result.get("store_id"),
        vendor_id=result.get("vendor_id"),
        is_agent=bool(agent),
        thread_id=thread_id,
        subtask_id=subtask_id,
        message=result["message"],
        created_at=stamp,
        payload=json.dumps(jsonable_encoder(result.get("data", {})), ensure_ascii=False),
    )
    execute(
        db,
        "INSERT INTO receipts (id,actor_id,action,target,object_id,store_id,vendor_id,is_agent,thread_id,"
        "subtask_id,message,created_at,payload) VALUES (:id,:actor_id,:action,:target,:object_id,:store_id,"
        ":vendor_id,:is_agent,:thread_id,:subtask_id,:message,:created_at,:payload)",
        **record,
    )
    execute(
        db,
        "INSERT INTO audit_events (actor_id,action,object_id,store_id,receipt_id,created_at) VALUES "
        "(:actor_id,:action,:object_id,:store_id,:id,:created_at)",
        **record,
    )
    execute(
        db,
        "INSERT INTO outbox (receipt_id,topic,created_at) VALUES (:id,:topic,:stamp)",
        id=rid,
        topic="operation.completed",
        stamp=stamp,
    )
    execute(
        db,
        "UPDATE idempotency_keys SET receipt_id=:id WHERE actor_id=:uid AND op_key=:key",
        id=rid,
        uid=actor.id,
        key=key,
    )
    if commit:
        db.commit()
    return receipt_view(record)

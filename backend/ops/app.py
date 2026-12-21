import hashlib
import os
import secrets
import uuid
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ops import analytics, business, chat, dispatch_center, field_handoff, maintenance, public_dispatch, sop, workbench
from ops.core import (
    Actor,
    COOKIE,
    DB_NAME,
    DEMO_MODE,
    actor_by_id,
    current_actor,
    db_url,
    execute,
    get_db,
    now_business,
    one,
    real_now,
    require,
    rows,
    run_command,
    token_hash,
    visible_stores,
)
from ops.security import verify_password
from ops.seed import evidence_dir, initialize

app = FastAPI(title="鲜域 · 门店运维", version="1.0")
app.include_router(business.router)
app.include_router(chat.router)
for module in (analytics, dispatch_center, field_handoff, maintenance, sop, public_dispatch, workbench):
    app.include_router(module.router)


@app.middleware("http")
async def browser_boundary(request, call_next):
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and (
        request.headers.get("sec-fetch-site") == "cross-site"
        or (origin and urlsplit(origin).netloc != request.headers.get("host"))
    ):
        return JSONResponse({"detail": "请求来源无效"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    revision = one(db, "SELECT version_num FROM alembic_version")
    return {"status": "ok", "schema": revision["version_num"]}


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


@app.post("/api/auth/login")
def login(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    account = one(db, "SELECT id,password_hash FROM accounts WHERE id=:uid AND enabled=1", uid=body.username)
    require(account and verify_password(body.password, account["password_hash"]), "账号或密码错误", 401)
    old = request.cookies.get(COOKIE)
    if old:
        execute(db, "DELETE FROM login_sessions WHERE token_hash=:key", key=token_hash(old))
    token = secrets.token_urlsafe(32)
    execute(
        db,
        "INSERT INTO login_sessions VALUES(:key,:actor,:expiry)",
        key=token_hash(token),
        actor=account["id"],
        expiry=real_now() + timedelta(hours=8),
    )
    result = actor_by_id(db, account["id"])
    db.commit()
    response.set_cookie(
        COOKIE,
        token,
        max_age=28800,
        httponly=True,
        samesite="strict",
        secure=os.getenv("OPS_SECURE_COOKIE", "false").lower() == "true",
        path="/",
    )
    return {**asdict(result), "public_dispatch": public_dispatch.permitted(result)}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    execute(
        db,
        "DELETE FROM login_sessions WHERE token_hash=:key",
        key=token_hash(request.cookies.get(COOKIE, "")),
    )
    db.commit()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(actor: Actor = Depends(current_actor)):
    return {**asdict(actor), "public_dispatch": public_dispatch.permitted(actor)}


@app.get("/api/demo/accounts")
def demo_accounts(db: Session = Depends(get_db)):
    require(DEMO_MODE, "未启用演示模式", 404)
    return rows(db, "SELECT id AS username,name,role FROM accounts WHERE enabled=1 ORDER BY id")


@app.get("/api/admin/accounts")
def accounts(actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    require(actor.role == "admin", "仅管理员可查看")
    return rows(
        db, "SELECT id,name,role,store_id,region_id,vendor_id,enabled,version FROM accounts ORDER BY id"
    )


@app.get("/api/stores")
def stores(actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    return business.list_stores(db, actor)


@app.get("/api/stores/{store_id}")
def store_detail(store_id: str, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    return business.get_store(db, actor, store_id)


@app.get("/api/equipment")
def equipment(actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    return business.list_equipment(db, actor)


@app.get("/api/equipment/{equipment_id}")
def equipment_detail(equipment_id: str, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    item = business.get_equipment(db, actor, equipment_id)
    item["maintenance_history"] = maintenance.equipment_history(db, actor, equipment_id)
    clause, params = business.order_scope(db, actor)
    item["repair_history"] = rows(db, f"""SELECT w.id,w.title,w.status,w.created_at FROM work_orders w
        WHERE w.equipment_id=:eq AND {clause} ORDER BY w.created_at DESC,w.id""", eq=equipment_id, **params)
    clause, params = business.cost_scope(db, actor)
    item["cost_history"] = rows(db, f"""SELECT c.id,c.order_id,c.amount,c.status FROM cost_items c
        JOIN work_orders w ON w.id=c.order_id WHERE w.equipment_id=:eq AND {clause}
        ORDER BY c.created_at DESC,c.id""", eq=equipment_id, **params)
    return item


@app.get("/api/dashboard")
def dashboard(actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    return {
        "stores": len(visible_stores(db, actor)),
        **workbench.home(db, actor),
        "now": now_business(db),
        **business.dashboard_counts(db, actor),
    }


class Command(BaseModel):
    request_id: str = Field(min_length=1, max_length=96)
    action: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=96)
    params: dict = Field(default_factory=dict)


@app.post("/api/commands")
def command(body: Command, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    return run_command(db, actor, body.action, body.target, body.params, key="web:" + body.request_id)


@app.get("/api/attachments")
def attachments(
    resource_type: str, resource_id: str, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)
):
    business.resource_store(db, actor, resource_type, resource_id)
    return rows(
        db,
        "SELECT id,filename,mime,actor_id,created_at,file_size FROM attachments "
        "WHERE resource_type=:kind AND resource_id=:oid AND (:external=0 OR uploader_vendor_id=:vendor) "
        "ORDER BY created_at",
        kind=resource_type,
        oid=resource_id,
        external=actor.role == "vendor",
        vendor=actor.vendor_id,
    )


def _mime(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    raise HTTPException(415, "请上传 PNG、JPEG、WebP 或 PDF 证据")


@app.post("/api/attachments")
async def upload(
    request: Request,
    resource_type: str,
    resource_id: str,
    filename: str,
    actor: Actor = Depends(current_actor),
    db: Session = Depends(get_db),
):
    require(resource_type in {"work_order", "inspection", "maintenance"}, "附件归属无效", 422)
    require(actor.role not in {"finance"}, "财务角色仅可读取证据")
    business.resource_store(db, actor, resource_type, resource_id)
    name = Path(filename.replace("\\", "/")).name
    require(0 < len(name) <= 200 and all(ord(c) >= 32 for c in name), "文件名无效", 422)
    data = bytearray()
    async for chunk in request.stream():
        require(len(data) + len(chunk) <= 8 * 1024 * 1024, "附件上限为 8 MiB", 413)
        data.extend(chunk)
    mime = _mime(data)
    # An upload can span a reset, sign-out or reassignment. Recheck after receiving the bytes.
    execute(db, "SELECT id FROM installation WHERE id=1 FOR SHARE")
    actor = actor_by_id(db, current_actor(request, db).id, lock=True)
    require(actor.role != "finance", "财务角色仅可读取证据")
    business.resource_store(db, actor, resource_type, resource_id, lock=True)
    ident = "ATT-" + uuid.uuid4().hex
    path = evidence_dir() / ident
    path.write_bytes(data)
    try:
        execute(
            db,
            "INSERT INTO attachments(id,resource_type,resource_id,filename,mime,actor_id,created_at,file_size,sha256,uploader_vendor_id)"
            " VALUES(:id,:kind,:obj,:name,:mime,:uid,:stamp,:size,:digest,:vendor)",
            id=ident,
            kind=resource_type,
            obj=resource_id,
            name=name,
            mime=mime,
            uid=actor.id,
            stamp=now_business(db),
            size=len(data),
            digest=hashlib.sha256(data).hexdigest(),
            vendor=actor.vendor_id,
        )
        db.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"id": ident, "filename": name, "mime": mime, "file_size": len(data)}


@app.get("/api/attachments/{attachment_id}")
def download(attachment_id: str, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    meta = one(db, "SELECT * FROM attachments WHERE id=:id", id=attachment_id)
    require(meta, "附件不存在", 404)
    business.resource_store(db, actor, meta["resource_type"], meta["resource_id"])
    require(actor.role != "vendor" or meta["uploader_vendor_id"] == actor.vendor_id, "附件不属于当前服务商")
    path = evidence_dir() / meta["id"]
    require(path.is_file(), "附件内容不可用", 404)
    return FileResponse(
        path,
        media_type=meta["mime"],
        filename=meta["filename"],
        content_disposition_type="inline" if meta["mime"].startswith("image/") else "attachment",
    )


class Advance(BaseModel):
    hours: int = Field(gt=0, le=720)


@app.post("/api/demo/advance")
def advance(body: Advance, actor: Actor = Depends(current_actor), db: Session = Depends(get_db)):
    require(DEMO_MODE and actor.role == "admin", "仅演示管理员可推进时间")
    setting = one(db, "SELECT * FROM installation WHERE id=1 FOR UPDATE")
    require(setting["instance_mode"] == "demo" and setting["clock_mode"] == "fixed", "实例时钟不可推进")
    value = setting["clock_time"] + timedelta(hours=body.hours)
    execute(db, "UPDATE installation SET clock_time=:stamp WHERE id=1", stamp=value)
    business.scan_due(db)
    maintenance.scan_maintenance(db)
    db.commit()
    return {"now": value}


class Reset(BaseModel):
    confirm: str


@app.post("/api/demo/reset")
def reset(body: Reset, actor: Actor = Depends(current_actor)):
    require(
        DEMO_MODE and os.getenv("ALLOW_DEMO_RESET", "false").lower() == "true" and actor.role == "admin",
        "演示重置需要显式启用并由管理员执行",
    )
    require(
        DB_NAME == "store_ops_demo" and body.confirm == "RESET store_ops_demo",
        "演示实例或确认短语不匹配",
        409,
    )
    reset_engine = create_engine(db_url("store_ops_reset", os.environ["OPS_RESET_PASSWORD"], DB_NAME))
    try:
        with Session(reset_engine) as db:
            marker = one(db, "SELECT * FROM installation WHERE id=1 FOR UPDATE")
            require(marker and marker["instance_mode"] == "demo", "仅可重置标记的演示库")
            require(actor_by_id(db, actor.id, lock=True).role == "admin", "管理员授权已撤销")
            stale = [r["id"] for r in rows(db, "SELECT id FROM attachments") if r["id"].startswith("ATT-")]
            from ops.migration_sql import owned_tables

            execute(db, "SET SESSION FOREIGN_KEY_CHECKS=0")
            try:
                for table in owned_tables():
                    execute(db, f"DELETE FROM `{table}`")
                initialize(db, True)
                db.commit()
            finally:
                execute(db, "SET SESSION FOREIGN_KEY_CHECKS=1")
            for ident in stale:
                if len(ident) == 36 and all(c in "0123456789abcdef" for c in ident[4:]):
                    (evidence_dir() / ident).unlink(missing_ok=True)
    finally:
        reset_engine.dispose()
    return {"message": "样本已恢复，请重新登录"}

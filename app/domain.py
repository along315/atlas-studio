"""内容工作室 HTTP 边界。创作、恢复、重写共享持久队列，选用只写入 P08 待审区。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer

from .core import Account, Actor, SessionLocal, audit, db, peer, require
from .studio_adapters import Brief, ProviderError, circuits, endpoint, modes, safe_text, shared_mode, shared_timeout
from .studio_flow import PARALLELISM, checkpoint_url, lifespan as lifespan
from .studio_store import (
    Article, Budget, Call, Draft, Event, Illustration, article_for, event, event_view, fields, snapshots, uid,
)

router = APIRouter()
read = require("operator", "reviewer")
write = require("operator")


class Revision(BaseModel):
    """要求写入方显式指明当前版本，禁止携带身份和内部状态。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    version: int = Field(ge=1, le=2_000_000_000)


class Rewrite(Revision):
    """从写作节点重新执行所需的编辑意见。"""

    instruction: str = Field(min_length=2, max_length=600)


class Selection(Revision):
    """一次最多确认同一版本的六张成品图。"""

    image_ids: list[str] = Field(min_length=1, max_length=6)


class Settlement(Revision):
    """已根据上游凭证核实的费用，金额单位为美元分。"""

    cost_cents: int = Field(ge=0, le=10_000_000)
    reference: str = Field(pattern=r"^[A-Za-z0-9._-]{3,80}$")


def budget(session: Session, shop: str) -> None:
    """原子消费每店分钟限额；session 为 Session，shop 为店铺 str，返回 None，超额抛 429。"""
    window = int(time.time()) // 60
    limit = max(1, int(os.getenv("STUDIO_RPM", "30")))
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    # 先锁定或建立本店计数行，避免首个请求并发造成计数丢失。
    session.execute(insert(Budget).values(shop_id=shop, window=window, used=0)
                    .on_conflict_do_nothing(index_elements=[Budget.shop_id]))
    session.execute(update(Budget).where(Budget.shop_id == shop, Budget.window < window)
                    .values(window=window, used=0))
    result = session.execute(update(Budget).where(Budget.shop_id == shop, Budget.window == window,
                                                   Budget.used < limit).values(used=Budget.used + 1))
    if result.rowcount != 1:
        raise HTTPException(429, "本店创作请求过于频繁，请下分钟再试", headers={"Retry-After": str(60 - int(time.time()) % 60)})


def new_article(me: Actor, body: Brief, key: str) -> Article:
    """固化幂等输入和适配器选择；me 为 Actor，body 为 Brief，key 为请求号 str，返回 Article，配置错误抛 503，危险输入抛 422。"""
    if not safe_text(body.brief) or not safe_text(body.product_id):
        raise HTTPException(422, "简报或商品编码含受限信息，请移除金额、链接、联系方式或敏感字段")
    try:
        model, image = modes()
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from None
    if body.simulate_failure and (model, image) != ("offline", "offline"):
        raise HTTPException(422, "只有全离线模式可以演练配图失败")
    data = body.model_dump(exclude={"request_id"})
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return Article(id=uid(), shop_id=me.shop_id, author=me.user_id, author_name=me.name,
                   request_id=key, fingerprint=digest, model_mode=model, image_mode=image, **data)


def seed(session: Session, shop_id: str) -> None:
    """仅为合成账号创建一篇可恢复的离线任务；session 为 Session，shop_id 为店 str，返回 None，写入异常向上传递，不自行提交。"""
    key = "studio-starter-01"
    user = session.scalar(select(Account).where(Account.shop_id == shop_id, Account.role == "operator").limit(1))
    if not user or session.scalar(select(Article.id).where(Article.shop_id == shop_id, Article.request_id == key)):
        return
    # 种子加载绝不能隐式触发联网或计费。即使环境已配置云服务，样本仍固定走离线适配器。
    me = Actor(user.id, user.role, shop_id, user.name)
    row = new_article(me, Brief(brief="为第一次出行的客户整理远行服务包使用指南", image_count=2, tone="温暖"), key)
    row.model_mode = row.image_mode = "offline"
    session.add(row)
    session.flush()
    event(session, row, "queued", "合成样稿已排队")


def enqueue(me: Actor, body: Brief, trace: str) -> dict:
    """按每店请求号幂等入队；me 为 Actor，body 为 Brief，trace 为 HTTP 追踪号 str，返回快照 dict，异参重放抛 409。"""
    row = new_article(me, body, body.request_id or trace)
    lookup = select(Article).where(Article.shop_id == me.shop_id, Article.request_id == row.request_id)
    with SessionLocal() as session:
        old = session.scalar(lookup)
        if old is None:
            try:
                session.add(row)
                session.flush()
                budget(session, me.shop_id)
                event(session, row, "queued", "创作任务已排队")
                audit(session, me, "studio.create", row.id, {"request_id": row.request_id, "trace_id": trace})
                saved = snapshots(session, [row])[0]
                session.commit()
                return saved
            except IntegrityError:
                session.rollback()
                old = session.scalar(lookup)
                if old is None:
                    raise
        if old.fingerprint != row.fingerprint or old.author != me.user_id:
            raise HTTPException(409, "请求编号已被其他创作请求使用")
        return snapshots(session, [old])[0]


def revise(me: Actor, key: str, body: Revision) -> dict:
    """原子恢复或回到写作；me 为 Actor，key 为文章 str，body 为 Revision 或 Rewrite，返回快照 dict，过期或状态冲突抛 409。"""
    rewriting = isinstance(body, Rewrite)
    if rewriting and not safe_text(body.instruction):
        raise HTTPException(422, "编辑意见含受限信息")
    with SessionLocal.begin() as session:
        row = article_for(session, me.shop_id, key)
        if row.version != body.version:
            raise HTTPException(409, "版本已变更，请刷新后重试")
        allowed = ("completed", "failed") if rewriting else ("failed",)
        if row.status not in allowed or (rewriting and not row.body):
            raise HTTPException(409, "当前状态不能执行该操作")
        if session.scalar(select(Call.request_id).where(
            Call.shop_id == me.shop_id, Call.article_id == key, Call.version == row.version,
            Call.billing == "pending", Call.status != "success").limit(1)):
            raise HTTPException(409, "存在结果未确认的调用，请管理员先核对账单")
        values = dict(status="queued", cycle=Article.cycle + 1, error="", simulate_failure=False,
                      lease="", lease_until=0, node="writing" if rewriting else row.node)
        if rewriting:
            values.update(version=Article.version + 1, instruction=body.instruction, title="", body="")
        # 即使 SQLite 没有行级 FOR UPDATE，也要由最后一次写操作复核版本、状态和执行轮次。
        changed = session.scalar(update(Article).where(
            Article.shop_id == me.shop_id, Article.id == key, Article.version == body.version,
            Article.cycle == row.cycle, Article.status.in_(allowed),
        ).values(**values).returning(Article).execution_options(populate_existing=True))
        if not changed:
            raise HTTPException(409, "任务已由其他人处理")
        if session.scalar(select(Illustration.id).where(
            Illustration.shop_id == me.shop_id, Illustration.article_id == key, Illustration.version == body.version,
            Illustration.sending != "", Illustration.send_until > time.time()).limit(1)):
            raise HTTPException(409, "稿件正在送审，请稍后重试")
        budget(session, me.shop_id)
        event(session, changed, "queued", "已保留选题，准备改写" if rewriting else "已从失败步骤恢复")
        audit(session, me, "studio.rewrite" if rewriting else "studio.resume", key,
              {"version": changed.version, "request_id": changed.request_id})
        return snapshots(session, [changed])[0]


def snapshot(shop: str, key: str) -> dict:
    """读取最新快照；shop、key 为店与文章 str，返回 dict，无权抛 404。"""
    with SessionLocal() as session:
        return snapshots(session, [article_for(session, shop, key)])[0]


async def wait_for_result(shop: str, row: dict, wait: bool) -> dict:
    """复用后台执行结果；shop 为店 str，row 为快照 dict，wait 为等待 bool，返回快照 dict，等待超时抛 504 且不取消工作。"""
    deadline = time.monotonic() + 240
    while wait and row["status"] in ("queued", "running"):
        if time.monotonic() >= deadline:
            raise HTTPException(504, "任务仍在后台执行，请按原请求编号查询")
        await asyncio.sleep(0.08)
        row = await asyncio.to_thread(snapshot, shop, row["id"])
    return row


def database_ready() -> bool:
    """探测业务库连接；无参数，返回可用性 bool，数据库异常交由健康端点降级处理。"""
    with SessionLocal() as session:
        session.execute(select(Article.id).limit(1))
        return True


@router.get("/studio/health")
async def health(request: Request, me: Actor = Depends(read)) -> dict:
    """检查业务库、检查点、消费者和配置；request 为 Request，me 为 Actor，返回状态 dict，探测失败报告未就绪。"""
    ready = getattr(request.app.state, "studio_ready", False) and all(
        not task.done() for task in request.app.state.studio_workers)
    model = image = "invalid"
    try:
        model, image = modes()
        if ready:
            async with asyncio.timeout(3):
                ready = await asyncio.to_thread(database_ready)
                await request.app.state.studio_saver.aget_tuple(
                    {"configurable": {"thread_id": f"{me.shop_id}/health"}})
        if model == "openai":
            endpoint(False)
            ready = ready and bool(os.getenv("OPENAI_MODEL") or (
                os.getenv("STUDIO_LITE_MODEL") and os.getenv("STUDIO_PRO_MODEL")))
        if model in {"cli", "appkey"}:
            shared_mode(model)
            shared_timeout(model)
        if image == "openai":
            endpoint(True)
        if model == "gateway":
            cfg = json.loads(os.getenv("ATLAS_PEERS_JSON", "{}"))["atlas-gateway"][me.shop_id]
            ready = ready and bool(cfg["url"] and cfg["token"])
    except Exception:
        # 不把连接串、凭据或驱动异常拼入健康响应。
        ready = False
    channels = circuits.health(me.shop_id)
    if (model != "offline" and channels["model"] == "open") or (image != "offline" and channels["image"] == "open"):
        ready = False
    return {"ready": ready, "model": model, "image": image, "checkpoint": checkpoint_url()[0],
            "parallelism": PARALLELISM, "circuits": channels}


def accepting(request: Request) -> None:
    """在应用关闭期间停止接收生成请求；request 为 Request，返回 None，关停中抛 503。"""
    if not getattr(request.app.state, "studio_ready", False):
        raise HTTPException(503, "创作服务未就绪，请稍后重试")


@router.post("/articles", dependencies=[Depends(accepting)])
async def create(request: Request, body: Brief, wait: bool = False, me: Actor = Depends(write)) -> dict:
    """提交创作；request 为 Request，body 为 Brief，wait 为同步等待 bool，me 为 Actor，返回文章 dict，重复冲突、超额或超时抛 HTTPException。"""
    row = await asyncio.to_thread(enqueue, me, body, request.state.request_id)
    return await wait_for_result(me.shop_id, row, wait)


@router.get("/articles")
def listing(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=1_000_000),
            me: Actor = Depends(read), session: Session = Depends(db)) -> dict:
    """分页查看本店稿件；limit、offset 为页长和偏移 int，me 为 Actor，session 为 Session，返回 dict，数据库异常向上传递。"""
    total = session.scalar(select(func.count()).select_from(Article).where(Article.shop_id == me.shop_id))
    rows = session.scalars(select(Article).where(Article.shop_id == me.shop_id)
                           .order_by(Article.created_at.desc(), Article.id).limit(limit).offset(offset)).all()
    return {"items": snapshots(session, list(rows)), "total": total}


@router.get("/articles/{key}")
def detail(key: str, me: Actor = Depends(read)) -> dict:
    """查看创作结果；key 为文章 str，me 为 Actor，返回 dict，不存在或跨店抛 404。"""
    return snapshot(me.shop_id, key)


@router.post("/articles/{key}/resume", dependencies=[Depends(accepting)])
async def resume(key: str, body: Revision, wait: bool = False, me: Actor = Depends(write)) -> dict:
    """恢复失败任务；key 为文章 str，body 为 Revision，wait 为等待 bool，me 为 Actor，返回 dict，无权、冲突或超时抛 HTTPException。"""
    return await wait_for_result(me.shop_id, await asyncio.to_thread(revise, me, key, body), wait)


@router.post("/articles/{key}/rewrite", dependencies=[Depends(accepting)])
async def rewrite(key: str, body: Rewrite, wait: bool = False, me: Actor = Depends(write)) -> dict:
    """要求改写；key 为文章 str，body 为 Rewrite，wait 为等待 bool，me 为 Actor，返回 dict，无权、冲突或超时抛 HTTPException。"""
    return await wait_for_result(me.shop_id, await asyncio.to_thread(revise, me, key, body), wait)


@router.get("/articles/{key}/images/{image_id}")
def download(key: str, image_id: str, me: Actor = Depends(read), session: Session = Depends(db)) -> Response:
    """预览本店配图；key、image_id 为文章和图 str，me 为 Actor，session 为 Session，返回 PNG Response，越权抛 404。"""
    png = session.scalar(select(Illustration.png).where(
        Illustration.shop_id == me.shop_id, Illustration.article_id == key, Illustration.id == image_id))
    if png is None:
        raise HTTPException(404, "配图不存在或不可访问")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/articles/{key}/history")
def history(key: str, me: Actor = Depends(read), session: Session = Depends(db)) -> dict:
    """回看事件和版本；key 为文章 str，me 为 Actor，session 为 Session，返回 dict，越权抛 404。"""
    article_for(session, me.shop_id, key)
    events = session.scalars(select(Event).where(Event.shop_id == me.shop_id, Event.article_id == key).order_by(Event.seq))
    drafts = session.scalars(select(Draft).where(Draft.shop_id == me.shop_id, Draft.article_id == key)
                             .order_by(Draft.version.desc()))
    return {"events": [event_view(e) for e in events],
            "versions": [fields(d, "version title body topic instruction created_at") for d in drafts]}


def page(shop: str, key: str, cursor: int) -> tuple[list[dict], bool]:
    """读取某轮事件并投影可见终态；shop、key 为店与文章 str，cursor 为已读序号 int，返回列表和结束 bool，越权抛 404。"""
    with SessionLocal() as session:
        row = article_for(session, shop, key)
        events = session.scalars(select(Event).where(
            Event.shop_id == shop, Event.article_id == key, Event.seq > cursor, Event.cycle == row.cycle,
        ).order_by(Event.seq).limit(128)).all()
        result = []
        for item in events:
            entry = event_view(item)
            if item.type in ("done", "failed"):
                # 终态可能恰好在首次读文章后提交。刷新当前行，防止把 running 附在 done 上。
                session.refresh(row)
                if row.cycle != item.cycle:
                    return [], False
                entry["article"] = snapshots(session, [row])[0]
            result.append(entry)
        return result, row.status in ("completed", "failed") and len(events) < 128


@router.get("/articles/{key}/events")
async def stream(request: Request, key: str, after: int = Query(0, ge=0, le=2**63 - 1),
                 last_event_id: int = Header(0, ge=0, le=2**63 - 1), me: Actor = Depends(read)) -> StreamingResponse:
    """按游标续读；request 为 Request，key 为文章 str，after、last_event_id 为序号 int，me 为 Actor，返回 StreamingResponse，无权抛 404。"""
    cursor = max(after, last_event_id)
    initial = await asyncio.to_thread(page, me.shop_id, key, cursor)

    async def frames() -> AsyncIterator[str]:
        """按需读取已提交的事件；无参数，产出 SSE str，断连自然退出，查询异常向上传递。"""
        seen, batch = cursor, initial
        ping = time.monotonic()
        while not await request.is_disconnected():
            items, end = batch
            for item in items:
                seen = item["seq"]
                yield f"id: {seen}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            if end:
                return
            if time.monotonic() - ping >= 12:
                yield ": keep-alive\n\n"
                ping = time.monotonic()
            if len(items) < 128:
                await asyncio.sleep(0.1)
            batch = await asyncio.to_thread(page, me.shop_id, key, seen)

    return StreamingResponse(frames(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def lock_version(session: Session, me: Actor, key: str, version: int) -> Article:
    """锁定待送审版本；session 为 Session，me 为 Actor，key 为文章 str，version 为版本 int，返回 Article，未完成或过期抛 409。"""
    row = session.scalar(update(Article).where(
        Article.shop_id == me.shop_id, Article.id == key, Article.version == version,
        Article.status == "completed",
    ).values(updated_at=Article.updated_at).returning(Article))
    if row is None:
        article_for(session, me.shop_id, key)
        raise HTTPException(409, "只可选用当前已完成的版本")
    return row


def reserve_selection(me: Actor, key: str, body: Selection, token: str) -> list[str]:
    """全量核对勾选范围并预占未送审图片；me 为 Actor，key、token 为文章及租约 str，body 为 Selection，返回图号列表，越权或竞争失败抛 HTTPException。"""
    ids = set(body.image_ids)
    if len(ids) != len(body.image_ids) or any(len(i) > 80 for i in ids):
        raise HTTPException(422, "请勿重复选择或使用无效的图片编号")
    with SessionLocal.begin() as session:
        row = lock_version(session, me, key, body.version)
        images = session.scalars(select(Illustration).where(
            Illustration.shop_id == me.shop_id, Illustration.article_id == key, Illustration.version == body.version,
            Illustration.id.in_(ids)).order_by(Illustration.position)).all()
        if len(images) != len(ids):
            raise HTTPException(404, "所选配图不属于本店当前版本")
        pending = []
        for image in images:
            if image.asset_id:
                continue
            if image.sending and image.send_until > time.time():
                raise HTTPException(409, "所选配图正在送审")
            # 首次确认的维护人是来源元数据的一部分，响应丢失后的重放不得改名。
            image.maintainer = image.maintainer or me.name[:60]
            image.sending, image.send_until = token, time.time() + 120
            pending.append(image.id)
        if pending:
            audit(session, me, "studio.select", key, {"version": row.version, "images": pending, "request_id": row.request_id})
        return pending


def send_image(me: Actor, key: str, version: int, image_id: str, token: str) -> None:
    """将一张已确认的 PNG 送入 P08；me 为 Actor，key、image_id、token 为 str，version 为 int，返回 None，失权或服务异常抛 HTTPException。"""
    with SessionLocal() as session:
        row = article_for(session, me.shop_id, key)
        image = session.scalar(select(Illustration).options(undefer(Illustration.png)).where(
            Illustration.shop_id == me.shop_id, Illustration.article_id == key, Illustration.version == version,
            Illustration.id == image_id, Illustration.sending == token, Illustration.send_until > time.time()))
        if not image or row.version != version or row.status != "completed":
            raise HTTPException(409, "配图状态已改变，请刷新")
        data = {"source": "P07", "external_id": f"{key}:v{version}:p{image.position}",
                "product_id": row.product_id, "title": image.caption[:100], "owner": row.author_name[:60],
                "maintainer": image.maintainer, "category": "旅行图文",
                "description": row.body, "retrieval_text": f"{row.topic} {image.caption}"}
        files = {"file": (f"travel-{image.position}.png", image.png, "image/png")}
    # 网络请求期间不占用数据库连接。远端以稳定来源去重，解决已经接收但回执丢失的窗口。
    try:
        response = peer("atlas-assets", me, "POST", "/api/assets/import", data=data, files=files, timeout=15)
        if not response.is_success:
            raise HTTPException(503, f"素材库返回 HTTP {response.status_code}，请检查服务配置和来源版本")
        result = response.json()
        target = result["id"]
        if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", target):
            raise ValueError("无效来源标识")
        if any(field in result and result[field] != data[field] for field in ("source", "external_id", "product_id")):
            raise ValueError("素材来源不一致")
    except (ValueError, KeyError, TypeError):
        raise HTTPException(503, "素材库回执无法确认，请按原选择重试") from None
    with SessionLocal.begin() as session:
        row = lock_version(session, me, key, version)
        ok = session.execute(update(Illustration).where(
            Illustration.shop_id == me.shop_id, Illustration.article_id == key, Illustration.version == version,
            Illustration.id == image_id, Illustration.sending == token, Illustration.asset_id.is_(None),
        ).values(asset_id=target, sending="", send_until=0))
        if ok.rowcount != 1:
            raise HTTPException(409, "送审状态已改变，请刷新")
        event(session, row, "adopted", f"第 {image.position} 张配图已送至素材库", "images")
        audit(session, me, "studio.adopt", key, {"image_id": image_id, "asset_id": target, "version": version,
                                                "request_id": row.request_id})


@router.post("/articles/{key}/adopt")
def adopt(key: str, body: Selection, me: Actor = Depends(write)) -> dict:
    """确认选图；key 为文章 str，body 为 Selection，me 为 Actor，返回最新快照 dict，越权、冲突或上游失败抛 HTTPException。"""
    token = uid()
    ids = reserve_selection(me, key, body, token)
    try:
        for image_id in ids:
            send_image(me, key, body.version, image_id, token)
    finally:
        if ids:
            with SessionLocal.begin() as session:
                session.execute(update(Illustration).where(
                    Illustration.shop_id == me.shop_id, Illustration.article_id == key,
                    Illustration.version == body.version, Illustration.sending == token,
                ).values(sending="", send_until=0))
    return snapshot(me.shop_id, key)


@router.post("/articles/{key}/calls/{call_id}/settle")
def settle(key: str, call_id: str, body: Settlement, me: Actor = Depends(require())) -> dict:
    """管理员按凭证核账；key、call_id 为文章及调用 str，body 为 Settlement，me 为 Actor，返回快照 dict，无权或重复确认抛 HTTPException。"""
    with SessionLocal.begin() as session:
        article_for(session, me.shop_id, key)
        changed = session.execute(update(Call).where(
            Call.shop_id == me.shop_id, Call.article_id == key, Call.request_id == call_id,
            Call.version == body.version, Call.status != "running", Call.billing.in_(("pending", "estimated")),
        ).values(billing="confirmed", cost_cents=body.cost_cents, provider_id=body.reference))
        if changed.rowcount != 1:
            raise HTTPException(409, "没有可核对的已结束调用")
        audit(session, me, "studio.settle", key, {"request_id": call_id, "version": body.version,
                                                 "cost_cents": body.cost_cents})
    return snapshot(me.shop_id, key)

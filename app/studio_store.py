"""工作室的持久化边界。数据库同时承担任务队列、计费凭证和事件回放。"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import Index, LargeBinary, Text, UniqueConstraint, select, tuple_
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import Base


def uid() -> str:
    """生成不可预测的业务标识；无参数，返回 str，系统随机源异常向上传递。"""
    return str(uuid4())


def stamp() -> str:
    """读取当前 UTC 时间；无参数，返回 ISO 格式 str，系统时钟错误向上传递。"""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Article(Base):
    """表示一篇文章的当前快照、幂等输入与唯一执行租约，历史版本另行保留。"""

    __tablename__ = "studio_articles"
    __table_args__ = (
        UniqueConstraint("shop_id", "request_id"),
        Index("ix_studio_queue", "status", "lease_until", "created_at"),
        Index("ix_studio_recent", "shop_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    author: Mapped[str]
    author_name: Mapped[str]
    request_id: Mapped[str]
    fingerprint: Mapped[str]
    brief: Mapped[str] = mapped_column(Text)
    product_id: Mapped[str]
    product_name: Mapped[str] = mapped_column(default="")
    product_details: Mapped[str] = mapped_column(Text, default="")
    image_brief: Mapped[str] = mapped_column(Text, default="")
    purpose: Mapped[str] = mapped_column(default="guide")
    demo: Mapped[bool] = mapped_column(default=True)
    tone: Mapped[str]
    image_count: Mapped[int]
    complexity: Mapped[str]
    model_mode: Mapped[str]
    image_mode: Mapped[str]
    simulate_failure: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=1)
    cycle: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(default="queued")
    node: Mapped[str] = mapped_column(default="workflow")
    topic: Mapped[str] = mapped_column(default="")
    title: Mapped[str] = mapped_column(default="")
    body: Mapped[str] = mapped_column(Text, default="")
    from_version: Mapped[int | None]
    from_node: Mapped[str] = mapped_column(default="")
    instruction: Mapped[str] = mapped_column(default="")
    error: Mapped[str] = mapped_column(default="")
    lease: Mapped[str] = mapped_column(default="")
    lease_until: Mapped[float] = mapped_column(default=0.0)
    created_at: Mapped[str] = mapped_column(default=stamp)
    updated_at: Mapped[str] = mapped_column(default=stamp)


class Draft(Base):
    """写作完成即保存不可变稿件，允许配图失败后独立复核文稿。"""

    __tablename__ = "studio_drafts"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    article_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    topic: Mapped[str]
    body: Mapped[str] = mapped_column(Text)
    from_version: Mapped[int | None]
    from_node: Mapped[str] = mapped_column(default="")
    instruction: Mapped[str]
    created_at: Mapped[str] = mapped_column(default=stamp)


class Illustration(Base):
    """按店、文章、版本、顺序唯一保存规范化 PNG，保留选用人及 P08 回执。"""

    __tablename__ = "studio_illustrations"
    __table_args__ = (UniqueConstraint("shop_id", "article_id", "version", "position"),)
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    article_id: Mapped[str]
    version: Mapped[int]
    position: Mapped[int]
    caption: Mapped[str]
    png: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    asset_id: Mapped[str | None]
    origin: Mapped[str] = mapped_column(default="legacy")
    adopted_by: Mapped[str] = mapped_column(default="")
    adopted_at: Mapped[str] = mapped_column(default="")
    maintainer: Mapped[str] = mapped_column(default="")
    sending: Mapped[str] = mapped_column(default="")
    send_until: Mapped[float] = mapped_column(default=0.0)


class Call(Base):
    """每次实际调用先记账后发送，崩溃期间未结算的调用必须人工确认费用。"""

    __tablename__ = "studio_calls"
    __table_args__ = (Index("ix_studio_call", "shop_id", "article_id", "version", "node", "position"),)
    request_id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    article_id: Mapped[str]
    version: Mapped[int]
    node: Mapped[str]
    position: Mapped[int]
    attempt: Mapped[int]
    model: Mapped[str]
    mode: Mapped[str]
    status: Mapped[str] = mapped_column(default="running")
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    elapsed_ms: Mapped[int] = mapped_column(default=0)
    cost_cents: Mapped[int | None]
    billing: Mapped[str] = mapped_column(default="pending")
    pricing_version: Mapped[str]
    provider_id: Mapped[str] = mapped_column(default="")
    settlement_reference: Mapped[str] = mapped_column(default="")
    acknowledged_by: Mapped[str] = mapped_column(default="")
    acknowledged_at: Mapped[str] = mapped_column(default="")
    settled_by: Mapped[str] = mapped_column(default="")
    settled_at: Mapped[str] = mapped_column(default="")
    original_cents: Mapped[int | None]
    first_token_ms: Mapped[int | None]
    routing_reason: Mapped[str] = mapped_column(default="")
    error: Mapped[str] = mapped_column(default="")
    created_at: Mapped[str] = mapped_column(default=stamp)


class Event(Base):
    """持久化 SSE 游标，按执行轮次区分同一版本的失败和后续恢复。"""

    __tablename__ = "studio_events"
    __table_args__ = (Index("ix_studio_stream", "shop_id", "article_id", "seq"),)
    seq: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    shop_id: Mapped[str]
    article_id: Mapped[str]
    cycle: Mapped[int]
    version: Mapped[int]
    type: Mapped[str]
    node: Mapped[str]
    message: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(default="snapshot")
    created_at: Mapped[str] = mapped_column(default=stamp)


class Budget(Base):
    """按店共享一分钟入队计数，在数据库内限制多进程并发提交。"""

    __tablename__ = "studio_budget"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    window: Mapped[int]
    used: Mapped[int]


def article_for(session: Session, shop: str, key: str, lock: bool = False) -> Article:
    """按店定位文章；session 为 Session，shop、key 为店及文章 str，lock 为行锁 bool；返回 Article，无权或不存在抛 404。"""
    query = select(Article).where(Article.shop_id == shop, Article.id == key)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "文章不存在或不可访问")
    return row


def event(session: Session, row: Article, kind: str, message: str, node: str = "", source: str = "snapshot") -> None:
    """为当前事务追加事件；session 为 Session，row 为 Article，kind、message、node、source 为类型、可见消息、步骤和来源 str；返回 None，数据库错误随提交抛出。"""
    row.updated_at = stamp()
    session.add(Event(shop_id=row.shop_id, article_id=row.id, cycle=row.cycle, version=row.version,
                      type=kind, message=message, node=node or row.node, source=source))


def fields(row: object, names: str) -> dict:
    """选取允许公开的字段；row 为 ORM 对象，names 为空格分隔 str；返回 dict，字段不存在抛 AttributeError。"""
    return {key: getattr(row, key) for key in names.split()}


def event_view(row: Event) -> dict:
    """序列化可重放事件；row 为 Event，返回 dict，无额外异常。"""
    return fields(row, "seq type node message version created_at source")


def image_view(image: Illustration) -> dict:
    """投影已鉴权的图片；image 为 Illustration，返回带来源和采用凭证的 dict，无额外异常。"""
    return {**fields(image, "id position caption asset_id origin adopted_by adopted_at"),
            "url": f"/api/articles/{image.article_id}/images/{image.id}"}


def needs_ack(call: Call) -> bool:
    """判断失败调用是否已产生需知悉的金额；call 为 Call，返回 bool，无额外异常。"""
    return (call.status in ("failed", "interrupted") and (call.cost_cents or 0) > 0
            and call.billing in ("estimated", "confirmed") and not call.settlement_reference and not call.acknowledged_at)


def snapshots(session: Session, rows: list[Article], admin: bool = False) -> list[dict]:
    """批量构造当前店的成品；session 为 Session，rows 为同店 Article 列表，admin 为是否显示核账凭证的 bool；返回字典列表，混店抛 ValueError，查询异常向上传递。"""
    if not rows:
        return []
    shop = rows[0].shop_id
    if any(row.shop_id != shop for row in rows):
        raise ValueError("文章列表不允许跨店")
    articles = {}
    for row in rows:
        data = fields(row, "id request_id brief product_id tone image_count complexity version status node instruction "
                           "topic title body error created_at updated_at model_mode image_mode "
                           "product_name product_details image_brief purpose from_version from_node demo")
        data["stream_mode"] = "live" if row.model_mode == "stream" else "snapshot"
        data["image_origin"] = "provider" if row.image_mode == "openai" else "local"
        articles[row.id] = dict(data, images=[], metrics=[], cost_cents=0, currency="USD", pending_costs=0,
                                confirmed_cents=0, estimated_cents=0, charge_review_ids=[])
    # 仅按本页的精确版本取图。历史图的二进制列延迟加载，避免列表随图数膨胀。
    keys = [(row.id, row.version) for row in rows]
    images = select(Illustration).where(
        Illustration.shop_id == shop, tuple_(Illustration.article_id, Illustration.version).in_(keys)
    ).order_by(Illustration.position)
    for image in session.scalars(images):
        data = articles[image.article_id]
        data["images"].append(image_view(image))
        if image.origin == "legacy":
            data["image_origin"] = "legacy"
    calls = select(Call).where(Call.shop_id == shop, Call.article_id.in_(list(articles))).order_by(Call.created_at)
    for call in session.scalars(calls):
        data = articles[call.article_id]
        metric = fields(call, "request_id version node position model mode attempt status "
                              "input_tokens output_tokens elapsed_ms cost_cents billing "
                              "pricing_version provider_id error created_at first_token_ms routing_reason "
                              "original_cents settled_at acknowledged_by acknowledged_at")
        metric["stream_mode"] = "live" if call.mode == "stream" else "snapshot"
        if admin:
            metric.update(fields(call, "settlement_reference settled_by"))
        if call.billing in ("confirmed", "estimated"):
            data[call.billing + "_cents"] += call.cost_cents or 0
        if needs_ack(call) and call.version == data["version"]:
            data["charge_review_ids"].append(call.request_id)
        metric["usage_known"] = call.input_tokens + call.output_tokens > 0
        data["metrics"].append(metric)
        data["cost_cents"] += call.cost_cents or 0
        data["pending_costs"] += int(call.billing == "pending")
    return list(articles.values())

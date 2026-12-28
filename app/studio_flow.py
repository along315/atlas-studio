"""可恢复的 LangGraph 创作管道与数据库租约工作进程。"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator, TypedDict

from fastapi import FastAPI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from . import studio_adapters as adapters, studio_stream
from .core import Account, Actor, SessionLocal, URL, audit
from .studio_adapters import ProviderError, Receipt, Result, circuits
from .studio_store import Article, Call, Draft, Event, Illustration, event, fields, needs_ack, uid

log = logging.getLogger("atlas.studio")
LEASE_SECONDS = 90
RETRY_SECONDS = (1, 2, 4)
PARALLELISM = max(1, min(6, int(os.getenv("STUDIO_PARALLELISM", "3"))))
WORKERS = max(1, min(8, int(os.getenv("STUDIO_WORKERS", "2"))))


class LeaseLost(Exception):
    """旧执行者在租约撤销后只能退出，不得推进图或改写新执行者的结果。"""


class State(TypedDict, total=False):
    """父子图共享可序列化的文案和阶段，二进制产物、密钥及身份留在图外。"""

    stage: str
    subject: str
    headline: str
    content: str
    produced: list[int]


def checkpoint_url() -> tuple[str, str]:
    """归一化检查点连接；无参数，返回适配器名、连接串组成的 str 元组，不支持的驱动抛 ValueError。"""
    url = make_url(os.getenv("STUDIO_CHECKPOINT_URL") or URL)
    if url.get_backend_name() == "postgresql":
        return "postgresql", url.set(drivername="postgresql").render_as_string(hide_password=False)
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        path = url.database if os.getenv("STUDIO_CHECKPOINT_URL") else url.database + ".studio-checkpoints"
        return "sqlite", path
    raise ValueError("检查点需配置 PostgreSQL 或持久化 SQLite 文件")


@asynccontextmanager
async def checkpointer() -> AsyncIterator[BaseCheckpointSaver]:
    """按部署配置启动并关闭持久化检查点；无参数，产出 BaseCheckpointSaver，连接或迁移失败向上传递。"""
    kind, dsn = checkpoint_url()
    if kind == "sqlite":
        async with AsyncSqliteSaver.from_conn_string(dsn) as saver:
            await saver.setup()
            yield saver
    else:
        async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
            # setup 会在迁移表里登记版本。多实例启动时先串行化，避免重复插入同一版本。
            await saver.conn.execute("SELECT pg_advisory_lock(7367007)")
            try:
                await saver.setup()
            finally:
                await saver.conn.execute("SELECT pg_advisory_unlock(7367007)")
            yield saver


@dataclass(frozen=True)
class Job:
    """持有一次领取的只读快照与随机租约，所有副作用必须先校验该租约。"""

    key: str
    version: int
    lease: str
    me: Actor
    root: str
    context: dict

    def own(self, session: Session) -> Article:
        """原子验证店、版本和未到期租约；session 为 Session，返回锁定的 Article，已失权抛 LeaseLost。"""
        now = time.time()
        row = session.scalar(update(Article).where(
            Article.id == self.key, Article.shop_id == self.me.shop_id, Article.version == self.version,
            Article.status == "running", Article.lease == self.lease, Article.lease_until > now,
        ).values(lease_until=now + LEASE_SECONDS).returning(Article))
        if row is None:
            raise LeaseLost
        return row

    def pulse(self) -> None:
        """刷新长任务的有效期；无参数，返回 None，已被抢占时抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            self.own(session)

    def progress(self, node: str, kind: str, message: str) -> None:
        """追加节点或重试状态；node、kind、message 为节点、类型与说明 str，返回 None，丢租抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            row = self.own(session)
            if kind == "start":
                row.node = node
            event(session, row, kind, message, node)

    def existing(self, node: str, position: int) -> dict | None:
        """查询成功产物；node 为步骤 str，position 为图序 int，返回结果 dict 或 None，丢租抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            row = self.own(session)
            if node == "topic" and row.topic:
                return {"topic": row.topic}
            if node == "writing" and row.body:
                return {"title": row.title, "body": row.body}
            if node == "images" and session.scalar(select(Illustration.id).where(
                Illustration.shop_id == row.shop_id, Illustration.article_id == row.id,
                Illustration.version == row.version, Illustration.position == position,
            )):
                return {"position": position}
            return None

    def live_delta(self, key: str, fragment: str, elapsed: int) -> None:
        """保存模型增量。key 为调用号 str，fragment 为安全正文 str，elapsed 为累计毫秒 int，返回 None，失去租约或调用权抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            row = self.own(session)
            call = session.scalar(select(Call).where(
                Call.shop_id == row.shop_id, Call.article_id == row.id, Call.version == row.version,
                Call.node == "writing", Call.request_id == key, Call.status == "running"))
            if call is None:
                raise LeaseLost
            if call.first_token_ms is None:
                call.first_token_ms = elapsed
            event(session, row, "text", fragment, "writing", source="live")

    def text_events(self) -> None:
        """兼容非流式服务的完整终稿事件；无参数，返回 None，重复投影会跳过，丢租抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            row = self.own(session)
            if not row.body or session.scalar(select(Event.seq).where(
                Event.shop_id == row.shop_id, Event.article_id == row.id,
                Event.version == row.version, Event.cycle == row.cycle, Event.type == "text",
            ).limit(1)):
                return
            # 非流式来源只发送一条终稿事件，不把完整文本切片模拟模型增量。
            event(session, row, "text", row.body, "writing", source="snapshot")

    def finish(self, status: str, reason: str = "") -> None:
        """提交终态和同事务审计；status、reason 为状态及安全原因 str，返回 None，租约失效抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            row = self.own(session)
            if status == "completed":
                count = session.scalar(select(func.count()).select_from(Illustration).where(
                    Illustration.shop_id == row.shop_id, Illustration.article_id == row.id,
                    Illustration.version == row.version))
                if count != row.image_count or not row.body or not row.topic:
                    raise ProviderError("产物不完整，请从检查点恢复")
                row.node = "workflow"
            else:
                # 写入回执时若数据库暂时失败，不能留下无法由管理员核账的永久运行中记录。
                interrupt_calls(session, row)
            row.status, row.error, row.lease, row.lease_until = status, reason, "", 0
            kind = {"completed": "done", "failed": "failed", "queued": "queued"}[status]
            event(session, row, kind, reason or ("已保存进度，等待继续" if status == "queued" else "图文已完成"))
            audit(session, self.me, f"studio.{status}", row.id,
                  {"request_id": self.root, "version": self.version, "node": row.node})


def interrupt_calls(session: Session, row: Article) -> None:
    """封存中断的调用；session 为事务 Session，row 为锁定的 Article，返回 None，数据库异常向上传递。"""
    for call in session.scalars(select(Call).where(
        Call.article_id == row.id, Call.shop_id == row.shop_id, Call.version == row.version, Call.status == "running"
    )):
        if call.first_token_ms is not None:
            event(session, row, "reset", "上次生成中断，预览已撤回", "writing")
        call.status = "interrupted"
        call.error = "执行中断，未收到完整回执"
        if call.mode == "offline":
            call.billing, call.cost_cents = "offline", 0


def claim() -> Job | None:
    """领取待处理或已过期任务；无参数，返回 Job 或 None，数据库异常向上传递。"""
    now = time.time()
    eligible = or_(Article.status == "queued", and_(Article.status == "running", Article.lease_until <= now))
    with SessionLocal.begin() as session:
        candidate = session.execute(select(Article.id, Article.shop_id).where(eligible)
                                    .order_by(Article.created_at).limit(1)).first()
        if not candidate:
            return None
        # 竞争者可能同时读到同一行，最终 UPDATE 必须复核完整领取条件。
        row = session.scalar(update(Article).where(
            Article.id == candidate.id, Article.shop_id == candidate.shop_id, eligible,
        ).values(lease=uid(), lease_until=now + LEASE_SECONDS, status="running").returning(Article))
        if row is None:
            return None
        interrupt_calls(session, row)
        # 已记账的失败与任务终态之间存在崩溃窗口，旧租约接管也必须执行费用保护。
        session.flush()
        failed = session.scalars(select(Call).where(
            Call.article_id == row.id, Call.shop_id == row.shop_id, Call.version == row.version,
            Call.status.in_(("failed", "interrupted"))))
        if any(needs_ack(call) or call.billing == "pending" for call in failed):
            row.status, row.lease, row.lease_until = "failed", "", 0
            row.error = "上次调用费用待核对或确认，请查看账本"
            event(session, row, "failed", row.error)
            return None
        user = session.scalar(select(Account).where(Account.id == row.author, Account.shop_id == row.shop_id,
                                                     Account.enabled.is_(True), Account.role.in_(("operator", "admin"))))
        if not user:
            row.status, row.lease, row.lease_until = "failed", "", 0
            row.error = "创作者权限已失效，请联系管理员"
            event(session, row, "failed", row.error)
            return None
        me = Actor(user.id, user.role, user.shop_id, user.name)
        context = fields(row, "brief tone complexity image_count product_id instruction topic title body "
                              "simulate_failure model_mode image_mode product_name product_details "
                              "image_brief purpose from_version from_node demo")
        previous = session.get(Draft, (row.shop_id, row.id, row.from_version or row.version - 1))
        context["previous"] = previous.body if previous else ""
        try:
            adapters.preflight(row.model_mode, row.image_mode, context)
        except ProviderError as exc:
            row.status, row.lease, row.lease_until, row.error = "failed", "", 0, str(exc)
            event(session, row, "failed", row.error)
            return None
        event(session, row, "start", "已取得执行权，核对检查点", "workflow")
        return Job(row.id, row.version, row.lease, me, row.request_id, context)


@dataclass(frozen=True)
class MetricsContext:
    """把调用、用量、时延及结果绑定到同一个持久化请求号，避免产物与计费分别落库。"""

    job: Job
    node: str
    position: int
    model: str
    mode: str
    caption: str

    def begin(self) -> str:
        """发送前写入独立请求记录；无参数，返回请求编号 str，待核账抛 ProviderError，丢租抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            row = self.job.own(session)
            match = (Call.shop_id == row.shop_id, Call.article_id == row.id, Call.version == row.version,
                     Call.node == self.node, Call.position == self.position)
            if session.scalar(select(Call.request_id).where(*match, Call.billing == "pending").limit(1)):
                raise ProviderError("该步骤上次扣费待核对，管理员核账后再恢复")
            attempts = session.scalar(select(func.count()).select_from(Call).where(*match))
            key = uid()
            price = "offline-v1" if self.mode == "offline" else os.getenv("STUDIO_PRICING_VERSION", "provider-receipt")
            reason = adapters.tier_for(self.node, self.job.context)[1]
            if self.mode in ("cli", "appkey"):
                reason += "，共享通道使用单一模型"
            session.add(Call(request_id=key, routing_reason=reason, article_id=row.id, shop_id=row.shop_id, version=row.version,
                             node=self.node, position=self.position, model=self.model, mode=self.mode,
                             attempt=attempts + 1, pricing_version=price))
            return key

    def end(self, key: str, elapsed: int, result: Result | None, error: ProviderError | None) -> dict:
        """保存回执；key 为调用号 str，elapsed 为毫秒 int，result、error 为可选 Result、ProviderError，返回步骤 dict，丢租抛 LeaseLost。"""
        with SessionLocal.begin() as session:
            row = self.job.own(session)
            call = session.scalar(select(Call).where(
                Call.shop_id == row.shop_id, Call.article_id == row.id, Call.version == row.version,
                Call.request_id == key, Call.status == "running"))
            if call is None:
                raise LeaseLost
            receipt = result.receipt if result else error.receipt
            call.elapsed_ms = elapsed
            call.input_tokens, call.output_tokens = receipt.input_tokens, receipt.output_tokens
            call.cost_cents, call.billing, call.provider_id = receipt.cost_cents, receipt.billing, receipt.provider_id
            if receipt.pricing_version:
                call.pricing_version = receipt.pricing_version
            call.status = "failed" if error else "success"
            call.error = str(error) if error else ""
            log.info("studio request_id=%s call_id=%s version=%d node=%s position=%d status=%s ms=%d billing=%s",
                     self.job.root, key, row.version, self.node, self.position, call.status, elapsed, call.billing)
            if error:
                if call.first_token_ms is not None:
                    event(session, row, "reset", "生成未完成，预览已撤回", "writing")
                return {}
            if self.node == "images":
                session.add(Illustration(shop_id=row.shop_id, article_id=row.id, version=row.version,
                                         origin="local" if self.mode == "offline" else "provider",
                                         position=self.position, caption=self.caption, png=result.data))
                event(session, row, "progress", f"第 {self.position} 张配图已保存", "images")
                return {"position": self.position}
            if self.node == "topic":
                row.topic = result.data["topic"]
                event(session, row, "progress", row.topic, "topic")
            else:
                row.title, row.body = result.data["title"], result.data["body"]
                session.add(Draft(shop_id=row.shop_id, article_id=row.id, version=row.version, topic=row.topic,
                                  from_version=row.from_version, from_node=row.from_node,
                                  title=row.title, body=row.body, instruction=row.instruction))
                event(session, row, "progress", row.title, "writing")
            return result.data

    async def execute(self, context: dict) -> dict:
        """执行单个节点或一幅图；context 为最小输入 dict，返回步骤 dict，永久错误或预算耗尽抛 ProviderError，丢租抛 LeaseLost。"""
        cached = await asyncio.to_thread(self.job.existing, self.node, self.position)
        if cached is not None:
            return cached
        channel = "image" if self.node == "images" else "model"
        tenant = self.job.me.shop_id
        for index in range(len(RETRY_SECONDS) + 1):
            if self.mode != "offline":
                circuits.enter(tenant, channel)
            key = await asyncio.to_thread(self.begin)
            start = time.perf_counter()
            error = result = None
            try:
                if self.mode == "stream":
                    result = await studio_stream.generate(self.node, self.model, key, context, self.job.live_delta)
                else:
                    result = await asyncio.to_thread(adapters.provide, self.job.me, self.mode, self.node,
                                                     self.model, key, context, self.position)
                result = Result(result.data, adapters.priced(result.receipt, self.model, self.node))
            except ProviderError as exc:
                error = exc
            except Exception as exc:
                log.error("studio request_id=%s call_id=%s failure=%s", self.job.root, key, type(exc).__name__)
                error = ProviderError("适配器执行异常", receipt=adapters.OFFLINE if self.mode == "offline" else Receipt())
            elapsed = round((time.perf_counter() - start) * 1000)
            if self.mode != "offline":
                circuits.finish(tenant, channel, error is not None)
            data = await asyncio.to_thread(self.end, key, elapsed, result, error)
            if not error:
                return data
            if not error.retry or error.receipt.billing != "free" or index == len(RETRY_SECONDS):
                raise error
            delay = RETRY_SECONDS[index]
            await asyncio.to_thread(self.job.progress, self.node, "retry", f"{error}，{delay} 秒后重试")
            await asyncio.sleep(delay)
        raise AssertionError("重试循环已耗尽")


class Pipeline:
    """用三个共享状态的 LangGraph 子图组织选题、写作和配图，每次执行独立绑定租约。"""

    def __init__(self, job: Job, slots: asyncio.Semaphore):
        """绑定任务及工作进程图像并发槽；job 为 Job，slots 为 asyncio.Semaphore，返回 None，无额外异常。"""
        self.job = job
        self.slots = slots

    async def invoke(self, node: str, state: State, position: int = 0) -> dict:
        """调用对应通道；node 为节点 str，state 为 State，position 为图序 int，返回产物 dict，失败抛 ProviderError 或 LeaseLost。"""
        context = {**self.job.context, "topic": state.get("subject", ""), "title": state.get("headline", ""),
                   "body": state.get("content", "")}
        mode = context["image_mode"] if position else context["model_mode"]
        caption = ""
        if position:
            # 从当前稿件、用途和画面要求抽取对应段落，避免所有品类复用同一套旅行场景。
            segments = [line.strip() for line in context["body"].splitlines() if line.strip()]
            scene = segments[(position - 1) % len(segments)] if segments else context["title"]
            label = context["product_name"] or context["product_id"]
            caption = f"{label[:38]} · {position} · {scene[:54]}"
            context["caption"] = caption
        model = adapters.route(node, mode, context)
        return await MetricsContext(self.job, node, position, model, mode, caption).execute(context)

    async def choose(self, state: State) -> State:
        """选题子图；state 为 State，返回含主题的 State，调用失败或失租向上传递。"""
        await asyncio.to_thread(self.job.progress, "topic", "start", "正在提炼选题")
        result = await self.invoke("topic", state)
        return {"subject": result["topic"], "stage": "writing"}

    async def write(self, state: State) -> State:
        """写作子图；state 为含主题的 State，返回文稿 State，调用失败或失租向上传递。"""
        await asyncio.to_thread(self.job.progress, "writing", "start", "正在撰写正文")
        result = await self.invoke("writing", state)
        return {"headline": result["title"], "content": result["body"], "stage": "images"}

    async def illustrate(self, state: State) -> State:
        """配图子图；state 为文稿 State，返回含图序的 State，全部请求收敛后再传播首个失败。"""
        await asyncio.to_thread(self.job.progress, "images", "start", "正在生成配图")

        async def one(position: int) -> dict:
            """在共享并发上限内生成一图；position 为 int，返回图序 dict，单图错误交给外层收集。"""
            async with self.slots:
                return await self.invoke("images", state, position)

        # 不能因一张图失败就放弃其他在途调用的记账与落盘。
        results = await asyncio.gather(*(one(i + 1) for i in range(self.job.context["image_count"])),
                                       return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return {"produced": [r["position"] for r in results], "stage": "done"}

    async def run(self, saver: BaseCheckpointSaver) -> None:
        """编译并消费异步图事件；saver 为 BaseCheckpointSaver，返回 None，节点或检查点错误向上传递。"""
        parent = StateGraph(State)
        for key, handler in (("topic", self.choose), ("writing", self.write), ("images", self.illustrate)):
            child = StateGraph(State)
            child.add_node("execute_" + key, handler)
            child.add_edge(START, "execute_" + key)
            child.add_edge("execute_" + key, END)
            parent.add_node(key, child.compile())

        def entry(state: State) -> str:
            """按已持久化的依赖选起点；state 为 State，返回节点名 str，缺少阶段抛 KeyError。"""
            return state["stage"]

        parent.add_conditional_edges(START, entry, {"topic": "topic", "writing": "writing", "images": "images"})
        parent.add_edge("topic", "writing")
        parent.add_edge("writing", "images")
        parent.add_edge("images", END)
        graph = parent.compile(checkpointer=saver)
        job = self.job
        config = {"configurable": {"thread_id": f"{job.me.shop_id}/{job.key}/{job.version}"},
                  "metadata": {"request_id": job.root}}
        saved = await graph.aget_state(config)
        initial = None
        if not saved.values and not saved.next:
            # 版本只继承所选起点之前的依赖，检查点缺失时允许用已提交业务产物重建。
            c = job.context
            stage = "images" if c["body"] else ("writing" if c["topic"] else "topic")
            initial = {"stage": stage, "subject": c["topic"], "headline": c["title"], "content": c["body"]}
        if initial is not None or saved.next:
            async for message in graph.astream_events(initial, config=config, version="v2", durability="sync"):
                if message["event"] == "on_chain_end" and message["name"] == "execute_writing":
                    await asyncio.to_thread(job.text_events)
        # 崩溃可能发生在稿件提交与异步事件送达之间，重放时按版本补齐且不重复。
        await asyncio.to_thread(job.text_events)


async def run_job(job: Job, saver: BaseCheckpointSaver, slots: asyncio.Semaphore) -> None:
    """带续租保护执行任务；job 为 Job，saver 为检查点，slots 为异步信号量；返回 None，关停取消或数据库异常向上传递。"""
    # 模型事件含商品资料，禁止跟随宿主进程的默认遥测凭据把原始提示或正文外发。
    with tracing_context(enabled=False):
        task = asyncio.create_task(Pipeline(job, slots).run(saver))
    try:
        while not task.done():
            done, _ = await asyncio.wait([task], timeout=LEASE_SECONDS / 3)
            if not done:
                await asyncio.to_thread(job.pulse)
        await task
        await asyncio.to_thread(job.finish, "completed")
    except LeaseLost:
        log.warning("studio request_id=%s lease=lost", job.root)
    except asyncio.CancelledError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        try:
            await asyncio.to_thread(job.finish, "queued")
        except LeaseLost:
            pass
        raise
    except Exception as exc:
        log.error("studio request_id=%s failure=%s", job.root, type(exc).__name__)
        reason = str(exc) if isinstance(exc, ProviderError) else "执行异常，请按请求编号检查服务日志后恢复"
        await asyncio.to_thread(job.finish, "failed", reason)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def worker(stop: asyncio.Event, saver: BaseCheckpointSaver, slots: asyncio.Semaphore) -> None:
    """消费持久队列；stop 为关停事件，saver 为检查点，slots 为并发信号量；返回 None，取消时向上传播 CancelledError。"""
    while not stop.is_set():
        try:
            job = await asyncio.to_thread(claim)
            if job:
                await run_job(job, saver, slots)
                continue
        except Exception as exc:
            log.error("studio worker_failure=%s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.25)
        except TimeoutError:
            continue


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """随 FastAPI 启停消费者；app 为应用实例，产出 None，检查点初始化失败抛驱动异常。"""
    async with checkpointer() as saver:
        stop = asyncio.Event()
        slots = asyncio.Semaphore(PARALLELISM)
        tasks = [asyncio.create_task(worker(stop, saver, slots)) for _ in range(WORKERS)]
        app.state.studio_workers = tasks
        app.state.studio_saver = saver
        app.state.studio_ready = True
        try:
            yield
        finally:
            app.state.studio_ready = False
            stop.set()
            # 优先等待完成，超时后释放租约。未返回的外部调用保留待核对凭证。
            _, pending = await asyncio.wait(tasks, timeout=10)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

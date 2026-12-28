"""通过真实登录态、独立 SQLite 与文件检查点验证工作室端到端行为。"""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import domain, studio_adapters as adapters, studio_flow as flow
from app.core import Actor, AuditEvent
from app.studio_store import Article, Illustration


@pytest.fixture(autouse=True)
def isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    """强制离线测试；monkeypatch 为 pytest 环境补丁，返回 None，无额外异常。"""
    monkeypatch.setenv("STUDIO_MODEL_MODE", "offline")
    monkeypatch.setenv("STUDIO_IMAGE_MODE", "offline")
    monkeypatch.delenv("STUDIO_CHECKPOINT_URL", raising=False)
    monkeypatch.delenv("STUDIO_RPM", raising=False)
    monkeypatch.setattr(flow, "circuits", adapters.Circuits())


def generate(client: TestClient, **options: object) -> dict:
    """提交可复现的合成简报；client 为 TestClient，options 为可选字段，返回 dict，失败抛 AssertionError。"""
    request = {"brief": "第一次出行如何整理行李", "image_count": 2, **options}
    response = client.post("/api/articles?wait=true", json=request)
    assert response.status_code == 200, response.text
    return response.json()


def messages(response: httpx.Response) -> list[dict]:
    """解析 SSE 消息；response 为 HTTP 响应，返回事件字典列表，格式错误抛 AssertionError 或 ValueError。"""
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def test_stream_matches_sync_and_cursor(client: TestClient, session: Session) -> None:
    """对照两条输出路径；client 为登录客户端，session 为数据库 Session，返回 None，不一致抛 AssertionError。"""
    body = {"brief": "独自旅行如何准备行李", "image_count": 3, "complexity": "complex"}
    first = client.post("/api/articles", json=body).json()
    assert first["status"] == "queued"
    path = "/api/articles/" + first["id"]
    stream = messages(client.get(path + "/events"))
    final = stream[-1]["article"]
    assert final["status"] == "completed" and final == client.get(path).json()
    assert "".join(e["message"] for e in stream if e["type"] == "text") == final["body"]
    assert [e["seq"] for e in stream] == sorted({e["seq"] for e in stream})
    suffix = messages(client.get(path + "/events?after=0", headers={"Last-Event-ID": str(stream[2]["seq"])}))
    assert suffix == stream[3:]
    assert not messages(client.get(path + "/events", params={"after": stream[-1]["seq"]}))
    second = generate(client, **body)
    assert [second[k] for k in ("version", "topic", "title", "body")] == [final[k] for k in ("version", "topic", "title", "body")]
    assert len(second["images"]) == len(final["images"]) == 3
    assert [i["position"] for i in second["images"]] == [1, 2, 3]
    for one, two in zip(second["images"], final["images"]):
        png = client.get(one["url"])
        assert png.content.startswith(b"\x89PNG") and png.content == client.get(two["url"]).content
        assert "no-store" in png.headers["cache-control"]
    assert session.scalar(select(func.count()).select_from(Illustration)) == 6
    assert [c["model"] for c in final["metrics"][:2]] == ["atlas-copy-lite", "atlas-copy-pro"]
    assert all(c["billing"] == "offline" and c["cost_cents"] == 0 for c in final["metrics"])


def test_process_restart_and_checkpoint_history() -> None:
    """使用两个真实 Python 进程读写同一隔离库；无参数，返回 None，进程失败或重复执行抛测试异常。"""
    # 第一个解释器退出后所有内存对象消失，第二个解释器必须重新打开 SQLite 检查点。
    script = """
import asyncio, json, sys
from app import domain
from app.core import Actor
from app.studio_flow import checkpointer, claim, run_job
me = Actor("operator-a", "operator", "shop-a", "运营")
if sys.argv[1] == "new":
    data = domain.enqueue(me, domain.Brief(brief="首次出行指南", image_count=3, simulate_failure=True), "restart-001")
else:
    data = domain.revise(me, sys.argv[1], domain.Revision(version=1))
async def execute():
    \"\"\"执行一个隔离任务；无参数，返回 None，初始化及数据库异常向上传递。\"\"\"
    async with checkpointer() as saver:
        await run_job(claim(), saver, asyncio.Semaphore(2))
asyncio.run(execute())
print(json.dumps(domain.snapshot("shop-a", data["id"])))
"""
    params = {"capture_output": True, "check": True, "text": True, "timeout": 30}
    first = subprocess.run([sys.executable, "-c", script, "new"], **params)
    failed = json.loads(first.stdout)
    assert failed["status"] == "failed" and len(failed["images"]) == 2
    path = flow.checkpoint_url()[1]
    assert Path(path).is_file()
    with sqlite3.connect(path) as con:
        namespaces = con.execute("SELECT checkpoint_ns FROM checkpoints WHERE thread_id = ?",
                                 (f"shop-a/{failed['id']}/1",)).fetchall()
    assert len(namespaces) >= 5 and any("images" in item[0] for item in namespaces)
    second = subprocess.run([sys.executable, "-c", script, failed["id"]], **params)
    saved = json.loads(second.stdout)
    assert saved["status"] == "completed" and saved["images"][:2] == failed["images"]
    assert len(saved["metrics"]) == len(failed["metrics"]) + 1 == 6
    assert saved["metrics"][-1]["position"] == 3 and saved["metrics"][-1]["attempt"] == 2


def test_rewrite_race_and_lease_recovery(session: Session) -> None:
    """并发领取及旧租约保护；session 为 Session，返回 None，重复领取或越权写入抛 AssertionError。"""
    me = Actor("operator-a", "operator", "shop-a", "运营")
    row = domain.enqueue(me, adapters.Brief(brief="查阅指南", image_count=1), "lease-test")
    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(flow.claim) for _ in range(4)]
        owners = [x.result() for x in futures if x.result()]
    assert len(owners) == 1 and flow.claim() is None
    session.execute(update(Article).where(Article.id == row["id"]).values(lease_until=time.time() - 2))
    session.commit()
    newer = flow.claim()
    assert newer.lease != owners[0].lease
    with pytest.raises(flow.LeaseLost):
        owners[0].finish("failed", "旧处理者越权")
    newer.finish("failed", "可恢复")
    with ThreadPoolExecutor(2) as pool:
        attempts = [pool.submit(domain.revise, me, row["id"], domain.Revision(version=1)) for _ in range(2)]
    assert sum(f.exception() is None for f in attempts) == 1
    assert [f.exception().status_code for f in attempts if f.exception()] == [409]
    assert domain.snapshot(me.shop_id, row["id"])["status"] == "queued"


def test_rbac_rate_idempotence(client: TestClient, visitor_client: TestClient, other_client: TestClient,
                               reviewer_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """检验本店角色、跨店拒绝和请求限额；参数为四个 TestClient 和环境补丁，返回 None，违例抛 AssertionError。"""
    monkeypatch.setenv("STUDIO_RPM", "1")
    req = {"brief": "初次出行的行李清单", "request_id": "same-key-a", "image_count": 1}
    url = "/api/articles"
    with ThreadPoolExecutor(3) as pool:
        futures = [pool.submit(client.post, url, json=req) for _ in range(3)]
        res = [f.result() for f in futures]
    assert {r.status_code for r in res} == {200}
    assert len({r.json()["id"] for r in res}) == 1
    row = generate(client, **req)
    path = url + "/" + row["id"]
    assert client.post(url, json={**req, "brief": "不同主题"}).status_code == 409
    assert client.post(url, json={"brief": "新的稿件"}).status_code == 429
    assert client.get(url).json()["total"] == 1
    assert other_client.get(url).json()["items"] == []
    for resource in (path, path + "/events", path + "/history", row["images"][0]["url"]):
        assert other_client.get(resource).status_code == 404
        assert visitor_client.get(resource).status_code == 403
        assert reviewer_client.get(resource).status_code == 200
    assert reviewer_client.post(path + "/adopt", json={"version": 1, "image_ids": ["id"]}).status_code == 403
    assert visitor_client.post(url, json=req).status_code == 403
    for bad in ({"shop_id": "shop-b"}, {"image_count": 7}, {"image_count": True}, {"brief": "价格USD 2480"},
                {"brief": "合成地址 synthetic@example.invalid"}, {"brief": "请联系 12345678901"}):
        assert client.post(url, json={**req, **bad}).status_code == 422
    assert client.get("/api/studio/health").json()["ready"] is True


def test_selection_delivery_and_replay(client: TestClient, other_client: TestClient,
                                       monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """模拟 P08 接收后丢回执；参数为两店客户端、补丁和 Session，返回 None，来源、权限或幂等错误抛 AssertionError。"""
    received, calls = {}, []

    def receive(service: str, me: Actor, method: str, route: str, **kwargs: object) -> httpx.Response:
        """校验同店多部分请求；service、method、route 为 str，me 为 Actor，kwargs 为请求选项，返回 HTTP 回执，参数不符抛 AssertionError。"""
        assert (service, me.shop_id, method, route) == ("atlas-assets", "shop-a", "POST", "/api/assets/import")
        data, part = kwargs["data"], kwargs["files"]["file"]
        assert data["maintainer"] == "admin-a" and data["source"] == "P07"
        assert data["product_id"] == "TRAVEL-01" and data["external_id"].endswith((":v1:p1", ":v1:p2"))
        assert part[2] == "image/png" and part[1].startswith(b"\x89PNG")
        calls.append(data["external_id"])
        target = received.setdefault(calls[-1], f"asset-{len(received) + 1}")
        if len(calls) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"id": target, "status": "pending", **data})

    monkeypatch.setattr(domain, "peer", receive)
    row = generate(client, image_count=3)
    assert not received
    path = "/api/articles/" + row["id"]
    ids = [item["id"] for item in row["images"]]
    body = {"version": 1, "image_ids": ids[:2]}
    assert other_client.post(path + "/adopt", json=body).status_code == 404
    assert client.post(path + "/adopt", json={**body, "image_ids": [ids[0], "foreign"]}).status_code == 404
    assert not calls
    assert client.post(path + "/adopt", json=body).status_code == 503
    assert [r["asset_id"] for r in client.get(path).json()["images"]] == ["asset-1", None, None]
    for _ in range(2):
        result = client.post(path + "/adopt", json=body)
        assert result.status_code == 200
        assert [r["asset_id"] for r in result.json()["images"]] == ["asset-1", "asset-2", None]
    assert len(received) == 2 and len(calls) == 3 and calls[1] == calls[2]
    assert session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "studio.adopt")) == 2


def test_offline_parallel_limit_and_threading(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """测量并发峰值及执行线程；client 为 TestClient，monkeypatch 为补丁，返回 None，串行、超限或阻塞主循环抛 AssertionError。"""
    original = adapters.provide
    lock = threading.Lock()
    active = maximum = 0
    reached = threading.Event()
    threads = set()

    def monitor(me: Actor, mode: str, node: str, model: str, request_id: str, context: dict, position: int) -> adapters.Result:
        """记录同步操作的重叠度；me 为 Actor，模式、节点、模型、编号为 str，context 为 dict，position 为 int，返回 Result，失败向上传递。"""
        nonlocal active, maximum
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        if not position:
            return original(me, mode, node, model, request_id, context, position)
        with lock:
            active += 1
            maximum = max(maximum, active)
            threads.add(threading.current_thread().name)
        try:
            # 在慢磁盘上，节点登记可能超过 70 毫秒。以真实同时进入的任务数作为同步条件，
            # 保持原峰值断言。串行实现或工作线程不足仍会在有界等待后失败。
            if maximum >= flow.PARALLELISM:
                reached.set()
            assert reached.wait(15), "配图任务未达到配置的并发上限"
            return original(me, mode, node, model, request_id, context, position)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(adapters, "provide", monitor)
    row = generate(client, image_count=6)
    assert row["status"] == "completed" and maximum == flow.PARALLELISM and len(threads) >= maximum


def test_seed_separate_and_idempotent(session: Session) -> None:
    """验证样本初始化；session 为隔离 Session，返回 None，重复或意外联网抛 AssertionError。"""
    for shop in ("shop-a", "shop-b", "shop-a"):
        domain.seed(session, shop)
    session.commit()
    rows = session.scalars(select(Article)).all()
    assert len(rows) == 2 and {r.shop_id for r in rows} == {"shop-a", "shop-b"}
    assert all(r.status == "queued" and r.image_mode == r.model_mode == "offline" for r in rows)


def test_shutdown_queues_interrupted_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    """中止在途工作再开启检查点连接；monkeypatch 为测试补丁，返回 None，重复调用或丢失状态抛 AssertionError。"""
    me = Actor("operator-a", "operator", "shop-a", "运营")
    key = domain.enqueue(me, adapters.Brief(brief="出发前核对指南", image_count=1), "job-stop")["id"]
    entered = threading.Event()
    release = threading.Event()
    original = adapters.provide

    def stall(actor: Actor, mode: str, node: str, model: str, request_id: str, context: dict, position: int) -> adapters.Result:
        """让图像线程延迟返回；参数为 Actor、四个 str、上下文 dict 和图序 int，返回 Result，超限抛 AssertionError。"""
        if position:
            entered.set()
            assert release.wait(5)
        return original(actor, mode, node, model, request_id, context, position)

    async def interrupt() -> None:
        """在图像请求执行期间模拟关停；无参数，返回 None，失去进度或任务未取消抛 AssertionError。"""
        async with flow.checkpointer() as saver:
            task = asyncio.create_task(flow.run_job(flow.claim(), saver, asyncio.Semaphore(1)))
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
        assert domain.snapshot(me.shop_id, key)["status"] == "queued"
        async with flow.checkpointer() as saver:
            await flow.run_job(flow.claim(), saver, asyncio.Semaphore(1))

    monkeypatch.setattr(adapters, "provide", stall)
    asyncio.run(interrupt())
    final = domain.snapshot(me.shop_id, key)
    assert final["status"] == "completed" and len(final["images"]) == 1
    assert [c["status"] for c in final["metrics"]] == ["success", "success", "interrupted", "success"]
    assert final["pending_costs"] == 0


def test_concurrent_selection_blocks_rewrite(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """并发送审与改写；client 为 TestClient，monkeypatch 为测试补丁，返回 None，重复交付或覆盖抛 AssertionError。"""
    entered, release = threading.Event(), threading.Event()
    calls = []

    def accept(*args: object, **kwargs: object) -> httpx.Response:
        """接收模拟 HTTP 参数并等待放行，返回合成回执 Response，超时抛 AssertionError。"""
        calls.append(kwargs["data"]["external_id"])
        entered.set()
        assert release.wait(5)
        return httpx.Response(200, json={"id": "adopted-1"})

    monkeypatch.setattr(domain, "peer", accept)
    row = generate(client, image_count=1)
    path = "/api/articles/" + row["id"]
    data = {"image_ids": [row["images"][0]["id"]], "version": 1}
    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(client.post, path + "/adopt", json=data)
        try:
            assert entered.wait(5)
            assert client.post(path + "/adopt", json=data).status_code == 409
            assert client.post(path + "/rewrite", json={"version": 1, "instruction": "写得简短些"}).status_code == 409
        finally:
            release.set()
        assert work.result().status_code == 200
    assert len(calls) == 1 and client.get(path).json()["version"] == 1


def test_revoked_author_before_work(session: Session) -> None:
    """验证领取时账号复核；session 为隔离会话，返回 None，禁用用户仍能消费调用则抛 AssertionError。"""
    from app.core import Account
    me = Actor("operator-a", "operator", "shop-a", "运营")
    key = domain.enqueue(me, adapters.Brief(brief="出发行李"), "account-disabled")["id"]
    session.execute(update(Account).where(Account.id == me.user_id).values(enabled=False))
    session.commit()
    assert flow.claim() is None
    row = domain.snapshot(me.shop_id, key)
    assert row["status"] == "failed" and not row["metrics"] and "权限" in row["error"]


@pytest.mark.skipif(not os.getenv("P07_TEST_CHECKPOINT_POSTGRES_URL"), reason="未配置专用隔离 PostgreSQL 检查点库")
def test_postgres_checkpoint_reopens(monkeypatch: pytest.MonkeyPatch) -> None:
    """使用显式指定的测试 PostgreSQL 检查点库；monkeypatch 为补丁，返回 None，连接、迁移或恢复异常向上传递。"""
    url = os.environ["P07_TEST_CHECKPOINT_POSTGRES_URL"]
    assert url.startswith(("postgresql://", "postgresql+psycopg://"))
    monkeypatch.setenv("STUDIO_CHECKPOINT_URL", url)
    me = Actor("operator-a", "operator", "shop-a", "运营")
    key = domain.enqueue(me, adapters.Brief(brief="旅行途中", image_count=2, simulate_failure=True), "pg-reopen")["id"]

    async def reopen() -> None:
        """重建连接后复用持久线程；无参数，返回 None，记录缺失或结果不符抛 AssertionError。"""
        async with flow.checkpointer() as saver:
            await flow.run_job(flow.claim(), saver, asyncio.Semaphore(2))
        assert domain.snapshot(me.shop_id, key)["status"] == "failed"
        domain.revise(me, key, domain.Revision(version=1))
        async with flow.checkpointer() as saver:
            thread = {"configurable": {"thread_id": f"shop-a/{key}/1"}}
            assert await saver.aget_tuple(thread)
            await flow.run_job(flow.claim(), saver, asyncio.Semaphore(2))

    asyncio.run(reopen())
    row = domain.snapshot(me.shop_id, key)
    assert row["status"] == "completed" and len(row["metrics"]) == 5


def test_lost_receipt_after_dispatch_can_be_settled() -> None:
    """复现已登记请求但写回执前中断；无参数，返回 None，账本死锁或允许重复发起时抛 AssertionError。"""
    from fastapi import HTTPException
    me = Actor("admin-a", "admin", "shop-a", "合成管理员")
    row = domain.enqueue(me, adapters.Brief(brief="旅行指南"), "orphan-call")
    job = flow.claim()
    metric = flow.MetricsContext(job, "topic", 0, "synthetic", "openai", "")
    # 模拟供应商已接收而本地回执事务失败，不进行真实网络请求。
    call_id = metric.begin()
    job.finish("failed", "合成回执写入错误")
    saved = domain.snapshot(me.shop_id, row["id"])
    assert saved["pending_costs"] == 1 and saved["metrics"][0]["status"] == "interrupted"
    with pytest.raises(HTTPException) as blocked:
        domain.revise(me, row["id"], domain.Revision(version=1))
    assert blocked.value.status_code == 409
    domain.settle(row["id"], call_id, domain.Settlement(version=1, cost_cents=3, reference="synthetic-01"), me)
    assert domain.revise(me, row["id"], domain.Revision(version=1))["status"] == "queued"

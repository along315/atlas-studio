"""创作工作室业务回归。只使用临时数据库、独立检查点和合成资料。"""

from __future__ import annotations

import base64
import io
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import time

import httpx
import pytest
from PIL import Image
from sqlalchemy import update
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from app import domain, studio_adapters as adapters, studio_flow as flow
from app.core import Actor
from app.studio_store import Article, Draft, Illustration


PRODUCT = {"product_id": "DESK-78", "product_name": "折叠书架", "product_details": "侧板可折叠。底板可拆卸。",
           "brief": "给小户型用户写简短的中文商品介绍", "purpose": "detail", "image_brief": "背景为白色书桌",
           "image_count": 0}


@pytest.fixture(autouse=True)
def isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离每条用例的熔断和供应商。monkeypatch 为 pytest 补丁，返回 None，补丁异常向上传递。"""
    monkeypatch.setenv("STUDIO_MODEL_MODE", "offline")
    monkeypatch.setenv("STUDIO_IMAGE_MODE", "offline")
    breaker = adapters.Circuits()
    monkeypatch.setattr(flow, "circuits", breaker)
    monkeypatch.setattr(domain, "circuits", breaker)


def submit(client: TestClient, **changes: object) -> dict:
    """创建独立稿件并等待终态。client 为认证 TestClient，changes 为字段覆盖映射，返回文章 dict，HTTP 异常向上传递。"""
    return client.post("/api/articles?wait=true", json={**PRODUCT, **changes}).raise_for_status().json()


@pytest.mark.skipif(os.getenv("ATLAS_LLM_LIVE") != "1", reason="仅在明确指定本机模型时运行推理")
def test_loopback_ollama_stream(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """通过本机模型验证实际增量。client 为 TestClient，monkeypatch 为环境补丁，返回 None，推理或分片异常抛 AssertionError。"""
    host = os.environ["OLLAMA_HOST"]
    assert host in ("http://127.0.0.1:11544", "http://127.0.0.1:11434")
    monkeypatch.setenv("STUDIO_MODEL_MODE", "stream")
    monkeypatch.setenv("OPENAI_MODEL", "qwen2.5:3b")
    monkeypatch.setenv("OPENAI_BASE_URL", host + "/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "loopback-only")
    row = submit(client)
    events = client.get("/api/articles/" + row["id"] + "/history").raise_for_status().json()["events"]
    fragments = [e["message"] for e in events if e["source"] == "live"]
    print("本机模型", row["status"], row["error"], "有效增量数", len(fragments),
          [(m["node"], m["elapsed_ms"], m["first_token_ms"], m["output_tokens"]) for m in row["metrics"]])
    assert row["status"] == "completed" and len(fragments) > 1
    assert row["metrics"][1]["first_token_ms"] < row["metrics"][1]["elapsed_ms"]
    assert all(m["usage_known"] for m in row["metrics"])
    assert "".join(fragments) == row["body"] and "书架" in row["body"] + row["title"]


class Protocol:
    """可暂停的本机供应商。通过真实 TCP 传送 SSE、账单和图片，便于独立检查模型尚未结束时的业务状态。"""

    def __init__(self) -> None:
        """建立协议控制状态。无参数，返回 None，无预期异常。"""
        self.paused = threading.Event()
        self.release = threading.Event()
        self.pause = False
        self.fault = ""
        self.calls: list[tuple[str, dict, str]] = []
        self.body = "折叠书架的侧板可折叠。底板可拆卸，收纳前先清空书架。"
        self.receipt = {"usage": {"prompt_tokens": 23, "completion_tokens": 17}}


class Handler(BaseHTTPRequestHandler):
    """仅在测试回环端口接受 JSON 请求，禁止记录凭据或消息内容。"""

    def log_message(self, format: str, *args: object) -> None:
        """抑制访问日志。format 为格式 str，args 为可变参数，返回 None，无预期异常。"""
        return None

    def reply(self, code: int, data: dict) -> None:
        """回复 JSON。code 为 HTTP 状态 int，data 为回执 dict，返回 None，连接断开抛 OSError。"""
        encoded = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Request-ID", "provider-abc")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def send_frame(self, data: dict) -> None:
        """按真实 SSE 规则写出消息。data 为帧 dict，返回 None，网络故障抛 OSError。"""
        raw = (": heartbeat\r\ndata: " + json.dumps(data, ensure_ascii=False) + "\r\n\r\n").encode()
        # 故意在多字节字符中间切开，覆盖网络包边界与业务帧不一致的情况。
        index = next((i + 1 for i, val in enumerate(raw) if val > 127), 8)
        self.wfile.write(raw[:index])
        self.wfile.write(raw[index:])
        self.wfile.flush()

    def do_POST(self) -> None:
        """收取本机 POST 请求。无参数，返回 None，协议错误抛 AssertionError 或 OSError。"""
        protocol: Protocol = self.server.protocol
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        call_id = self.headers["X-Request-ID"]
        assert self.headers["Idempotency-Key"] == call_id
        protocol.calls.append((self.path, body, call_id))
        fault = protocol.fault
        if fault == "paid429":
            self.reply(429, {"cost_cents": 8, "error": "不可泄露的上游诊断"})
            return
        if self.path.endswith("/images/generations"):
            assert self.headers["Authorization"] == "Bearer image-test"
            out = io.BytesIO()
            Image.new("RGB", (48, 50), "#f3dac1").save(out, "PNG")
            payload = "broken" if fault == "bad_png" else base64.b64encode(out.getvalue()).decode()
            self.reply(200, {"data": [{"b64_json": payload}], "cost_cents": 6, "pricing_version": "receipt-v2"})
            return
        assert self.path == "/v1/chat/completions" and self.headers["Authorization"] == "Bearer stream-test"
        topic = "选题" in body["messages"][0]["content"].split("格式为")[-1]
        content = {"topic": "书架收纳步骤"} if topic else {"title": "折叠书架", "body": protocol.body}
        if not body["stream"] or fault == "whole":
            self.reply(200, {"choices": [{"message": {"content": json.dumps(content)}}],
                             "cost_cents": 6, **protocol.receipt})
            return
        assert body["stream_options"]["include_usage"] and body["response_format"]["type"] == "json_object"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=UTF-8")
        self.send_header("X-Request-ID", "provider-abc")
        self.end_headers()
        if topic:
            pieces = [json.dumps(content, ensure_ascii=False)]
        else:
            pieces = ['{"title":"折叠书架","body":"', protocol.body[:12], protocol.body[12:], '"}']
            if fault == "private":
                pieces = [pieces[0], pieces[1], "13612", "345678", '"}']
            if fault == "duplicate":
                pieces[-1] = '","body":"书架的替换内容不应获准发布。"}'
        for index, part in enumerate(pieces):
            self.send_frame({"choices": [{"delta": {"content": part}, "finish_reason": None}]})
            if not topic and index == 1 and protocol.pause:
                protocol.paused.set()
                assert protocol.release.wait(timeout=30)
        self.send_frame({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self.send_frame({"choices": [], **protocol.receipt, **({"cost_cents": 7} if fault and not topic else {})})
        if fault != "cut" or topic:
            self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def protocol(monkeypatch: pytest.MonkeyPatch) -> Iterator[Protocol]:
    """配置本机模型和图片协议。monkeypatch 为 pytest 补丁，产出 Protocol，监听、关闭异常向上传递。"""
    state = Protocol()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.protocol = state
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/v1"
    for key, value in {
        "STUDIO_MODEL_MODE": "stream", "OPENAI_BASE_URL": base, "OPENAI_API_KEY": "stream-test",
        "STUDIO_LITE_MODEL": "small-v1", "STUDIO_PRO_MODEL": "large-v2", "STUDIO_IMAGE_MODE": "openai",
        "STUDIO_IMAGE_BASE_URL": base, "STUDIO_IMAGE_API_KEY": "image-test", "STUDIO_IMAGE_MODEL": "image-v2",
        "STUDIO_IMAGE_SIZE": "1024x1024",
        "STUDIO_TARIFF_JSON": json.dumps({"version": "plan-1", "currency": "USD", "models": {
            target: {"input_cents_per_million": 100, "output_cents_per_million": 200}
            for target in ("small-v1", "large-v2")}}),
    }.items():
        monkeypatch.setenv(key, value)
    try:
        yield state
    finally:
        state.release.set()
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_live_before_completion_and_delivery(client: TestClient, protocol: Protocol, monkeypatch: pytest.MonkeyPatch,
                                             reviewer_client: TestClient, other_client: TestClient) -> None:
    """验证真实增量、复杂度和送审。参数为三种 TestClient、本机 Protocol 和环境补丁，返回 None，契约错误抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    protocol.pause = True
    health = client.get("/api/studio/health").raise_for_status().json()
    assert health["ready"] and health["production"] and health["models"] == {
        "simple": "small-v1", "complex": "large-v2", "image": "image-v2"}
    row = client.post("/api/articles", json={**PRODUCT, "image_count": 1, "brief": "对比折叠和展开时的使用场景"}).raise_for_status().json()
    path = "/api/articles/" + row["id"]
    try:
        assert protocol.paused.wait(18)
        end = time.monotonic() + 10
        while time.monotonic() < end:
            records, done = domain.page("shop-a", row["id"], 0)
            if any(e["source"] == "live" for e in records):
                break
            time.sleep(0.03)
        assert not done and records[-1]["message"] == protocol.body[:12]
        before = client.get(path).raise_for_status().json()
        assert before["body"] == "" and before["status"] == "running" and before["metrics"][-1]["first_token_ms"] is not None
        assert not protocol.release.is_set()
    finally:
        protocol.release.set()
    frames = client.get(path + "/events").raise_for_status().text.splitlines()
    events = [json.loads(line[5:]) for line in frames if line.startswith("data:")]
    final = events[-1]["article"]
    assert final == client.get(path).json() and final["status"] == "completed" and not final["demo"]
    assert final["body"] == "".join(e["message"] for e in events if e["type"] == "text") == protocol.body
    assert len([e for e in events if e["source"] == "live"]) == 2
    assert [m["model"] for m in final["metrics"]] == ["small-v1", "large-v2", "image-v2"]
    assert [m["request_id"] for m in final["metrics"]] == [req[2] for req in protocol.calls]
    assert final["estimated_cents"] == 2 and final["confirmed_cents"] == 6 and final["pending_costs"] == 0
    assert final["metrics"][1]["pricing_version"] == "plan-1"
    assert final["metrics"][1]["first_token_ms"] < final["metrics"][1]["elapsed_ms"]
    assert "折叠书架" in protocol.calls[1][1]["messages"][1]["content"]
    image = protocol.calls[2][1]
    assert image["size"] == "1024x1024" and "可折叠" in image["prompt"] and "白色书桌" in image["prompt"]
    assert "旅行" not in image["prompt"] and final["images"][0]["origin"] == "provider"
    assert other_client.get(path + "/metrics").status_code == 404
    summaries = reviewer_client.get(path + "/metrics").raise_for_status().json()["items"]
    assert sum(m["output_tokens"] for m in summaries) == 34 and len(summaries) == 3
    sent = []

    def receive(service: str, me: Actor, method: str, target: str, **options: object) -> httpx.Response:
        """校验送审入参。service、method、target 为 str，me 为 Actor，options 为表单和附件字典，返回 HTTP 响应，异常抛 AssertionError。"""
        assert service == "atlas-assets" and method == "POST" and target == "/api/assets/import"
        data = options["data"]
        assert data["product_id"] == "DESK-78" and data["category"] == "商品详情" and "折叠书架" in data["retrieval_text"]
        assert data["description"] == protocol.body and "旅行" not in str(data)
        assert options["files"]["file"][0] == "studio-v1-1.png"
        sent.append(data)
        return httpx.Response(200, json={"id": "asset-1", "source": "P07", "external_id": data["external_id"]})

    monkeypatch.setattr(domain, "peer", receive)
    selection = {"version": 1, "image_ids": [final["images"][0]["id"]]}
    assert not sent and reviewer_client.post(path + "/adopt", json=selection).status_code == 403
    first = client.post(path + "/adopt", json=selection).raise_for_status().json()["images"][0]
    assert first["adopted_by"] == "admin-a" and first["adopted_at"] and first["asset_id"] == "asset-1"
    assert client.post(path + "/adopt", json=selection).json()["images"][0] == first and len(sent) == 1


@pytest.mark.parametrize("fault", ["cut", "private", "duplicate", "whole", "bad_png", "paid429"])
def test_charged_faults(client: TestClient, protocol: Protocol, fault: str, session: Session) -> None:
    """覆盖已扣费的失败边界。client 为 TestClient，protocol 为回环 Protocol，fault 为故障 str，session 为 Session，返回 None，费用或泄漏错误抛 AssertionError。"""
    protocol.fault = fault
    row = submit(client, image_count=int(fault == "bad_png"))
    path = "/api/articles/" + row["id"]
    expected = {"paid429": (1, 8), "bad_png": (3, 13), "whole": (1, 6)}.get(fault, (2, 7))
    assert row["status"] == "failed" and (len(protocol.calls), row["confirmed_cents"]) == expected
    last = row["metrics"][-1]
    assert last["status"] == "failed" and last["provider_id"] == "provider-abc"
    assert row["charge_review_ids"] == [last["request_id"]] and not row["images"]
    history = client.get(path + "/history").json()
    assert "13612345678" not in str(history) and "不可泄露" not in str(row)
    if fault in ("cut", "private", "duplicate"):
        assert [e["type"] for e in history["events"]][-2:] == ["reset", "failed"]
        assert not row["body"] and session.get(Draft, ("shop-a", row["id"], 1)) is None
        assert "13612" not in str(history)
    for ids in ([], ["other"], row["charge_review_ids"] * 2):
        assert client.post(path + "/resume", json={"version": 1, "acknowledged_call_ids": ids}).status_code == 409
    assert len(protocol.calls) == expected[0]
    protocol.fault = ""
    result = client.post(path + "/resume?wait=true", json={
        "version": 1, "acknowledged_call_ids": row["charge_review_ids"]}).raise_for_status().json()
    assert result["status"] == "completed" and result["body"] == protocol.body
    acknowledged = result["metrics"][expected[0] - 1]
    assert acknowledged["provider_id"] == "provider-abc"
    assert acknowledged["acknowledged_by"] == "admin-a" and acknowledged["acknowledged_at"]
    assert result["charge_review_ids"] == []
    stats = client.get(path + "/metrics").json()["items"]
    record = next(m for m in stats if m["node"] == last["node"])
    assert (record["errors"], record["error_rate"], record["calls"]) == (1, 0.5, 2)
    # 图片失败前的写作尾帧另有 7 分实付，不能漏记到总额，也不能并入图片节点。
    if fault == "bad_png":
        assert last["cost_cents"] == 6 and row["metrics"][1]["cost_cents"] == 7
        assert record["confirmed_cents"] == 12 and result["confirmed_cents"] == 19
    else:
        assert record["confirmed_cents"] == expected[1]


def test_settlement_history_and_permission(client: TestClient, operator_client: TestClient, other_client: TestClient,
                                           protocol: Protocol, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证未知账单、重新核价和权限。参数为三类 TestClient、回环 Protocol 及环境补丁，返回 None，不一致抛 AssertionError。"""
    monkeypatch.delenv("STUDIO_TARIFF_JSON")
    row = submit(client)
    path = "/api/articles/" + row["id"]
    assert row["pending_costs"] == 2 and row["estimated_cents"] == row["confirmed_cents"] == 0
    call = row["metrics"][0]
    url = path + "/calls/" + call["request_id"] + "/settle"
    payload = {"version": 1, "cost_cents": 15, "reference": "manual-777"}
    assert other_client.post(url, json=payload).status_code == 404
    assert operator_client.post(url, json=payload).status_code == 403
    settled = client.post(url, json=payload).raise_for_status().json()
    assert (settled["confirmed_cents"], settled["pending_costs"]) == (15, 1)
    entry = settled["metrics"][0]
    assert entry["settlement_reference"] == "manual-777" and entry["settled_by"] == "admin-a"
    assert entry["settled_at"] and entry["original_cents"] is None and entry["provider_id"] == "provider-abc"
    assert client.post(url, json=payload).status_code == 409
    for target in (path, path + "/events", "/api/articles", path + "/metrics"):
        assert "manual-777" not in operator_client.get(target).raise_for_status().text
    assert "manual-777" in client.get(path + "/events").text


def test_product_rollback_and_scope(client: TestClient, reviewer_client: TestClient, other_client: TestClient,
                                    protocol: Protocol) -> None:
    """检查三种历史节点和隔离。参数为管理员、审核员、异店 TestClient 和回环 Protocol，返回 None，版本或调用异常抛 AssertionError。"""
    first = submit(client, image_count=1)
    path = "/api/articles/" + first["id"]
    url = path + "/rollback?wait=true"
    req = {"version": 1, "source_version": 1, "node": "writing", "instruction": "强调拆卸方式"}
    assert reviewer_client.post(url, json=req).status_code == 403 and other_client.post(url, json=req).status_code == 404
    assert client.post(url, json={**req, "source_version": 2}).status_code == 404
    assert client.post(url, json={**req, "instruction": "原价为120元"}).status_code == 422
    assert len(protocol.calls) == 3
    protocol.body = "拆卸底板前先清空架面，再将侧板折叠。"
    second = client.post(url, json=req).raise_for_status().json()
    assert second["body"] != first["body"] and second["topic"] == first["topic"]
    assert second["from_version"] == 1 and second["from_node"] == "writing" and len(protocol.calls) == 5
    assert client.post(url, json=req).status_code == 409
    third = client.post(url, json={**req, "version": 2, "node": "images", "instruction": "改用浅灰色背景"}).raise_for_status().json()
    assert third["version"] == 3 and third["from_version"] == 1 and third["body"] == first["body"]
    assert len(protocol.calls) == 6 and "浅灰色背景" in protocol.calls[-1][1]["prompt"]
    assert third["images"][0]["id"] != first["images"][0]["id"]
    fourth = client.post(url, json={**req, "version": 3, "source_version": 2, "node": "topic"}).raise_for_status().json()
    assert fourth["status"] == "completed" and len(protocol.calls) == 9
    assert json.loads(protocol.calls[6][1]["messages"][1]["content"])["previous"] == second["body"]
    versions = client.get(path + "/history").json()["versions"]
    assert [v["version"] for v in versions] == [4, 3, 2, 1]
    assert [v["from_node"] for v in versions] == ["topic", "images", "writing", ""]
    assert all(v["nodes"] == ["topic", "writing", "images"] and len(v["images"]) == 1 for v in versions)
    assert client.get(versions[-1]["images"][0]["url"]).status_code == 200
    assert client.post(path + "/adopt", json={"version": 4, "image_ids": [first["images"][0]["id"]]}).status_code == 404


def test_production_guards_and_snapshot(client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                         session: Session) -> None:
    """核对离线稿、存量图与生产边界。client 为 TestClient，monkeypatch 为环境补丁，session 为 Session，返回 None，误派发抛 AssertionError。"""
    row = submit(client, image_count=1)
    assert row["demo"] and "折叠书架" in row["title"] and "旅行" not in str(row)
    assert row["images"][0]["origin"] == "local"
    path = "/api/articles/" + row["id"]
    texts = [e for e in client.get(path + "/history").json()["events"] if e["type"] == "text"]
    assert len(texts) == 1 and texts[0]["message"] == row["body"] and texts[0]["source"] == "snapshot"
    monkeypatch.setenv("ATLAS_ENV", "production")
    assert not client.get("/api/studio/health").json()["ready"]
    for bad in ({"product_id": "TRAVEL-01"}, {"product_name": ""}, {"simulate_failure": True},
                {"product_details": "热线 13612345678"}, {"image_brief": "报价100元"}):
        assert client.post("/api/articles", json={**PRODUCT, **bad}).status_code == 422
    assert client.post("/api/articles", json=PRODUCT).status_code == 503
    assert client.post(path + "/rewrite", json={"version": 1, "instruction": "精简说明"}).status_code == 409
    choice = {"version": 1, "image_ids": [row["images"][0]["id"]]}
    assert client.post(path + "/adopt", json=choice).status_code == 409
    session.execute(update(Article).where(Article.id == row["id"]).values(demo=False, model_mode="stream", image_mode="openai"))
    session.execute(update(Illustration).where(Illustration.id == choice["image_ids"][0]).values(origin="legacy"))
    session.commit()
    assert client.get(path).json()["image_origin"] == "legacy"
    assert client.post(path + "/adopt", json=choice).status_code == 409
    assert client.get(path).json()["images"][0]["asset_id"] is None


def test_rollbacks_compete(client: TestClient, protocol: Protocol) -> None:
    """两个运营争抢同一版本。client 为 TestClient，protocol 为回环 Protocol，返回 None，重复创建或额外生成抛 AssertionError。"""
    row = submit(client)
    path = "/api/articles/" + row["id"]
    request = {"version": 1, "source_version": 1, "node": "writing"}
    assert client.post(path + "/rollback", json={**request, "node": "images"}).status_code == 409
    with ThreadPoolExecutor(2) as pool:
        responses = [pool.submit(client.post, path + "/rollback?wait=true", json=request) for _ in range(2)]
    assert sorted(r.result().status_code for r in responses) == [200, 409]
    assert client.get(path).json()["version"] == 2 and len(protocol.calls) == 3


def test_production_preflight(client: TestClient, protocol: Protocol, monkeypatch: pytest.MonkeyPatch) -> None:
    """确认付费前配置及纯文本例外。client 为 TestClient，protocol 为回环 Protocol，monkeypatch 为补丁，返回 None，提前扣费抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    monkeypatch.setenv("STUDIO_TARIFF_JSON", '{"currency":"CNY","version":"bad"}')
    assert client.post("/api/articles", json=PRODUCT).status_code == 503
    monkeypatch.delenv("STUDIO_TARIFF_JSON")
    monkeypatch.setenv("STUDIO_IMAGE_MODE", "offline")
    assert client.post("/api/articles", json={**PRODUCT, "image_count": 1}).status_code == 503
    assert not protocol.calls and client.get("/api/studio/health").json()["ready"]
    result = submit(client)
    assert result["status"] == "completed" and not result["images"] and len(protocol.calls) == 2


def test_paid_call_survives_worker_crash(session: Session) -> None:
    """模拟落账后终态前掉电。session 为临时 Session，返回 None，错误重发或确认记录缺失抛 AssertionError。"""
    me = Actor("operator-a", "operator", "shop-a", "合成运营")
    row = domain.enqueue(me, adapters.Brief(**PRODUCT), "lost-before-finish")
    job = flow.claim()
    metric = flow.MetricsContext(job, "topic", 0, "stream-model", "stream", "")
    key = metric.begin()
    error = adapters.ProviderError("上游限流", retry=True, receipt=adapters.Receipt(1, 2, 5, "confirmed", "payment-9"))
    metric.end(key, 100, None, error)
    session.execute(update(Article).where(Article.id == row["id"]).values(lease_until=0))
    session.commit()
    # 没有正常调用 finish，旧租约过期后也必须停在费用确认处。
    assert flow.claim() is None
    failed = domain.snapshot(me.shop_id, row["id"])
    assert failed["status"] == "failed" and failed["charge_review_ids"] == [key] and len(failed["metrics"]) == 1
    queued = domain.revise(me, row["id"], domain.Recovery(version=1, acknowledged_call_ids=[key]))
    assert queued["charge_review_ids"] == [] and queued["metrics"][0]["acknowledged_by"] == me.user_id
    assert flow.claim() is not None


@pytest.mark.parametrize("fault", ["", "length", "echo", "structure"])
def test_ollama_constrained_stream(client: TestClient, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    """以合成帧检查 Ollama 约束和异常。client 为 TestClient，monkeypatch 为隔离补丁，fault 为故障 str，返回 None，契约偏差抛 AssertionError。"""
    from app import studio_stream

    # 用进程内传输验证完整 HTTP 报文，不连接本机模型，也不访问外部供应商。
    root = "http://127.0.0.1:19245"
    for key, value in {"STUDIO_MODEL_MODE": "stream", "OLLAMA_HOST": root, "OPENAI_BASE_URL": root + "/v1",
                       "OPENAI_API_KEY": "mock-only", "OPENAI_MODEL": "sample-model:small"}.items():
        monkeypatch.setenv(key, value)
    original = httpx.AsyncClient
    requests = []
    article = {"title": "折叠书架的收纳方法", "body": "侧板可折叠，底板可拆卸。收纳时先取下书籍，再按实际使用需要整理书架。"}

    def handle(req: httpx.Request) -> httpx.Response:
        """按请求节点生成逐字符 SSE 与实付尾帧。req 为 httpx.Request，返回 httpx.Response，异常请求抛 AssertionError。"""
        payload = json.loads(req.content)
        requests.append(payload)
        topic = len(requests) == 1
        output = {"topic": "小户型书架的空间利用"} if topic else article
        if not topic and fault == "echo":
            output = {**PRODUCT, "diagnostic": "不能外泄的上游字段"}
        if not topic and fault == "structure":
            output = {"title": "折叠书架", "body": {"wrong": article["body"]}}
        raw = json.dumps(output, ensure_ascii=True)
        frames = [{"choices": [{"delta": {"role": "assistant", "content": ""}, "index": 0, "finish_reason": None}]}]
        # 每个 Unicode 转义符拆为六个增量，模拟只有半个转义尚未闭合的真实分包。
        frames.extend({"choices": [{"index": 0, "delta": {"content": char}, "finish_reason": None}]} for char in raw)
        reason = "length" if fault == "length" and not topic else "stop"
        frames.append({"choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": reason}]})
        frames.append({"choices": [], "cost_cents": 4, "usage": {"prompt_tokens": 12, "completion_tokens": 21}})
        wire = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
        return httpx.Response(200, content=wire.encode(), headers={"content-type": "text/event-stream"})

    def offline_transport(**kwargs: object) -> httpx.AsyncClient:
        """将客户端绑定至内存传输。kwargs 为 HTTP 客户端参数映射，返回 AsyncClient，传输参数无效抛 TypeError。"""
        return original(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(studio_stream.httpx, "AsyncClient", offline_transport)
    row = submit(client)
    assert len(requests) == 2 and [request["max_tokens"] for request in requests] == [128, 320]
    for payload, keys in zip(requests, [["topic"], ["title", "body"]], strict=True):
        assert payload["stream"] and payload["stream_options"]["include_usage"] and payload["temperature"] == 0
        fmt = payload["response_format"]
        assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"]
        spec = fmt["json_schema"]["schema"]
        assert spec["required"] == keys and spec["additionalProperties"] is False
        assert spec["properties"] == {key: {"type": "string"} for key in keys}
    messages = requests[1]["messages"]
    assert "40 到 80" in messages[0]["content"] and "完整写出" in messages[0]["content"]
    assert "折叠书架" in messages[1]["content"] and "小户型书架的空间利用" in messages[1]["content"]
    assert row["confirmed_cents"] == 8 and row["metrics"][1]["output_tokens"] == 21
    events = client.get("/api/articles/" + row["id"] + "/history").json()["events"]
    if not fault:
        live = [event["message"] for event in events if event["source"] == "live"]
        assert row["status"] == "completed" and row["title"] == article["title"]
        assert len(live) > 1 and "".join(live) == row["body"] == article["body"]
        assert row["metrics"][1]["first_token_ms"] < row["metrics"][1]["elapsed_ms"]
    else:
        assert row["status"] == "failed" and not row["body"] and not row["title"]
        assert row["charge_review_ids"] == [row["metrics"][1]["request_id"]]
        assert "不能外泄" not in str(row) + str(events)
        if fault == "length":
            assert "长度限制" in row["error"] and [e["type"] for e in events][-2:] == ["reset", "failed"]
        else:
            assert "字段、类型或长度" in row["error"] and not any(e["source"] == "live" for e in events)


def test_short_copy_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证自动识别的精确目标及显式长文优先。monkeypatch 为 pytest 环境补丁，返回 None，错误路由或限制长文抛 AssertionError。"""
    from app import studio_stream

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:19302")
    assert studio_stream.ollama_endpoint("http://127.0.0.1:19302/v1/chat/completions")
    assert not studio_stream.ollama_endpoint("http://127.0.0.1:19303/v1/chat/completions")
    assert not studio_stream.ollama_endpoint("http://127.0.0.1:19302/proxy/v1/chat/completions")
    for instruction, paragraphs in (("改为 500 字", 0), ("深度分析", 0), ("改成四段", 4)):
        messages, short = studio_stream.writing_messages({**PRODUCT, "instruction": instruction}, "writing", paragraphs, True)
        assert not short and "40 到 80" not in messages[0]["content"]
        assert "max_tokens" not in studio_stream.ollama_options("writing", short)

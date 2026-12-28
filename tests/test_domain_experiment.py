"""可重复的本地对照实验。首段按 ASGI 发送时刻计，无法推断浏览器渲染或云端账单。"""

import hashlib
import json
import statistics
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import studio_adapters as adapters, studio_flow as flow
from app.main import app
from conftest import logged_in


class FirstText:
    """只观测 ASGI 已发出的 HTTP 正文帧，避免把心跳和队列状态计为第一段文案。"""

    def __init__(self, target: ASGIApp):
        """包裹 target 类型的 ASGI 应用，返回 None，无额外异常。"""
        self.target = target
        self.first = 0.0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """透传 ASGI 生命周期和响应；scope 为请求范围，receive、send 为通道，返回 None，应用异常向上传递。"""
        async def observed(message: Message) -> None:
            """记录首段时刻；message 为 ASGI 消息，返回 None，发送失败向上传递。"""
            payload = message.get("body", b"")
            if not self.first and (b'"type": "text"' in payload or b'"status":"completed"' in payload):
                self.first = time.perf_counter()
            await send(message)

        await self.target(scope, receive, observed)


def run_once(browser: TestClient, capture: FirstText, stream: bool) -> tuple[dict, str]:
    """采集一份数据；browser 为 TestClient，capture 为 FirstText，stream 为是否流式 bool，返回记录和摘要，错误抛 AssertionError。"""
    body = {"brief": "为首次出行者整理深度行李攻略", "image_count": 4}
    capture.first = 0
    started = time.perf_counter()
    row = browser.post("/api/articles", params={"wait": not stream}, json=body).raise_for_status().json()
    path = "/api/articles/" + row["id"]
    if stream:
        events = browser.get(path + "/events").raise_for_status()
        row = [json.loads(line[5:]) for line in events.text.splitlines() if line.startswith("data:")][-1]["article"]
    ended = time.perf_counter()
    assert row["status"] == "completed" and len(row["images"]) == 4 and started <= capture.first <= ended
    history = browser.get(path + "/history").json()["events"]
    images = [datetime.fromisoformat(e["created_at"]) for e in history if e["node"] == "images"]
    digest = hashlib.sha256((row["title"] + row["body"]).encode())
    for image in row["images"]:
        digest.update(browser.get(image["url"]).raise_for_status().content)
    return {
        "first_ms": round((capture.first - started) * 1000, 1),
        "total_ms": round((ended - started) * 1000, 1),
        "images_ms": round((max(images) - min(images)).total_seconds() * 1000, 1),
        "pro_calls": sum(m["model"] == "atlas-copy-pro" for m in row["metrics"]),
        "offline_cents": row["cost_cents"],
    }, digest.hexdigest()


def test_matched_offline_experiment(monkeypatch: pytest.MonkeyPatch) -> None:
    """只改变一个实验因素；monkeypatch 为 pytest 补丁，返回 None，产物、费用或样本不一致抛 AssertionError。"""
    monkeypatch.setenv("STUDIO_MODEL_MODE", "offline")
    monkeypatch.setenv("STUDIO_IMAGE_MODE", "offline")
    monkeypatch.delenv("STUDIO_CHECKPOINT_URL", raising=False)
    monkeypatch.setenv("STUDIO_RPM", "60")
    actual_route = adapters.route

    def fixed(node: str, mode: str, brief: dict) -> str:
        """将所有文字步骤固定到高档模型；node、mode 为 str，brief 为简报 dict，返回模型名 str，路由异常向上传递。"""
        return actual_route(node, mode, brief) if node == "images" else "atlas-copy-pro"

    digests = set()
    for group, live, parallel, selector in (
        ("stream", True, 3, actual_route), ("wait", False, 3, actual_route),
        ("serial", True, 1, actual_route), ("fixed", True, 3, fixed),
    ):
        monkeypatch.setattr(flow, "PARALLELISM", parallel)
        monkeypatch.setattr(adapters, "route", selector)
        probe = FirstText(app)
        rows = []
        with TestClient(probe) as browser:
            logged_in(browser, "admin-a")
            # 各组先执行一轮预热，减少首次创建工作线程和导入依赖造成的偏差。
            run_once(browser, probe, live)
            for _ in range(3):
                sample, digest = run_once(browser, probe, live)
                rows.append(sample)
                digests.add(digest)
        assert all(r["offline_cents"] == 0 and r["pro_calls"] == (2 if group == "fixed" else 1) for r in rows)
        medians = {name: statistics.median(r[name] for r in rows) for name in rows[0]}
        print(json.dumps({"group": group, "samples": rows, "median": medians}))
    assert len(digests) == 1

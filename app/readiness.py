"""业务就绪探针。公共端点只返回布尔值，管理员才能看本店脱敏检查项。"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from . import core, llm, schema_check
from .core import Account, Actor, SessionLocal, require

router = APIRouter()
_PUBLIC_LOCK = threading.Lock()
_PUBLIC_TTL = 10.0
_DEFAULT_HOST = "http://127.0.0.1:11434"


def storage_writable(directory: Path) -> bool:
    """在 directory（Path）创建自动删除的临时文件，返回写入并读回是否一致的 bool，卷故障抛 OSError。"""
    # 只看权限位不能发现只读挂载、配额用尽或延迟到刷盘时才出现的错误。
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".atlas-ready-") as probe:
        sample = os.urandom(16)
        probe.write(sample)
        probe.flush()
        os.fsync(probe.fileno())
        probe.seek(0)
        return probe.read() == sample


def capacity(directory: Path) -> bool:
    """检查 directory（Path）是否满足部署的剩余空间下限，返回 bool，参数非法或卷不可访问抛 ValueError、OSError。"""
    reserve = int(os.getenv("ATLAS_READY_MIN_FREE_MIB", "64"))
    return reserve > 0 and shutil.disk_usage(directory).free >= reserve * 1024 * 1024


def validate_startup() -> bool:
    """无参数，复用应用的身份、数据库、部署与来源校验，成功返回 True，非法配置抛 ValueError。"""
    core.validate_config()
    llm.mode()
    return True


def inventory(base: str) -> set[str] | None:
    """读取 base（str）的本地模型清单，返回已安装名称集合，非本机返回 None，非法配置或网络故障抛 ValueError、HTTPError。"""
    parts = urlsplit(base if "://" in base else "http://" + base)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.port == 0 or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment or parts.path not in {"", "/"}
            or not re.fullmatch(r"(?:https?://)?(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:]+])(?::[0-9]{1,5})?/?", base)):
        raise ValueError
    # 仅允许固定回环地址和部署明确指定的容器别名，不跟随重定向、代理，也不接收请求里的主机。
    if parts.hostname not in {"127.0.0.1", "::1", "localhost", "ollama"}:
        return None
    host = {"localhost": "127.0.0.1", "::1": "[::1]"}.get(parts.hostname, parts.hostname)
    url = f"{parts.scheme}://{host}:{parts.port or 11434}/api/tags"
    data = bytearray()
    with httpx.Client(trust_env=False, timeout=httpx.Timeout(1.5, connect=0.6), follow_redirects=False) as client:
        with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
            response.raise_for_status()
            for block in response.iter_raw():
                data.extend(block)
                if len(data) > 1024 * 1024:
                    raise ValueError
    payload = httpx.Response(200, content=bytes(data)).json()
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        raise ValueError
    return {item["name"] for item in payload["models"] if isinstance(item, dict)
            and isinstance(item.get("name"), str) and not item.get("remote_host") and not item.get("remote_model")
            and isinstance(item.get("digest"), str) and re.fullmatch(r"[a-f0-9]{64}", item["digest"])}


class Report:
    """收集单次探测结果，只保存固定状态、必需程度和受控说明，禁止把驱动异常或配置值放进响应。"""

    def __init__(self, shop: str | None):
        """接收可选店铺字符串 shop，初始化检查集合，无返回或预期异常。"""
        self.shop = shop
        self.production = os.getenv("ATLAS_ENV") == "production"
        self.shops: set[str] = set()
        self.peers: dict = {}
        self.checks: dict[str, dict] = {}
        self.inventories: dict[str, set[str] | None] = {}

    def record(self, key: str, status: str, note: str, required: bool = False) -> None:
        """按 key、status、note 字符串与 required 布尔值记录一项结果，无返回或预期异常。"""
        self.checks[key] = {"status": status, "required": required, "note": note}

    def check(self, key: str, probe: Callable[[], bool], note: str, required: bool = True) -> bool:
        """运行无参布尔函数 probe，用字符串 key、note 和必选标记 required 记账，返回 bool，探测异常收敛为失败。"""
        try:
            passed = probe() is True
        except Exception:
            # 不回显或记录原始异常，网络、数据库和配置异常中都可能带有凭据。
            passed = False
        self.record(key, "ok" if passed else "failed", note, required)
        return passed

    def store(self) -> bool:
        """无参数，核验正式库来源并获取本次依赖检查的店铺集合，返回是否有启用管理员，数据库或配置错误向上抛出。"""
        with SessionLocal() as session:
            core.validate_store(session)
            query = select(Account.shop_id).where(Account.enabled.is_(True), Account.role == "admin")
            if self.shop is not None:
                query = query.where(Account.shop_id == self.shop)
            self.shops = set(session.scalars(query.distinct()))
        return bool(self.shops)

    def peer(self, name: str, required: bool = True) -> None:
        """核对服务名 name（str）对检查范围内店铺的授权，required（bool）限定是否必需，无返回或预期异常。"""
        configured = self.peers.get(name, {})
        if not required and not any(shop in configured for shop in self.shops):
            self.record(name, "disabled", "未启用这项跨服务能力")
            return
        self.check(name, lambda: bool(self.shops) and self.shops.issubset(configured), "逐店检查出站授权配置", required)
        if configured:
            self.record(name + "_remote", "unknown", "未发起外部请求，目标服务可用性待联调")

    def weights(self, key: str, base: str, models: set[str], required: bool) -> None:
        """按检查名 key、主机 base 字符串与模型名集合 models 复用本地清单，required 为必选标记，无返回，配置或网络错误记为失败。"""
        try:
            if not models or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,191}", name)
                                 or name.lower().endswith((":cloud", "-cloud")) for name in models):
                raise ValueError
            if base not in self.inventories:
                self.inventories[base] = inventory(base)
            installed = self.inventories[base]
            if installed is None:
                self.record(key, "unknown", "非本机模型清单未访问，需在部署侧验证", required)
                return
            expected = {name if ":" in name.rsplit("/", 1)[-1] else name + ":latest" for name in models}
            self.check(key, lambda: expected.issubset(installed), "本地模型清单包含指定权重和摘要，未执行推理", required)
        except Exception:
            self.record(key, "failed", "无法核实本地模型清单或权重标识", required)

    def shared(self, required: bool = True, aliases: tuple[str, ...] = ()) -> None:
        """核对共享模型的 required（bool）与 aliases（逻辑名元组），无返回，部署配置异常转为脱敏状态。"""
        try:
            source = llm.mode()
            if source == "offline":
                self.record("text_model", "disabled", "共享推理已关闭，规则处理不计作模型成功", required)
                return
            models = {llm.model_for(alias) for alias in aliases} if aliases else {llm.model_for()}
            if source == "appkey":
                llm._endpoint()
                self.record("text_model", "ok", "AppKey 模型、端点与凭据格式通过本地校验", required)
                self.record("text_inference", "unknown", "未验证外部授权、额度、部署及推理结果")
                return
            self.check("text_model", lambda: bool(shutil.which("ollama")), "本机存在可执行的 Ollama CLI", required)
            self.weights("text_weights", os.getenv("OLLAMA_HOST", _DEFAULT_HOST), models, required)
            self.record("text_inference", "unknown", "未加载模型，推理能力、显存和延迟待验")
        except Exception:
            self.record("text_model", "failed", "共享模型模式、逻辑映射、端点或凭据无效", required)

    def business(self, request: Request) -> bool:
        """按 Request 的应用状态检查本仓特有依赖，返回配置解析成功标记 bool，配置异常由上层检查收敛。"""
        from .studio_adapters import endpoint, modes, preflight, shared_mode, shared_timeout

        state = request.app.state
        workers = getattr(state, "studio_workers", ())
        self.check("workers", lambda: bool(getattr(state, "studio_ready", False) and workers
                                          and all(not task.done() for task in workers)),
                   "工作室初始化成功且消费者任务仍在运行")
        model, image = modes()
        if model in {"cli", "appkey"}:
            shared_mode(model)
            shared_timeout(model)
            self.shared()
        elif model == "gateway":
            self.peer("atlas-gateway")
        elif model in {"openai", "stream"}:
            self.check("text_model", lambda: bool(endpoint(False) and (os.getenv("OPENAI_MODEL") or (
                os.getenv("STUDIO_LITE_MODEL") and os.getenv("STUDIO_PRO_MODEL")))), "文本模型配置与服务端点")
            self.record("text_inference", "unknown", "未提交文本或流式推理")
        else:
            self.record("text_model", "disabled", "当前为演练文案模式", self.production)
        if image == "openai":
            self.check("image", lambda: bool(endpoint(True)), "图片服务地址和凭据格式")
            self.record("image_generation", "unknown", "未调用生图服务")
        else:
            self.record("image", "disabled", "未开通真实配图，可单独验证纯文字流程")
        # 复用入队前的纯配置检查，同时覆盖短稿和长稿，避免只验证了一个路由档位。
        for tier in ("simple", "complex"):
            preflight(model, image, {"image_count": int(image == "openai"), "brief": "", "complexity": tier,
                                     "product_id": "readiness", "product_name": "配置核对"})
        self.peer("atlas-assets", required=False)
        return True

    def collect(self, request: Request) -> dict:
        """接收 FastAPI Request，返回必选项目汇总结论和明细字典，单项异常由 check 收敛。"""
        self.check("configuration", validate_startup, "环境、数据库类型、实例、Cookie 与双向认证配置")
        self.check("schema", lambda: not schema_check.differences(), "实际表、列、空值约束、主键与 PostgreSQL 字段类型")
        self.check("store", self.store, "来源校验通过且存在启用的管理员")
        self.check("storage", lambda: storage_writable(core.DATA_DIR), "数据卷可创建临时文件、刷盘、回读并删除")
        self.check("capacity", lambda: capacity(core.DATA_DIR), "数据卷剩余空间达到部署设置的下限")
        if self.checks["configuration"]["status"] == "ok":
            self.peers = core.configuration("ATLAS_PEERS_JSON", "{}")
            self.check("business", lambda: self.business(request), "业务模式与专用配置可解析")
        else:
            self.record("business", "unknown", "先修复启动配置再检查业务依赖", True)
        ready = all(entry["status"] == "ok" for entry in self.checks.values() if entry["required"])
        return {"ready": ready, "checks": self.checks}


def public_status(request: Request) -> bool:
    """接收 Request，在实例内缓存公共结论并限制并发探测，返回 bool，异常或冷启动竞争时保守返回 False。"""
    # 只缓存公共布尔值，不复用管理员诊断或任一店铺的配置。避免公开轮询重复刷盘或反射全库。
    state = request.app.state
    valid_until, value = getattr(state, "readiness_result", (0.0, False))
    if time.monotonic() < valid_until:
        return value
    if not _PUBLIC_LOCK.acquire(blocking=False):
        return False
    try:
        value = Report(None).collect(request)["ready"]
        state.readiness_result = (time.monotonic() + _PUBLIC_TTL, value)
        return value
    except Exception:
        return False
    finally:
        _PUBLIC_LOCK.release()


@router.get("/ready")
def ready(request: Request) -> JSONResponse:
    """接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常。"""
    value = public_status(request)
    return JSONResponse({"ready": value}, status_code=200 if value else 503, headers={"Cache-Control": "no-store"})


@router.get("/api/admin/readiness")
def diagnostics(request: Request, me: Actor = Depends(require("admin"))) -> dict:
    """按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException。"""
    return Report(me.shop_id).collect(request)

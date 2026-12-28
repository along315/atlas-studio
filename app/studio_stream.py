"""将兼容聊天服务的原生增量事件转换为经过校验、可以续读的正文预览。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import PrivateAttr, ValidationError
from pydantic_core import from_json

from .studio_adapters import (
    FREE, Copy, ProviderError, Receipt, Result, Topic, endpoint, parse_copy, prompt_messages,
    receipt_for, reject_response, requested_paragraphs, safe_text,
)


def unique_fields(items: list[tuple[str, Any]]) -> dict:
    """拒绝重复字段导致预览和终稿不一致。items 为 JSON 键值元组列表，返回 dict，重名抛 ValueError。"""
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("模型重复返回字段")
    return result


async def frames(response: httpx.Response) -> AsyncIterator[str]:
    """解码有界 SSE。response 为流式 HTTP 响应，逐帧产出 str，大小、编码或帧边界异常抛 ValueError。"""
    tail = bytearray()
    size = 0
    lines = []
    async for packet in response.aiter_bytes():
        size += len(packet)
        if size > 4_000_000:
            raise ValueError("模型增量超出限制")
        tail.extend(packet)
        # 保留跨网络包的半个汉字，只有读到换行符才进行 UTF-8 解码。
        while (end := tail.find(b"\n")) >= 0:
            line = bytes(tail[:end]).removesuffix(b"\r").decode("utf-8")
            del tail[:end + 1]
            if line.startswith("data:"):
                lines.append(line[5:].removeprefix(" "))
            elif not line and lines:
                yield "\n".join(lines)
                lines.clear()
        if len(tail) > 128_000:
            raise ValueError("单行过长")
    if tail or lines:
        raise ValueError("增量响应意外结束")


def ollama_endpoint(url: str) -> bool:
    """识别已明确配置为 Ollama 的聊天端点。url 为完整接口地址 str，返回是否匹配的 bool，非法地址抛 ProviderError。"""
    configured = os.getenv("OLLAMA_HOST", "").strip().rstrip("/")
    if not configured:
        return False
    try:
        host = urlsplit(configured if "://" in configured else "http://" + configured)
        target = urlsplit(url)
        # 同一台机器可以运行多个协议不相同的网关，不能仅凭回环 IP 或模型名推断支持约束解码。
        return (not host.username and not host.password and not host.query and not host.fragment
                and (target.scheme, target.hostname, target.port) == (host.scheme, host.hostname, host.port)
                and target.path == host.path.rstrip("/") + "/v1/chat/completions")
    except ValueError:
        raise ProviderError("本地模型服务地址格式错误", receipt=FREE) from None


def ollama_options(node: str, short_copy: bool) -> dict:
    """生成兼容端点的约束解码参数。node 为节点 str，short_copy 为是否短稿 bool，返回请求配置 dict，非文本节点抛 KeyError。"""
    contract = {"topic": Topic, "writing": Copy}[node]
    # 仅将必需的字符串字段和对象边界交给推理解码器，避免长文本长度被编译为巨大的逐字符语法。
    # 模型输出仍必须经过本地 Pydantic 的完整长度、键名和隐私校验，服务端忽略约束时同样拒绝。
    schema = {"type": "object", "properties": {name: {"type": "string"} for name in contract.model_fields},
              "required": list(contract.model_fields), "additionalProperties": False}
    options = {"temperature": 0, "response_format": {"type": "json_schema", "json_schema": {
        "name": "studio_" + node, "strict": True, "schema": schema}}}
    if node == "topic" or short_copy:
        options["max_tokens"] = 128 if node == "topic" else 320
    return options


def writing_messages(context: dict, node: str, paragraphs: int, local: bool) -> tuple[list[dict], bool]:
    """按业务简报构建流式提示。context 为稿件 dict，node 为节点 str，paragraphs 为段数 int，local 为 Ollama 标记 bool，返回消息列表和短稿标记，缺少简报抛 KeyError。"""
    request = context["brief"] + " " + context["instruction"]
    # 数字篇幅、长文和多段任务由运营要求决定，不能因使用本机模型而截成短稿。
    short = (node == "writing" and paragraphs <= 2 and not re.search(
        r"长文|深度|详细|多语言|双语|[0-9一二三四五六七八九十百千万两]+\s*(?:个)?字", request)
        and bool(re.search(r"简短|精简|短稿|短文|简洁|简要|短篇|简明", request)))
    schema = '{"topic":"具体选题"}' if node == "topic" else '{"title":"中文标题","body":"中文正文"}'
    instructions = "。只返回这个对象，键名必须保持英文，值必须是非空字符串。不要返回输入字段、数组、嵌套对象或代码块。"
    if node == "topic":
        instructions += "用一句简短中文概括选题，不写正文。"
    else:
        if context.get("product_name"):
            instructions += "标题中完整写出提供的商品名称。"
        if short:
            instructions += "正文只写 40 到 80 个汉字，直接说明商品特点和用途，不列提纲。"
        if paragraphs:
            instructions += f"正文必须正好有 {paragraphs} 段，在 body 字符串内部用转义换行符分段。"
    messages = prompt_messages(context, node, schema + instructions)
    if local:
        # 小模型容易复制作为输入的 JSON 对象。用带标签的独立数据行区分资料和唯一输出结构。
        labels = {"product_name": "商品名称", "product_id": "商品编号", "product_details": "商品资料",
                  "brief": "创作简报", "tone": "文风", "topic": "选题", "previous": "参考原稿", "instruction": "修订要求"}
        messages[1]["content"] = "\n".join(
            label + "：" + json.dumps(context[key], ensure_ascii=False)
            for key, label in labels.items() if context.get(key))
    return messages, short


class StudioChat(BaseChatModel):
    """每次模型调用独立持有回执。模型对象不含 API 密钥，避免进入图状态或跟踪元数据。"""

    model_name: str
    request_id: str
    node: str
    short_copy: bool
    _receipt: Receipt = PrivateAttr(default_factory=Receipt)

    @property
    def _llm_type(self) -> str:
        """标明聊天模型通道。无参数，返回模型类型 str，无预期异常。"""
        return "studio-chat-completions"

    @property
    def receipt(self) -> Receipt:
        """读取已观察到的最新费用。无参数，返回不可变 Receipt，无预期异常。"""
        return self._receipt

    def remember(self, payload: dict, response: httpx.Response) -> None:
        """合并跨帧用量和账单。payload 为帧 dict，response 为 HTTP 响应，返回 None，无预期异常。"""
        part = receipt_for(payload, response)
        old = self._receipt
        # 末尾可能只有 usage，不得用空白帧冲掉之前已经确认的实付凭证。
        self._receipt = replace(
            old if part.billing == "pending" or old.billing == "confirmed" else part,
            input_tokens=max(old.input_tokens, part.input_tokens),
            output_tokens=max(old.output_tokens, part.output_tokens),
            provider_id=old.provider_id or part.provider_id,
            pricing_version=part.pricing_version or old.pricing_version,
        )

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None,
                  run_manager: Any = None, **kwargs: Any) -> ChatResult:
        """同步调用同一模型。messages 为消息列表，stop 为可选停止词列表，run_manager 为回调对象，kwargs 为扩展配置，返回 ChatResult，服务异常抛 ProviderError。"""
        async def gather() -> str:
            """收集原生增量。无参数，返回完整文本 str，生成异常向上传递。"""
            return "".join([chunk.text async for chunk in self._astream(messages, stop, run_manager, **kwargs)])

        content = asyncio.run(gather())
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])

    async def _astream(self, messages: list[BaseMessage], stop: list[str] | None = None,
                       run_manager: Any = None, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        """逐帧读取真实聊天增量。messages 为消息列表，stop 为可选停止词列表，run_manager 为回调对象，kwargs 为扩展配置，产出 ChatGenerationChunk，失败抛带回执的 ProviderError。"""
        url, secret = endpoint(False)
        roles = {"system": "system", "human": "user", "ai": "assistant"}
        body = {"model": self.model_name, "stream": True, "stream_options": {"include_usage": True},
                "response_format": {"type": "json_object"},
                "messages": [{"role": roles[m.type], "content": m.content} for m in messages]}
        if ollama_endpoint(url):
            body.update(ollama_options(self.node, self.short_copy))
        if stop:
            body["stop"] = stop
        headers = {"Authorization": "Bearer " + secret, "X-Request-ID": self.request_id,
                   "Idempotency-Key": self.request_id, "Accept": "text/event-stream"}
        stopped = False
        truncated = False
        try:
            async with (asyncio.timeout(180),
                        httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                          timeout=httpx.Timeout(180, connect=5)) as client,
                        client.stream("POST", url, headers=headers, json=body) as response):
                self.remember({}, response)
                if not response.is_success or not response.headers.get("content-type", "").startswith("text/event-stream"):
                    raw = bytearray()
                    async for packet in response.aiter_bytes():
                        raw.extend(packet)
                        if len(raw) > 128_000:
                            raise ValueError
                    plain = httpx.Response(response.status_code, content=bytes(raw),
                                           headers={"x-request-id": self.receipt.provider_id})
                    reject_response(plain)
                    data = plain.json()
                    if isinstance(data, dict):
                        self.remember(data, response)
                    raise ValueError
                async for frame in frames(response):
                    if frame == "[DONE]" and stopped:
                        if truncated:
                            raise ProviderError("模型输出达到长度限制，未形成完整稿件", receipt=self.receipt)
                        return
                    data = json.loads(frame, object_pairs_hook=unique_fields)
                    if not isinstance(data, dict):
                        raise ValueError
                    self.remember(data, response)
                    if "error" in data or self.receipt.billing == "offline":
                        raise ValueError
                    choices = data["choices"]
                    if choices == [] and "usage" in data:
                        continue
                    if not isinstance(choices, list) or len(choices) != 1 or stopped:
                        raise ValueError
                    choice = choices[0]
                    delta = choice["delta"]
                    if (not isinstance(delta, dict) or delta.get("tool_calls") or delta.get("refusal")
                            or choice.get("index", 0) != 0 or choice.get("finish_reason") not in (None, "stop", "length")):
                        raise ValueError
                    text = delta.get("content")
                    if text is not None and not isinstance(text, str):
                        raise ValueError
                    if text:
                        yield ChatGenerationChunk(message=AIMessageChunk(content=text))
                    # 长度截断也要继续接收用量尾帧，结算后再报错，不能将部分正文提升为正式稿。
                    truncated = choice.get("finish_reason") == "length"
                    stopped = truncated or choice.get("finish_reason") == "stop"
                # 正常断开 TCP 不能替代协议结束标记，否则截断 JSON 也会被视为完整稿件。
                raise ValueError
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise ProviderError("连接模型服务失败", retry=True, receipt=FREE) from None
        except (TimeoutError, httpx.TimeoutException):
            raise ProviderError("模型流响应超时，请核对调用记录", receipt=self.receipt) from None
        except (ValueError, KeyError, TypeError, RecursionError, httpx.HTTPError):
            raise ProviderError("模型流中断或格式异常，请核对调用记录", receipt=self.receipt) from None


def preview(raw: str, paragraphs: int) -> str:
    """从未完成的 JSON 中仅取稳定正文。raw 为当前原文 str，paragraphs 为要求的段数 int，返回可显示前缀 str，敏感或超长抛 ValueError。"""
    data = from_json(raw, allow_partial="trailing-strings")
    body = data.get("body") if isinstance(data, dict) else None
    if not isinstance(body, str):
        return ""
    if len(body) > 6000 or not safe_text(body):
        raise ValueError("预览未通过校验")
    if paragraphs:
        body = "\n\n".join(" ".join(p.split()) for p in re.split(r"(?:\r?\n[ \t]*)+", body.strip()))
    # 暂缓输出未封口的数字、英文标识和链接前缀，避免跨帧拼出完整的电话或令牌。
    return re.sub(r"[A-Za-z0-9@._:/+#$%¥￥=\-\s０-９]+$", "", body.lstrip())


async def generate(node: str, model: str, call_id: str, context: dict,
                   publish: Callable[[str, str, int], None]) -> Result:
    """消费模型事件。node、model、call_id 为节点、模型与调用号 str，context 为创作 dict，publish 为同步预览回调，返回 Result，失败抛 ProviderError 或租约异常。"""
    paragraphs = requested_paragraphs(context["brief"], context["instruction"]) if node == "writing" else 0
    messages, short = writing_messages(context, node, paragraphs, ollama_endpoint(endpoint(False)[0]))
    chat = StudioChat(model_name=model, request_id=call_id, node=node, short_copy=short, cache=False)
    start = time.monotonic()
    raw = emitted = ""
    invalid = False
    async for message in chat.astream_events(messages, version="v2", config={"metadata": {"call_id": call_id}}):
        if message["event"] != "on_chat_model_stream":
            continue
        text = message["data"]["chunk"].content
        if not text or invalid:
            continue
        raw += text
        if len(raw) > 24_000:
            invalid = True
            continue
        if node == "writing":
            try:
                visible = preview(raw, paragraphs)
            except ValueError:
                # 半个转义符也可能暂时无法解析，继续消费到尾帧以保留费用和真实用量。
                continue
            if visible.startswith(emitted) and visible != emitted:
                await asyncio.to_thread(publish, call_id, visible[len(emitted):], round((time.monotonic() - start) * 1000))
                emitted = visible
    try:
        if invalid:
            raise ProviderError("模型输出超过最大长度", receipt=chat.receipt)
        if not isinstance(json.loads(raw, object_pairs_hook=unique_fields), dict):
            raise ProviderError("模型输出的顶层结构不是 JSON 对象", receipt=chat.receipt)
        data = parse_copy(raw, node, paragraphs)
        if node == "writing" and not data["body"].startswith(emitted):
            raise ProviderError("模型终稿与已发送的预览不一致", receipt=chat.receipt)
        if node == "writing" and data["body"] != emitted:
            # 只补发末尾此前暂缓的字符。从未生成有效预览时由工作流统一提供终稿快照。
            if emitted:
                await asyncio.to_thread(publish, call_id, data["body"][len(emitted):], round((time.monotonic() - start) * 1000))
        return Result(data, chat.receipt)
    except json.JSONDecodeError:
        raise ProviderError("模型输出不是完整的 JSON 对象", receipt=chat.receipt) from None
    except ValidationError:
        # 不回显错误路径，额外字段的名称也可能包含用户隐私或模型泄露的原始提示。
        raise ProviderError("模型输出字段、类型或长度与稿件要求不符", receipt=chat.receipt) from None
    except (TypeError, ValueError, RecursionError):
        raise ProviderError("模型输出含重复字段或未通过段数与内容校验", receipt=chat.receipt) from None

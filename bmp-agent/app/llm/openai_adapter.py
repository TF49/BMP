import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

from openai import APITimeoutError, AsyncOpenAI
from pydantic import BaseModel, ValidationError

from app.core.config import AppSettings
from app.llm.base import (
    ModelConfigurationError,
    ModelProviderError,
    ModelResponseError,
    ModelTimeoutError,
)
from app.llm.schemas import ChatMessage, ChatResult

logger = logging.getLogger("bmp_agent.llm")


class OpenAICompatibleChatModel:
    def __init__(self, settings: AppSettings, client: Any | None = None) -> None:
        if client is None and not settings.openai_api_key:
            raise ModelConfigurationError("model API key is not configured")
        self._settings = settings
        self._client = client or AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            timeout=settings.llm_timeout_seconds,
            default_headers={"User-Agent": settings.openai_user_agent},
        )

    async def generate(self, messages: Sequence[ChatMessage]) -> ChatResult:
        return await self._complete(messages)

    async def generate_structured[T: BaseModel](
        self,
        messages: Sequence[ChatMessage],
        response_model: type[T],
    ) -> T:
        # 针对第三方中转站的 /v1/responses 接口设为 strict: False，
        # 避免中转在上游计算 Pushdown Automaton 强约束语法时挂起卡死（响应时间由 60s+ 降至 5s）。
        # strict=True 要求 schema 中每个 object 必须包含 additionalProperties: false，
        # 而 Pydantic 默认生成的 schema 不含该字段，会导致中转站返回 400 invalid_json_schema 错误。
        raw_schema = response_model.model_json_schema()
        clean_schema = _sanitize_schema(raw_schema)
        schema_format: dict[str, object] = {
            "type": "json_schema",
            "name": response_model.__name__,
            "schema": clean_schema,
            "strict": False,
        }
        result = await self._complete(messages, response_format=schema_format)
        try:
            return response_model.model_validate_json(result.content)
        except (ValidationError, ValueError) as exc:
            raise ModelResponseError("structured response validation failed") from exc

    async def health_check(self) -> bool:
        result = await self.generate([ChatMessage(role="user", content="Reply with OK.")])
        return bool(result.content)

    async def generate_stream(self, messages: Sequence[ChatMessage]) -> AsyncIterator[str]:
        """真流式文本生成：逐 token chunk 向上层 yield，避免等待全量响应。"""
        async for chunk in self._complete_stream(messages):
            yield chunk

    async def _complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        response_format: dict[str, object] | None = None,
    ) -> ChatResult:
        """非流式调用 /v1/responses，等待完整响应后返回。"""
        messages_payload = [message.model_dump() for message in messages]

        # 使用中转站要求的 /v1/responses 端点
        request: dict[str, Any] = {
            "model": self._settings.openai_model,
            "input": messages_payload,
        }
        if response_format is not None:
            request["text"] = {"format": response_format}

        try:
            response = await self._client.responses.create(**request)
        except (APITimeoutError, TimeoutError) as exc:
            raise ModelTimeoutError() from exc
        except Exception as exc:
            raise ModelProviderError() from exc

        content = getattr(response, "output_text", None)
        if not isinstance(content, str) or not content.strip():
            raise ModelResponseError("model returned an empty response")

        usage = getattr(response, "usage", None)
        return ChatResult(
            content=content.strip(),
            model=str(getattr(response, "model", self._settings.openai_model)),
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        )

    async def _complete_stream(
        self,
        messages: Sequence[ChatMessage],
    ) -> AsyncIterator[str]:
        """调用 /v1/responses 的流式接口（stream=True），逐 chunk yield 增量文本。

        Responses API 流式事件结构（openai-python >= 1.x）：
        - event.delta  → 增量文本字符串（主要路径）
        注意：event.output_text 是全量累积文本，不可用作增量 fallback。
        未知事件类型会记录 debug 日志但不中断流。
        """
        messages_payload = [message.model_dump() for message in messages]
        request: dict[str, Any] = {
            "model": self._settings.openai_model,
            "input": messages_payload,
            "stream": True,
        }
        try:
            stream = await self._client.responses.create(**request)
            async for event in stream:
                delta = getattr(event, "delta", None)
                if isinstance(delta, str) and delta:
                    yield delta
                else:
                    # 记录未知事件类型，便于调试新版 SDK 的事件结构变化
                    event_type = getattr(event, "type", type(event).__name__)
                    logger.debug("_complete_stream: skipping event type=%s", event_type)
        except (APITimeoutError, TimeoutError) as exc:
            raise ModelTimeoutError() from exc
        except Exception as exc:
            raise ModelProviderError() from exc



def _sanitize_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """对 Pydantic 生成的 JSON Schema 进行净化，使其兼容 OpenAI strict 模式校验。

    主要处理两类问题：
    1. object 类型缺少 additionalProperties: false —— strict 模式必须为 false。
    2. anyOf: [{type: X}, {type: null}] 可空字段写法 —— 改写为 type: [X, null]，
       避免部分中转站在解析联合类型时产生额外校验开销或报错。
    """
    import copy

    schema = copy.deepcopy(schema)
    _walk_schema(schema)
    return schema


def _walk_schema(node: Any) -> None:
    """递归遍历 schema 节点并原地修改。"""
    if not isinstance(node, dict):
        return

    # 处理 anyOf: [{type: X}, {type: null}] → type: [X, null]
    any_of = node.get("anyOf")
    if isinstance(any_of, list):
        types_only = all(
            isinstance(item, dict) and list(item.keys()) == ["type"]
            for item in any_of
        )
        if types_only:
            node["type"] = [item["type"] for item in any_of]
            del node["anyOf"]

    # object 类型注入 additionalProperties: false
    if node.get("type") == "object":
        node.setdefault("additionalProperties", False)

    # 递归子节点
    for key in ("properties", "items", "definitions", "$defs"):
        child = node.get(key)
        if isinstance(child, dict):
            for v in child.values():
                _walk_schema(v)
        elif isinstance(child, list):
            for v in child:
                _walk_schema(v)

    for key in ("allOf", "anyOf", "oneOf"):
        for item in node.get(key, []):
            _walk_schema(item)

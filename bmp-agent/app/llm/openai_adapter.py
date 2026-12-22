import json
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
from app.llm.schemas import ChatMessage, ChatResult, ToolCall, ToolDefinition

logger = logging.getLogger("bmp_agent.llm")


class OpenAICompatibleChatModel:
    supports_tool_calling: bool = True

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
        if hasattr(self._client, "chat"):
            return await self._complete_chat(messages)
        return await self._complete_via_responses(messages)

    async def generate_structured[T: BaseModel](
        self,
        messages: Sequence[ChatMessage],
        response_model: type[T],
    ) -> T:
        if hasattr(self._client, "chat"):
            return await self._structured_via_chat(messages, response_model)
        return await self._structured_via_responses(messages, response_model)

    async def generate_with_tools(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition],
        *,
        tool_choice: str = "auto",
    ) -> ChatResult:
        """原生 Tool Calling：返回文本回复或一批待执行 ToolCall。"""
        if hasattr(self._client, "chat"):
            return await self._complete_chat_with_tools(messages, tools, tool_choice=tool_choice)
        return await self._complete_responses_with_tools(messages, tools, tool_choice=tool_choice)

    async def health_check(self) -> bool:
        result = await self.generate([ChatMessage(role="user", content="Reply with OK.")])
        return bool(result.content)

    async def generate_stream(self, messages: Sequence[ChatMessage]) -> AsyncIterator[str]:
        """真流式文本生成：逐 token chunk 向上层 yield，避免等待全量响应。"""
        if hasattr(self._client, "chat"):
            async for chunk in self._complete_stream_chat(messages):
                yield chunk
        else:
            async for chunk in self._complete_stream_responses(messages):
                yield chunk

    async def _complete_chat(self, messages: Sequence[ChatMessage]) -> ChatResult:
        """调用标准的 OpenAI /v1/chat/completions 接口。"""
        messages_payload: Any = [message.to_basic_payload() for message in messages]
        try:
            resp = await self._client.chat.completions.create(
                model=self._settings.openai_model,
                messages=messages_payload,
            )
        except (APITimeoutError, TimeoutError) as exc:
            logger.warning("LLM chat completion request timed out: %s", exc)
            raise ModelTimeoutError() from exc
        except Exception as exc:
            logger.exception("LLM chat completion request failed: %s", exc)
            raise ModelProviderError() from exc

        choice = resp.choices[0] if resp.choices else None
        content = choice.message.content if choice and choice.message else None
        if not isinstance(content, str) or not content.strip():
            raise ModelResponseError("model returned an empty response")

        usage = getattr(resp, "usage", None)
        return ChatResult(
            content=content.strip(),
            model=str(getattr(resp, "model", self._settings.openai_model)),
            input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        )

    async def _complete_chat_with_tools(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition],
        *,
        tool_choice: str = "auto",
    ) -> ChatResult:
        """调用 /v1/chat/completions 原生 Function Calling。"""
        messages_payload: Any = [message.to_openai_chat_payload() for message in messages]
        tools_payload: Any = [tool.to_openai_chat_tool() for tool in tools]
        kwargs: dict[str, Any] = {
            "model": self._settings.openai_model,
            "messages": messages_payload,
        }
        if tools_payload:
            kwargs["tools"] = tools_payload
            kwargs["tool_choice"] = tool_choice

        try:
            resp = await self._client.chat.completions.create(**kwargs)
        except (APITimeoutError, TimeoutError) as exc:
            logger.warning("LLM tool-calling request timed out: %s", exc)
            raise ModelTimeoutError() from exc
        except Exception as exc:
            logger.exception("LLM tool-calling request failed: %s", exc)
            raise ModelProviderError() from exc

        choice = resp.choices[0] if resp.choices else None
        msg = choice.message if choice else None
        raw_content = getattr(msg, "content", None)
        content = raw_content.strip() if isinstance(raw_content, str) else ""
        parsed_calls = _parse_chat_tool_calls(getattr(msg, "tool_calls", None))

        if not content and not parsed_calls:
            raise ModelResponseError("model returned an empty response")

        usage = getattr(resp, "usage", None)
        return ChatResult(
            content=content,
            model=str(getattr(resp, "model", self._settings.openai_model)),
            input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
            tool_calls=parsed_calls,
        )

    async def _complete_responses_with_tools(
        self,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition],
        *,
        tool_choice: str = "auto",
    ) -> ChatResult:
        """调用 /v1/responses 原生 Function Calling。"""
        input_items = _build_responses_input(messages)
        request: dict[str, Any] = {
            "model": self._settings.openai_model,
            "input": input_items,
        }
        if tools:
            request["tools"] = [tool.to_openai_responses_tool() for tool in tools]
            request["tool_choice"] = tool_choice

        try:
            resp = await self._client.responses.create(**request)
        except (APITimeoutError, TimeoutError) as exc:
            raise ModelTimeoutError() from exc
        except Exception as exc:
            raise ModelProviderError() from exc

        raw_content = getattr(resp, "output_text", None)
        content = raw_content.strip() if isinstance(raw_content, str) else ""
        parsed_calls = _parse_responses_tool_calls(getattr(resp, "output", None))

        if not content and not parsed_calls:
            raise ModelResponseError("model returned an empty response")

        usage = getattr(resp, "usage", None)
        return ChatResult(
            content=content,
            model=str(getattr(resp, "model", self._settings.openai_model)),
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
            tool_calls=parsed_calls,
        )

    async def _structured_via_chat[T: BaseModel](
        self,
        messages: Sequence[ChatMessage],
        response_model: type[T],
    ) -> T:
        """优先使用 beta.chat.completions.parse 进行标准结构化提取，失败时降级到 json_object。"""
        messages_payload: Any = [message.to_basic_payload() for message in messages]
        try:
            resp = await self._client.beta.chat.completions.parse(
                model=self._settings.openai_model,
                messages=messages_payload,
                response_format=response_model,
            )
            parsed = (
                resp.choices[0].message.parsed
                if resp.choices and resp.choices[0].message
                else None
            )
            if parsed is not None:
                return parsed
            raw = (resp.choices[0].message.content or "").strip()
            if not raw:
                raise ModelResponseError("model returned an empty response")
            return response_model.model_validate_json(raw)
        except ModelResponseError:
            raise
        except (APITimeoutError, TimeoutError) as exc:
            logger.warning("LLM structured request timed out: %s", exc)
            raise ModelTimeoutError() from exc
        except (ValidationError, ValueError) as exc:
            logger.warning("LLM structured validation failed: %s", exc)
            raise ModelResponseError("structured response validation failed") from exc
        except Exception as exc:
            logger.warning(
                "beta.chat.completions.parse failed (%s), attempting json_object fallback", exc
            )
            try:
                json_format: Any = {"type": "json_object"}
                resp = await self._client.chat.completions.create(
                    model=self._settings.openai_model,
                    messages=messages_payload,
                    response_format=json_format,
                )
                choice = resp.choices[0] if resp.choices else None
                content = choice.message.content if choice and choice.message else None
                if not isinstance(content, str) or not content.strip():
                    raise ModelResponseError("model returned an empty response")
                return response_model.model_validate_json(content.strip())
            except ModelResponseError:
                raise
            except (APITimeoutError, TimeoutError) as exc_fb:
                logger.warning("LLM fallback structured request timed out: %s", exc_fb)
                raise ModelTimeoutError() from exc_fb
            except (ValidationError, ValueError) as exc_fb:
                logger.warning("LLM fallback validation failed: %s", exc_fb)
                raise ModelResponseError("structured response validation failed") from exc_fb
            except Exception as exc_fb:
                logger.exception("LLM structured request completely failed: %s", exc_fb)
                raise ModelProviderError() from exc_fb

    async def _complete_stream_chat(
        self,
        messages: Sequence[ChatMessage],
    ) -> AsyncIterator[str]:
        """调用 /v1/chat/completions 的流式接口（stream=True）。"""
        messages_payload: Any = [message.to_basic_payload() for message in messages]
        try:
            stream: Any = await self._client.chat.completions.create(
                model=self._settings.openai_model,
                messages=messages_payload,
                stream=True,
            )
            async for chunk in stream:
                delta = (
                    chunk.choices[0].delta.content
                    if chunk.choices and chunk.choices[0].delta
                    else None
                )
                if isinstance(delta, str) and delta:
                    yield delta
        except (APITimeoutError, TimeoutError) as exc:
            logger.warning("LLM stream request timed out: %s", exc)
            raise ModelTimeoutError() from exc
        except Exception as exc:
            logger.exception("LLM stream request failed: %s", exc)
            raise ModelProviderError() from exc

    async def _structured_via_responses[T: BaseModel](
        self,
        messages: Sequence[ChatMessage],
        response_model: type[T],
    ) -> T:
        raw_schema = response_model.model_json_schema()
        clean_schema = _sanitize_schema(raw_schema)
        schema_format: dict[str, object] = {
            "type": "json_schema",
            "name": response_model.__name__,
            "schema": clean_schema,
            "strict": True,
        }
        result = await self._complete_via_responses(messages, response_format=schema_format)
        try:
            return response_model.model_validate_json(result.content)
        except (ValidationError, ValueError) as exc:
            raise ModelResponseError("structured response validation failed") from exc

    async def _complete_via_responses(
        self,
        messages: Sequence[ChatMessage],
        *,
        response_format: dict[str, object] | None = None,
    ) -> ChatResult:
        """非流式调用 /v1/responses，等待完整响应后返回。兼容 FakeClient 单元测试。"""
        messages_payload = [message.to_basic_payload() for message in messages]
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

    async def _complete_stream_responses(
        self,
        messages: Sequence[ChatMessage],
    ) -> AsyncIterator[str]:
        """调用 /v1/responses 流式接口。"""
        messages_payload = [message.to_basic_payload() for message in messages]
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
                    event_type = getattr(event, "type", type(event).__name__)
                    logger.debug("_complete_stream: skipping event type=%s", event_type)
        except (APITimeoutError, TimeoutError) as exc:
            raise ModelTimeoutError() from exc
        except Exception as exc:
            raise ModelProviderError() from exc


def _parse_json_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            logger.warning("failed to parse tool call JSON arguments")
    return {}


def _parse_chat_tool_calls(raw_calls: Any) -> list[ToolCall]:
    if not raw_calls:
        return []
    calls: list[ToolCall] = []
    for idx, item in enumerate(raw_calls):
        fn = getattr(item, "function", None)
        name = getattr(fn, "name", None) if fn is not None else getattr(item, "name", None)
        raw_args = (
            getattr(fn, "arguments", None) if fn is not None else getattr(item, "arguments", None)
        )
        call_id = str(getattr(item, "id", None) or f"call_{idx}")
        if isinstance(name, str) and name.strip():
            calls.append(
                ToolCall(
                    id=call_id,
                    name=name.strip(),
                    arguments=_parse_json_arguments(raw_args),
                )
            )
    return calls


def _parse_responses_tool_calls(output_items: Any) -> list[ToolCall]:
    if not output_items:
        return []
    calls: list[ToolCall] = []
    for idx, item in enumerate(output_items):
        item_type = getattr(item, "type", None)
        if item_type != "function_call":
            continue
        name = getattr(item, "name", None)
        call_id = str(getattr(item, "call_id", None) or getattr(item, "id", None) or f"call_{idx}")
        raw_args = getattr(item, "arguments", None)
        if isinstance(name, str) and name.strip():
            calls.append(
                ToolCall(
                    id=call_id,
                    name=name.strip(),
                    arguments=_parse_json_arguments(raw_args),
                )
            )
    return calls


def _build_responses_input(messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": msg.tool_call_id or "",
                    "output": msg.content,
                }
            )
        elif msg.role == "assistant" and msg.tool_calls:
            if msg.content:
                items.append({"role": "assistant", "content": msg.content})
            for tc in msg.tool_calls:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tc.id,
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                    }
                )
        else:
            items.append({"role": msg.role, "content": msg.content})
    return items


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
            isinstance(item, dict) and list(item.keys()) == ["type"] for item in any_of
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

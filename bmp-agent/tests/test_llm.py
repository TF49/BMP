import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APITimeoutError
from pydantic import BaseModel

from app.core.config import AppSettings
from app.llm.base import (
    ModelConfigurationError,
    ModelProviderError,
    ModelResponseError,
    ModelTimeoutError,
)
from app.llm.openai_adapter import OpenAICompatibleChatModel
from app.llm.schemas import ChatMessage


class FakeResponses:
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


class FakeClient:
    def __init__(self, responses: FakeResponses) -> None:
        self.responses = responses


def response(content: str | None, model: str = "test-model") -> Any:
    return SimpleNamespace(
        output_text=content,
        model=model,
        usage=SimpleNamespace(input_tokens=4, output_tokens=2),
    )


def model_settings() -> AppSettings:
    return AppSettings(
        _env_file=None,
        app_env="test",
        openai_api_key="test-key",
        openai_base_url="https://model.example/v1",
        openai_model="test-model",
        llm_timeout_seconds=12,
    )


async def test_generate_returns_normalized_chat_result() -> None:
    responses = FakeResponses(response("hello"))
    model = OpenAICompatibleChatModel(model_settings(), client=FakeClient(responses))

    result = await model.generate([ChatMessage(role="user", content="hi")])

    assert result.content == "hello"
    assert result.model == "test-model"
    assert result.input_tokens == 4
    assert result.output_tokens == 2
    assert responses.calls == [
        {
            "model": "test-model",
            "input": [{"role": "user", "content": "hi"}],
        }
    ]


async def test_generate_structured_validates_pydantic_model() -> None:
    class Intent(BaseModel):
        venue: str
        hour: int

    responses = FakeResponses(response('{"venue":"north","hour":15}'))
    model = OpenAICompatibleChatModel(model_settings(), client=FakeClient(responses))

    result = await model.generate_structured(
        [ChatMessage(role="user", content="book north at 3pm")], Intent
    )

    assert result == Intent(venue="north", hour=15)
    # Verify the request uses json_schema (not the weaker json_object) so
    # the model receives the exact Pydantic schema and strict mode applies.
    sent_format = responses.calls[0]["text"]["format"]
    assert sent_format["type"] == "json_schema"
    assert sent_format["name"] == "Intent"
    assert sent_format["strict"] is True
    assert sent_format["schema"]["properties"]["venue"]["type"] == "string"
    assert sent_format["schema"]["properties"]["hour"]["type"] == "integer"


@pytest.mark.parametrize("content", [None, "", "   "])
async def test_generate_rejects_empty_content(content: str | None) -> None:
    model = OpenAICompatibleChatModel(
        model_settings(), client=FakeClient(FakeResponses(response(content)))
    )

    with pytest.raises(ModelResponseError, match="empty response"):
        await model.generate([ChatMessage(role="user", content="hi")])


async def test_generate_structured_rejects_invalid_json() -> None:
    model = OpenAICompatibleChatModel(
        model_settings(), client=FakeClient(FakeResponses(response("not-json")))
    )

    with pytest.raises(ModelResponseError, match="structured response validation failed"):
        await model.generate_structured(
            [ChatMessage(role="user", content="return json")], SimpleSchema
        )


async def test_timeout_is_converted_without_provider_details() -> None:
    timeout = APITimeoutError(request=httpx.Request("POST", "https://model.example/v1"))
    model = OpenAICompatibleChatModel(
        model_settings(), client=FakeClient(FakeResponses(error=timeout))
    )

    with pytest.raises(ModelTimeoutError, match="model request timed out"):
        await model.generate([ChatMessage(role="user", content="hi")])


async def test_provider_error_is_sanitized() -> None:
    model = OpenAICompatibleChatModel(
        model_settings(),
        client=FakeClient(FakeResponses(error=RuntimeError("secret provider detail"))),
    )

    with pytest.raises(ModelProviderError) as exc_info:
        await model.generate([ChatMessage(role="user", content="hi")])

    assert str(exc_info.value) == "model provider request failed"
    assert "secret provider detail" not in str(exc_info.value)


def test_missing_api_key_fails_before_network_client_is_created() -> None:
    settings = AppSettings(_env_file=None, app_env="test", openai_api_key="")

    with pytest.raises(ModelConfigurationError, match="API key is not configured"):
        OpenAICompatibleChatModel(settings)


async def test_health_check_uses_small_text_request() -> None:
    responses = FakeResponses(response("OK"))
    model = OpenAICompatibleChatModel(model_settings(), client=FakeClient(responses))

    assert await model.health_check() is True
    assert responses.calls[0]["input"] == [{"role": "user", "content": "Reply with OK."}]


class SimpleSchema(BaseModel):
    value: str


@pytest.mark.live_llm
@pytest.mark.enable_socket
async def test_live_model_connection() -> None:
    api_key = os.getenv("OPENAI_API_KEY")
    model_name = os.getenv("OPENAI_MODEL")
    if not api_key or not model_name:
        pytest.skip("OPENAI_API_KEY and OPENAI_MODEL are required")

    settings = AppSettings(
        _env_file=None,
        app_env="test",
        openai_api_key=api_key,
        openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        openai_model=model_name,
    )
    model = OpenAICompatibleChatModel(settings)

    assert await model.health_check() is True


class FakeStreamIter:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def __aiter__(self) -> "FakeStreamIter":
        return self

    async def __anext__(self) -> Any:
        if not self._items:
            raise StopAsyncIteration
        return self._items.pop(0)


async def test_chat_client_generate() -> None:
    chat_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="chat reply"))],
        model="test-chat",
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(return_value=chat_resp)
            )
        ),
        beta=SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(parse=AsyncMock())
            )
        ),
    )
    model = OpenAICompatibleChatModel(model_settings(), client=client)
    res = await model.generate([ChatMessage(role="user", content="hello")])
    assert res.content == "chat reply"
    assert res.input_tokens == 10
    assert res.output_tokens == 5


async def test_chat_client_generate_structured_parse() -> None:
    parse_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(parsed=SimpleSchema(value="parsed_val"), content=None))]
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock())
        ),
        beta=SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(parse=AsyncMock(return_value=parse_resp))
            )
        ),
    )
    model = OpenAICompatibleChatModel(model_settings(), client=client)
    res = await model.generate_structured([ChatMessage(role="user", content="req")], SimpleSchema)
    assert res.value == "parsed_val"


async def test_chat_client_generate_structured_fallback() -> None:
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(
                    return_value=SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content='{"value":"from_fb"}'))]
                    )
                )
            )
        ),
        beta=SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(parse=AsyncMock(side_effect=RuntimeError("parse not supported")))
            )
        ),
    )
    model = OpenAICompatibleChatModel(model_settings(), client=client)
    res = await model.generate_structured([ChatMessage(role="user", content="req")], SimpleSchema)
    assert res.value == "from_fb"


async def test_chat_client_generate_stream() -> None:
    stream_chunks = [
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="hello "))]),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="world"))]),
    ]
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(return_value=FakeStreamIter(stream_chunks))
            )
        )
    )
    model = OpenAICompatibleChatModel(model_settings(), client=client)
    chunks = [c async for c in model.generate_stream([ChatMessage(role="user", content="hi")])]
    assert chunks == ["hello ", "world"]


async def test_chat_client_generate_with_tools() -> None:
    from app.llm.schemas import ToolCall, ToolDefinition

    fn_call = SimpleNamespace(
        id="call_abc",
        function=SimpleNamespace(name="get_overview", arguments='{"venue_id": 1}'),
    )
    chat_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[fn_call]))],
        model="test-chat",
        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=8),
    )
    create_mock = AsyncMock(return_value=chat_resp)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create_mock)))
    model = OpenAICompatibleChatModel(model_settings(), client=client)

    tools = [
        ToolDefinition(
            name="get_overview",
            description="查询经营总览",
            parameters={"type": "object", "properties": {"venue_id": {"type": "integer"}}},
        )
    ]
    messages = [
        ChatMessage(role="system", content="sys"),
        ChatMessage(role="user", content="查1号馆总览"),
        ChatMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="call_prev", name="get_overview", arguments={"venue_id": 1})],
        ),
        ChatMessage(role="tool", tool_call_id="call_prev", name="get_overview", content='{"ok":true}'),
    ]

    result = await model.generate_with_tools(messages, tools)
    assert result.content == ""
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].id == "call_abc"
    assert result.tool_calls[0].name == "get_overview"
    assert result.tool_calls[0].arguments == {"venue_id": 1}
    assert result.input_tokens == 20
    assert result.output_tokens == 8

    sent_kwargs = create_mock.call_args.kwargs
    assert sent_kwargs["tools"][0]["function"]["name"] == "get_overview"
    assert sent_kwargs["messages"][2]["tool_calls"][0]["id"] == "call_prev"
    assert sent_kwargs["messages"][3]["role"] == "tool"


async def test_responses_client_generate_with_tools() -> None:
    from app.llm.schemas import ToolDefinition

    fn_item = SimpleNamespace(
        type="function_call",
        call_id="call_resp_1",
        name="list_venues",
        arguments="{}",
    )
    resp_obj = SimpleNamespace(
        output_text="",
        output=[fn_item],
        model="test-responses",
        usage=SimpleNamespace(input_tokens=15, output_tokens=6),
    )
    responses = FakeResponses(resp_obj)
    model = OpenAICompatibleChatModel(model_settings(), client=FakeClient(responses))

    tools = [ToolDefinition(name="list_venues", description="列举场馆", parameters={"type": "object"})]
    result = await model.generate_with_tools([ChatMessage(role="user", content="有哪些馆")], tools)
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].id == "call_resp_1"
    assert result.tool_calls[0].name == "list_venues"
    assert responses.calls[0]["tools"][0]["name"] == "list_venues"



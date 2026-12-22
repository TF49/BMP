"""共享的原生 Tool Calling 调度引擎（供预订 / 经营分析 / 场馆客服三智能体复用）。

设计要点：
- 统一管理受控工具白名单（Pydantic 参数校验 + JSON Schema 导出 + 角色裁剪）。
- 支持模型单轮并行调用多个 Tool，以及多步推理与工具报错自愈。
- 支持 ``stop_after_success`` 闸门：例如预订 Agent 在 ``quote_booking`` 拿到 Java 精确报价后
  立即中断循环并交由 LangGraph ``interrupt()`` 人工确认，绝不允许模型自行跳过确认建单。
- 全程透传受控动作（如 ECharts 配置、转人工单）与引用来源，确保确定性数据不经由模型篡改。
"""

import asyncio
import base64
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from app.llm.schemas import ChatMessage, ToolCall, ToolDefinition
from app.tools.base import ToolError, ToolPermissionError

logger = logging.getLogger("bmp_agent.tool_calling")


@dataclass(slots=True)
class ToolExecutionOutcome:
    """单次工具执行返回：给模型的观察文本 + 给前端的受控结构化副作用。"""

    content: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    references: list[dict[str, Any]] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)
    error: bool = False
    permission_denied: bool = False


@dataclass(slots=True)
class RegisteredTool:
    """注册在受控白名单中的单个可执行工具。"""

    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any], Awaitable[ToolExecutionOutcome]]
    progress_label: str = "正在调用业务工具…"
    stop_after_success: bool = False
    allowed_roles: frozenset[str] | None = None

    def to_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            parameters=self.args_model.model_json_schema(),
        )


@dataclass(slots=True)
class ToolLoopResult:
    """原生 Tool Calling 循环的最终聚合结果。"""

    content: str
    tool_calls: list[str] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    references: list[dict[str, Any]] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)
    tokens_used: int = 0
    stopped_early: bool = False
    permission_denied: bool = False


def supports_native_tool_calling(model: Any) -> bool:
    """仅当模型显式声明支持原生 Tool Calling 且提供 ``generate_with_tools`` 时返回 True。"""
    return (
        model is not None
        and getattr(model, "supports_tool_calling", False) is True
        and callable(getattr(model, "generate_with_tools", None))
    )


def extract_role_from_context_token(context_token: str | None) -> str | None:
    """从签名上下文载荷中提取角色字符串，仅用于前端/工具清单裁剪（权威鉴权仍在 Java 侧）。"""
    if not context_token or "." not in context_token:
        return None
    try:
        payload_b64 = context_token.split(".", 1)[0]
        padding = "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8")
        payload = json.loads(decoded)
        role = payload.get("role")
        if isinstance(role, str) and role.strip():
            return role.strip().upper()
    except Exception:
        return None
    return None


def filter_tools_for_role(
    tools: Sequence[RegisteredTool],
    role: str | None,
) -> list[RegisteredTool]:
    """按已认证角色裁剪暴露给模型的工具白名单（未识别角色时交由 Java Tool 层兜底裁决）。"""
    if not role:
        return list(tools)
    normalized = role.upper()
    return [
        tool
        for tool in tools
        if tool.allowed_roles is None or normalized in tool.allowed_roles
    ]


async def run_tool_calling_loop(
    *,
    model: Any,
    system_prompt: str,
    user_message: str,
    tools: Sequence[RegisteredTool],
    max_rounds: int = 5,
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> ToolLoopResult:
    """执行标准多轮原生 Tool Calling 循环（支持并行调用、参数校验与报错自愈）。"""
    tool_map: dict[str, RegisteredTool] = {tool.name: tool for tool in tools}
    definitions = [tool.to_definition() for tool in tools]

    messages: list[ChatMessage] = [
        ChatMessage(role="system", content=system_prompt),
        ChatMessage(role="user", content=user_message),
    ]

    called_tools: list[str] = []
    actions: list[dict[str, Any]] = []
    references: list[dict[str, Any]] = []
    artifacts: dict[str, Any] = {}
    tokens_used = 0
    permission_denied = False
    last_content = ""

    for _round in range(max_rounds):
        result = await model.generate_with_tools(messages, definitions)
        tokens_used += int(getattr(result, "input_tokens", 0) or 0) + int(
            getattr(result, "output_tokens", 0) or 0
        )
        if result.content:
            last_content = result.content

        if not result.tool_calls:
            return ToolLoopResult(
                content=result.content or last_content,
                tool_calls=called_tools,
                actions=actions,
                references=references,
                artifacts=artifacts,
                tokens_used=tokens_used,
                stopped_early=False,
                permission_denied=permission_denied,
            )

        messages.append(
            ChatMessage(
                role="assistant",
                content=result.content,
                tool_calls=list(result.tool_calls),
            )
        )

        # 并行执行本轮模型发出的全部 ToolCall（保持顺序返回给模型）
        outcomes = await asyncio.gather(
            *[
                _execute_single_tool_call(call, tool_map, on_progress=on_progress)
                for call in result.tool_calls
            ]
        )

        should_stop_early = False
        for call, (recorded_name, outcome, stop_flag) in zip(
            result.tool_calls, outcomes, strict=True
        ):
            if recorded_name:
                called_tools.append(recorded_name)
            actions.extend(outcome.actions)
            references.extend(outcome.references)
            artifacts.update(outcome.artifacts)
            if outcome.permission_denied:
                permission_denied = True
            if stop_flag and not outcome.error:
                should_stop_early = True

            messages.append(
                ChatMessage(
                    role="tool",
                    tool_call_id=call.id,
                    name=call.name,
                    content=outcome.content,
                )
            )

        if should_stop_early:
            return ToolLoopResult(
                content=last_content,
                tool_calls=called_tools,
                actions=actions,
                references=references,
                artifacts=artifacts,
                tokens_used=tokens_used,
                stopped_early=True,
                permission_denied=permission_denied,
            )

    # 达到最大轮次后做一次无工具的最终文本汇总，确保给用户明确答复
    final_result = await model.generate_with_tools(messages, [], tool_choice="none")
    tokens_used += int(getattr(final_result, "input_tokens", 0) or 0) + int(
        getattr(final_result, "output_tokens", 0) or 0
    )
    return ToolLoopResult(
        content=final_result.content or last_content,
        tool_calls=called_tools,
        actions=actions,
        references=references,
        artifacts=artifacts,
        tokens_used=tokens_used,
        stopped_early=False,
        permission_denied=permission_denied,
    )


async def _execute_single_tool_call(
    call: ToolCall,
    tool_map: dict[str, RegisteredTool],
    *,
    on_progress: Callable[[str], Awaitable[None]] | None,
) -> tuple[str | None, ToolExecutionOutcome, bool]:
    spec = tool_map.get(call.name)
    if spec is None:
        return (
            None,
            ToolExecutionOutcome(
                content=json.dumps(
                    {
                        "error": True,
                        "message": f"工具 '{call.name}' 不存在或当前角色无权调用，请仅使用已提供的工具。",
                    },
                    ensure_ascii=False,
                ),
                error=True,
                permission_denied=True,
            ),
            False,
        )

    if on_progress is not None:
        await on_progress(spec.progress_label)

    try:
        parsed_args = spec.args_model.model_validate(call.arguments)
    except ValidationError as exc:
        return (
            spec.name,
            ToolExecutionOutcome(
                content=json.dumps(
                    {
                        "error": True,
                        "message": f"工具参数校验失败，请修正参数后重试：{exc.errors(include_url=False)}",
                    },
                    ensure_ascii=False,
                ),
                error=True,
            ),
            False,
        )

    try:
        outcome = await spec.handler(parsed_args)
        return spec.name, outcome, spec.stop_after_success
    except ToolPermissionError as exc:
        logger.info("tool %s denied by Java RBAC: %s", spec.name, exc)
        return (
            spec.name,
            ToolExecutionOutcome(
                content=json.dumps(
                    {
                        "error": True,
                        "code": 403,
                        "message": f"权限不足：{exc.message}。请礼貌告知用户无权访问该范围数据，切勿编造。",
                    },
                    ensure_ascii=False,
                ),
                error=True,
                permission_denied=True,
            ),
            False,
        )
    except ToolError as exc:
        logger.warning("tool %s failed with domain error: %s", spec.name, exc)
        return (
            spec.name,
            ToolExecutionOutcome(
                content=json.dumps(
                    {
                        "error": True,
                        "code": exc.status_code,
                        "message": f"业务查询失败：{exc.message}",
                    },
                    ensure_ascii=False,
                ),
                error=True,
            ),
            False,
        )
    except Exception as exc:
        logger.exception("tool %s raised unexpected error: %s", spec.name, exc)
        return (
            spec.name,
            ToolExecutionOutcome(
                content=json.dumps(
                    {
                        "error": True,
                        "message": "下游业务服务暂时不可用，请提示用户稍后重试或使用传统功能页。",
                    },
                    ensure_ascii=False,
                ),
                error=True,
            ),
            False,
        )

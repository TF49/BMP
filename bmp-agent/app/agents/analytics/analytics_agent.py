"""经营分析 Agent：支持原生 Tool Calling 多步/并行聚合查询，并保留离线确定性降级。

核心安全不变量：
- 严禁模型生成或执行任意 SQL，仅暴露 6 个受控只读经营聚合 Tool + 实时场态只读 Tool。
- 身份与场馆范围完全由 Java Tool 服务端裁定；同时在 Python 侧按角色裁剪工具清单（如 VENUE_MANAGER 不可见跨场馆对比工具）。
- 图表配置 100% 来自 Java 受控数据对象，经 `render_chart` 动作透传前端，绝不交由模型拼接脚本。
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date, datetime, timedelta
from datetime import time as time_cls
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.base import AgentMetadata, AgentResult
from app.agents.sse_utils import sse_json
from app.agents.tool_calling import (
    RegisteredTool,
    ToolExecutionOutcome,
    extract_role_from_context_token,
    filter_tools_for_role,
    run_tool_calling_loop,
    supports_native_tool_calling,
)
from app.llm.base import ChatModel
from app.llm.schemas import ChatMessage
from app.memory.checkpoint import AgentCheckpointStore
from app.memory.session import Session
from app.observability.tracing import get_trace_id
from app.tools.analytics import AnalyticsResult, AnalyticsTool
from app.tools.base import ToolError, ToolPermissionError
from app.tools.court import CourtTool
from app.tools.venue import VenueTool

logger = logging.getLogger("bmp_agent.analytics")

_MODEL_LABEL = "analytics-agent"


class AnalyticsIntentResult(BaseModel):
    """兼容旧版结构化路由模型的意图结构（用于不支持原生 Tool Calling 的降级路径）。"""

    model_config = ConfigDict(extra="ignore")

    intent: Literal[
        "overview",
        "booking_trend",
        "court_heatmap",
        "finance_trend",
        "revenue_breakdown",
        "venue_comparison",
        "court_availability",
        "chitchat",
        "out_of_scope",
    ] = Field(
        default="overview",
        description="用户意图分类",
    )
    start_date: str | None = Field(default=None, description="开始日期 yyyy-MM-dd")
    end_date: str | None = Field(default=None, description="结束日期 yyyy-MM-dd")
    venue_id: int | None = Field(default=None, description="场馆ID")
    chitchat_response: str | None = Field(
        default=None,
        description="针对 chitchat 或 out_of_scope 的友好回复",
    )


class _AnalyticsRangeArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start_date: str | None = Field(default=None, description="统计开始日期 yyyy-MM-dd，可选")
    end_date: str | None = Field(default=None, description="统计结束日期 yyyy-MM-dd，可选")
    venue_id: int | None = Field(default=None, description="场馆 ID（整数），不传则查有权限的全部场馆")


class _VenueComparisonArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start_date: str | None = Field(default=None, description="统计开始日期 yyyy-MM-dd，可选")
    end_date: str | None = Field(default=None, description="统计结束日期 yyyy-MM-dd，可选")


class _EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _CourtAvailabilityArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    venue_id: int = Field(description="场馆 ID，可先通过 list_venues 获取")
    date: str = Field(description="查询日期 yyyy-MM-dd")
    start_time: str = Field(description="开始时间 HH:mm，例如 19:00")
    end_time: str = Field(description="结束时间 HH:mm，例如 21:00")


def _get_tool_calling_system_prompt() -> str:
    now_dt = datetime.now()
    today_str = now_dt.date().isoformat()
    now_time_str = now_dt.strftime("%H:%M")
    return (
        "你是羽擎（BMP）羽毛球场馆经营分析助手，负责为协会会长与场馆管理者提供专业、严谨的数据洞察。\n"
        f"当前系统日期为：{today_str}，当前时间为：{now_time_str}。\n\n"
        "【工作准则】\n"
        "1. 当用户询问经营指标、趋势、热力图、财务构成、多场馆对比或实时空闲场地时，请调用对应的只读工具获取权威数据；"
        "若用户在一个问题里同时提出多个维度（例如既要看场馆对比又要查今晚空场），请并行调用多个工具后合并总结。\n"
        "2. 绝不编造任何指标数值，所有数字必须严格与工具返回一致；回答中需清晰列出统计周期、数据范围与核心指标。\n"
        "3. 严禁生成或执行任何 SQL；若用户要求执行 SQL 或直接建单支付，请礼貌拒绝并引导前往【场地预订】或【智能预订助手】。\n"
        "4. 若用户只是问候或询问你能做什么，无需调用工具，直接友好自我介绍并说明支持的能力。\n"
        "5. 图表已由系统通过受控 ECharts 动作自动渲染给前端，请勿输出任何 `<script>` 或前端可执行代码。"
    )


def _get_intent_system_prompt() -> str:
    today_str = date.today().isoformat()
    return (
        "你是羽毛球场馆经营分析助手的意图识别与参数分流器。\n"
        f"当前系统日期为：{today_str}。\n"
        "请准确识别用户意图（overview/booking_trend/court_heatmap/finance_trend/"
        "revenue_breakdown/venue_comparison/court_availability/chitchat/out_of_scope）并抽取日期和场馆参数。"
    )


class AnalyticsAgent:
    """经营分析 Agent（支持原生 Tool Calling 与离线确定性双模式）。"""

    def __init__(
        self,
        analytics_tool: AnalyticsTool,
        court_tool: CourtTool | None = None,
        venue_tool: VenueTool | None = None,
        model: ChatModel | None = None,
        checkpoint_store: AgentCheckpointStore | None = None,
    ) -> None:
        self._analytics_tool = analytics_tool
        self._court_tool = court_tool
        self._venue_tool = venue_tool
        self._model = model
        self._checkpoint_store = checkpoint_store

    async def process(
        self,
        session: Session,
        message: str,
        context_token: str | None = None,
    ) -> AgentResult:
        return await self._run_core(session, message, context_token=context_token, on_progress=None)

    async def process_stream(
        self,
        session: Session,
        message: str,
        context_token: str | None = None,
    ) -> AsyncIterator[str]:
        """流式处理经营分析请求：实时推送工具调用进度、文本块、受控图表动作与结束标记。"""
        progress_queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def _push_progress(label: str) -> None:
            await progress_queue.put(label)

        async def _worker() -> AgentResult:
            try:
                return await self._run_core(
                    session,
                    message,
                    context_token=context_token,
                    on_progress=_push_progress,
                )
            finally:
                await progress_queue.put(None)

        yield sse_json({"type": "progress", "content": "🔍 正在分析您的问题…"})
        task = asyncio.create_task(_worker())

        while True:
            label = await progress_queue.get()
            if label is None:
                break
            yield sse_json({"type": "progress", "content": label})

        try:
            result = await task
        except Exception as exc:
            logger.error("analytics agent stream error", exc_info=exc)
            yield sse_json(
                {"type": "text", "content": "⚠️ 系统在处理经营分析请求时遇到了异常，请稍后重试。"}
            )
            yield sse_json({"type": "done", "response_type": "text"})
            return

        for line in result.response.splitlines(keepends=True):
            if line.strip():
                yield sse_json({"type": "text", "content": line})

        if result.actions:
            yield sse_json({"type": "actions", "actions": result.actions})

        yield sse_json({"type": "done", "response_type": result.type})

    async def delete_thread(self, thread_id: str) -> None:
        if self._checkpoint_store is not None and thread_id:
            try:
                await self._checkpoint_store.delete_thread(thread_id)
            except Exception as e:
                logger.warning("failed to delete thread checkpoint: %s", e)

    async def _run_core(
        self,
        session: Session,
        message: str,
        *,
        context_token: str | None,
        on_progress: Callable[[str], Awaitable[None]] | None,
    ) -> AgentResult:
        start_time = time.monotonic()
        trace_id = get_trace_id()
        ctx_token = context_token or ""
        turn = await self._next_turn(session.thread_id)

        if supports_native_tool_calling(self._model):
            try:
                result = await self._process_with_tool_calling(
                    message=message,
                    ctx_token=ctx_token,
                    trace_id=trace_id,
                    turn=turn,
                    start_time=start_time,
                    on_progress=on_progress,
                )
                await self._save_turn(session.thread_id, turn)
                return result
            except Exception as exc:
                logger.warning(
                    "analytics native tool calling failed, falling back to deterministic flow: %s",
                    exc,
                )

        result = await self._process_deterministic(
            message=message,
            ctx_token=ctx_token,
            trace_id=trace_id,
            turn=turn,
            start_time=start_time,
            on_progress=on_progress,
        )
        await self._save_turn(session.thread_id, turn)
        return result

    async def _process_with_tool_calling(
        self,
        *,
        message: str,
        ctx_token: str,
        trace_id: str,
        turn: int,
        start_time: float,
        on_progress: Callable[[str], Awaitable[None]] | None,
    ) -> AgentResult:
        role = extract_role_from_context_token(ctx_token)
        tools = filter_tools_for_role(self._build_native_tools(ctx_token, trace_id), role)

        loop_result = await run_tool_calling_loop(
            model=self._model,
            system_prompt=_get_tool_calling_system_prompt(),
            user_message=message,
            tools=tools,
            max_rounds=5,
            on_progress=on_progress,
        )

        response_text = loop_result.content.strip()
        if not response_text:
            response_text = (
                "您好！我是羽毛球场馆经营分析助手 📊\n\n"
                "我可以为您提供实时空闲场地查询、经营总览、预约趋势、场地利用率热力图、"
                "财务收支走势、业务构成及多场馆对比分析。"
            )
        if loop_result.permission_denied and "权限" not in response_text and "访问拒绝" not in response_text:
            response_text = f"❌ **访问拒绝**：权限不足。\n\n{response_text}"

        has_analytics = bool(loop_result.actions) or any(
            name.startswith("get_") for name in loop_result.tool_calls
        )
        response_type = "analytics" if has_analytics and not loop_result.permission_denied else "text"
        duration_ms = int((time.monotonic() - start_time) * 1000)
        return AgentResult(
            response=response_text,
            type=response_type,
            requires_action=False,
            actions=loop_result.actions,
            references=loop_result.references,
            metadata=AgentMetadata(
                model=_MODEL_LABEL,
                tokens_used=loop_result.tokens_used,
                duration_ms=duration_ms,
                tool_calls=loop_result.tool_calls,
                turn=turn,
            ),
        )

    def _build_native_tools(self, ctx_token: str, trace_id: str) -> list[RegisteredTool]:
        async def _wrap_analytics(
            intent: str,
            coro: Awaitable[AnalyticsResult],
        ) -> ToolExecutionOutcome:
            res = await coro
            summary, actions = self._format_agent_output(intent, res)
            payload = {
                "intent": intent,
                "meta": res.meta.model_dump(mode="json", by_alias=True) if res.meta else None,
                "kpis": [k.model_dump(mode="json", by_alias=True) for k in res.kpis],
                "charts_rendered": len(actions),
                "formatted_summary": summary,
            }
            return ToolExecutionOutcome(
                content=json.dumps(payload, ensure_ascii=False),
                actions=actions,
            )

        async def _overview(args: _AnalyticsRangeArgs) -> ToolExecutionOutcome:
            return await _wrap_analytics(
                "overview",
                self._analytics_tool.get_overview(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    venue_id=args.venue_id,
                ),
            )

        async def _booking_trend(args: _AnalyticsRangeArgs) -> ToolExecutionOutcome:
            return await _wrap_analytics(
                "booking_trend",
                self._analytics_tool.get_booking_trend(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    venue_id=args.venue_id,
                ),
            )

        async def _court_heatmap(args: _AnalyticsRangeArgs) -> ToolExecutionOutcome:
            return await _wrap_analytics(
                "court_heatmap",
                self._analytics_tool.get_court_heatmap(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    venue_id=args.venue_id,
                ),
            )

        async def _finance_trend(args: _AnalyticsRangeArgs) -> ToolExecutionOutcome:
            return await _wrap_analytics(
                "finance_trend",
                self._analytics_tool.get_finance_trend(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    venue_id=args.venue_id,
                ),
            )

        async def _revenue_breakdown(args: _AnalyticsRangeArgs) -> ToolExecutionOutcome:
            return await _wrap_analytics(
                "revenue_breakdown",
                self._analytics_tool.get_revenue_breakdown(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    venue_id=args.venue_id,
                ),
            )

        async def _venue_comparison(args: _VenueComparisonArgs) -> ToolExecutionOutcome:
            return await _wrap_analytics(
                "venue_comparison",
                self._analytics_tool.get_venue_comparison(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    start_date=args.start_date,
                    end_date=args.end_date,
                ),
            )

        tools: list[RegisteredTool] = [
            RegisteredTool(
                name="get_overview",
                description="查询综合经营总览（总收入、总预约量、活跃会员、整体利用率等核心 KPI 与总览图表）。",
                args_model=_AnalyticsRangeArgs,
                handler=_overview,
                progress_label="📊 正在查询经营总览数据…",
            ),
            RegisteredTool(
                name="get_booking_trend",
                description="查询指定时间区间内的场地预约量日/周/月变化趋势。",
                args_model=_AnalyticsRangeArgs,
                handler=_booking_trend,
                progress_label="📈 正在查询场地预约趋势…",
            ),
            RegisteredTool(
                name="get_court_heatmap",
                description="查询场地利用率热力图与高峰/低谷繁忙时段分布。",
                args_model=_AnalyticsRangeArgs,
                handler=_court_heatmap,
                progress_label="🔥 正在分析场地利用率热力图…",
            ),
            RegisteredTool(
                name="get_finance_trend",
                description="查询财务收入、支出与净收益走势。",
                args_model=_AnalyticsRangeArgs,
                handler=_finance_trend,
                progress_label="💰 正在查询财务收支走势…",
            ),
            RegisteredTool(
                name="get_revenue_breakdown",
                description="查询业务收入构成与各业务模块占比（订场、课程、器材、赛事等）。",
                args_model=_AnalyticsRangeArgs,
                handler=_revenue_breakdown,
                progress_label="🍩 正在查询业务收入构成…",
            ),
            RegisteredTool(
                name="get_venue_comparison",
                description="横向对比多个场馆的经营收入、预约量与利用率（仅限协会会长 PRESIDENT 角色调用）。",
                args_model=_VenueComparisonArgs,
                handler=_venue_comparison,
                progress_label="🏢 正在执行多场馆横向对比…",
                allowed_roles=frozenset({"PRESIDENT"}),
            ),
        ]

        if self._venue_tool is not None:
            venue_tool = self._venue_tool

            async def _list_venues(_args: _EmptyArgs) -> ToolExecutionOutcome:
                venues = await venue_tool.list_venues(
                    context_token=ctx_token,
                    trace_id=trace_id,
                )
                return ToolExecutionOutcome(
                    content=json.dumps(
                        [v.model_dump(mode="json") for v in venues],
                        ensure_ascii=False,
                    )
                )

            tools.append(
                RegisteredTool(
                    name="list_venues",
                    description="查询系统内所有场馆列表（ID、名称、营业时间与状态）。",
                    args_model=_EmptyArgs,
                    handler=_list_venues,
                    progress_label="🏟️ 正在获取场馆列表…",
                )
            )

        if self._court_tool is not None:
            court_tool = self._court_tool

            async def _query_court_availability(
                args: _CourtAvailabilityArgs,
            ) -> ToolExecutionOutcome:
                d_val = date.fromisoformat(args.date)
                st_parts = args.start_time.split(":")
                et_parts = args.end_time.split(":")
                courts = await court_tool.query_availability(
                    venue_id=args.venue_id,
                    date=d_val,
                    start_time=time_cls(int(st_parts[0]), int(st_parts[1])),
                    end_time=time_cls(int(et_parts[0]), int(et_parts[1])),
                    context_token=ctx_token,
                    trace_id=trace_id,
                )
                return ToolExecutionOutcome(
                    content=json.dumps(
                        [c.model_dump(mode="json") for c in courts],
                        ensure_ascii=False,
                    )
                )

            tools.append(
                RegisteredTool(
                    name="query_availability",
                    description="查询指定场馆、日期和时段的实时空闲场地与占用情况快照。",
                    args_model=_CourtAvailabilityArgs,
                    handler=_query_court_availability,
                    progress_label="🏸 正在查询实时空闲场地…",
                )
            )

        return tools

    async def _process_deterministic(
        self,
        *,
        message: str,
        ctx_token: str,
        trace_id: str,
        turn: int,
        start_time: float,
        on_progress: Callable[[str], Awaitable[None]] | None,
    ) -> AgentResult:
        intent, start_date, end_date, venue_id, chitchat_resp = await self._parse_intent_and_params(
            message
        )

        tool_calls: list[str] = []
        actions: list[dict[str, Any]] = []
        formatted_response = ""
        response_type = "analytics"

        if intent in ("chitchat", "out_of_scope"):
            response_type = "text"
            formatted_response = chitchat_resp or (
                "你好！我是羽毛球场馆经营分析助手 📊\n\n"
                "我可以为您提供实时空闲场地查询、经营总览、预约趋势、场地利用率热力图、"
                "财务收支走势、业务构成及多场馆对比等数据，您可以直接告诉我您想看哪方面的数据分析。"
            )
        else:
            if on_progress is not None:
                await on_progress("📡 正在查询经营数据…")
            try:
                if intent == "booking_trend":
                    tool_calls.append("get_booking_trend")
                    res = await self._analytics_tool.get_booking_trend(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        end_date=end_date,
                        venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "court_heatmap":
                    tool_calls.append("get_court_heatmap")
                    res = await self._analytics_tool.get_court_heatmap(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        end_date=end_date,
                        venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "finance_trend":
                    tool_calls.append("get_finance_trend")
                    res = await self._analytics_tool.get_finance_trend(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        end_date=end_date,
                        venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "revenue_breakdown":
                    tool_calls.append("get_revenue_breakdown")
                    res = await self._analytics_tool.get_revenue_breakdown(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        end_date=end_date,
                        venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "venue_comparison":
                    tool_calls.append("get_venue_comparison")
                    res = await self._analytics_tool.get_venue_comparison(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        end_date=end_date,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "court_availability":
                    tool_calls.append("query_availability")
                    response_type = "text"
                    formatted_response, actions = await self._handle_court_availability(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        venue_id=venue_id,
                        message=message,
                    )
                else:
                    tool_calls.append("get_overview")
                    res = await self._analytics_tool.get_overview(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        end_date=end_date,
                        venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
            except ToolPermissionError:
                formatted_response = (
                    "❌ **访问拒绝**：权限不足。\n\n"
                    "经营分析数据仅对平台会长（`PRESIDENT`）和场馆管理者（`VENUE_MANAGER`）开放。"
                    "请检查您的当前登录账号角色。"
                )
                response_type = "text"
                actions = []
            except ToolError as exc:
                formatted_response = f"⚠️ 数据查询失败：{exc.message}"
                response_type = "text"
                actions = []
            except Exception as exc:
                logger.error("analytics agent process error", exc_info=exc)
                formatted_response = "⚠️ 系统在处理经营分析请求时遇到了异常，请稍后重试。"
                response_type = "text"
                actions = []

        duration_ms = int((time.monotonic() - start_time) * 1000)
        return AgentResult(
            response=formatted_response,
            type=response_type,
            requires_action=False,
            actions=actions,
            references=[],
            metadata=AgentMetadata(
                model=_MODEL_LABEL,
                tokens_used=0,
                duration_ms=duration_ms,
                tool_calls=tool_calls,
                turn=turn,
            ),
        )

    async def _next_turn(self, thread_id: str) -> int:
        turn = 1
        if self._checkpoint_store is not None and thread_id:
            try:
                state = await self._checkpoint_store.load_state(thread_id)
                if state and isinstance(state, dict):
                    turn = int(state.get("turn", 0)) + 1
            except Exception as e:
                logger.warning("failed to fetch checkpoint state: %s", e)
        return turn

    async def _save_turn(self, thread_id: str, turn: int) -> None:
        if self._checkpoint_store is not None and thread_id:
            try:
                await self._checkpoint_store.save_state(thread_id, {"turn": turn})
            except Exception as e:
                logger.warning("failed to save checkpoint state: %s", e)

    async def _parse_intent_and_params(
        self, message: str
    ) -> tuple[str, str | None, str | None, int | None, str | None]:
        if self._model is not None and not supports_native_tool_calling(self._model):
            try:
                res = await self._model.generate_structured(
                    [
                        ChatMessage(role="system", content=_get_intent_system_prompt()),
                        ChatMessage(role="user", content=message),
                    ],
                    AnalyticsIntentResult,
                )
                return (
                    res.intent,
                    res.start_date,
                    res.end_date,
                    res.venue_id,
                    res.chitchat_response,
                )
            except Exception as exc:
                logger.warning(
                    "analytics intent llm parsing failed, falling back to rules: %s",
                    exc,
                )

        msg = message.lower()
        chitchat_response: str | None = None

        if any(
            k in msg
            for k in (
                "空闲场地",
                "空场",
                "哪些场地是空",
                "哪个场地是空",
                "场地空闲",
                "空闲状态",
                "场地占用情况",
                "查空场",
            )
        ):
            intent = "court_availability"
        elif any(k in msg for k in ("热力图", "利用率", "高峰", "繁忙", "时段")):
            intent = "court_heatmap"
        elif any(k in msg for k in ("场馆对比", "各场馆", "对比", "横向比较", "排名")):
            intent = "venue_comparison"
        elif any(k in msg for k in ("收入构成", "业务占比", "占比", "构成", "来源")):
            intent = "revenue_breakdown"
        elif any(k in msg for k in ("财务", "收支", "支出", "净收益", "利润")):
            intent = "finance_trend"
        elif any(k in msg for k in ("预约趋势", "预约量", "预订趋势", "场次", "趋势")):
            intent = "booking_trend"
        elif any(k in msg for k in ("总览", "概况", "指标", "经营", "营收", "收入", "统计", "数据", "报表", "分析")):
            intent = "overview"
        elif any(
            k in msg
            for k in ("你好", "您好", "在吗", "hi", "hello", "你是谁", "什么模型", "你能干什么", "帮助")
        ):
            intent = "chitchat"
            chitchat_response = (
                "您好！我是羽毛球场馆经营分析助手 📊\n\n"
                "我可以为您提供实时空闲场地查询、经营总览、预约趋势、场地利用率热力图、"
                "财务收支趋势、业务收入构成以及多场馆横向对比分析。"
            )
        else:
            intent = "out_of_scope"
            chitchat_response = (
                "您好！我是羽毛球场馆经营分析助手 📊\n\n"
                "该问题似乎超出了场馆经营分析范围。您可以向我询问经营总览、预约趋势、"
                "场地利用率热力图、财务收支、收入构成、多场馆对比或实时空闲场地情况。"
            )

        today = date.today()
        start_date_str: str | None = None
        end_date_str: str | None = None

        iso_dates = re.findall(r"\d{4}-\d{2}-\d{2}", message)
        if len(iso_dates) >= 2:
            start_date_str = iso_dates[0]
            end_date_str = iso_dates[1]
        elif len(iso_dates) == 1:
            start_date_str = iso_dates[0]
            end_date_str = iso_dates[0]
        elif "本周" in msg or "这周" in msg:
            start = today - timedelta(days=today.weekday())
            start_date_str = start.isoformat()
            end_date_str = today.isoformat()
        elif "本月" in msg:
            start = today.replace(day=1)
            start_date_str = start.isoformat()
            end_date_str = today.isoformat()
        elif "上周" in msg:
            end = today - timedelta(days=today.weekday() + 1)
            start = end - timedelta(days=6)
            start_date_str = start.isoformat()
            end_date_str = end.isoformat()
        elif "最近一周" in msg or "近7天" in msg or "7天" in msg:
            start = today - timedelta(days=6)
            start_date_str = start.isoformat()
            end_date_str = today.isoformat()

        venue_id = None
        venue_match = re.search(r"(\d+)号(?:场馆|馆)", message)
        if venue_match:
            venue_id = int(venue_match.group(1))

        return intent, start_date_str, end_date_str, venue_id, chitchat_response

    def _format_agent_output(
        self, intent: str, result: AnalyticsResult
    ) -> tuple[str, list[dict[str, Any]]]:
        lines: list[str] = []

        title_map = {
            "overview": "📊 经营总览分析报告",
            "booking_trend": "📈 场地预约趋势报告",
            "court_heatmap": "🔥 场地利用率与热力图分析",
            "finance_trend": "💰 财务收支趋势报告",
            "revenue_breakdown": "🍩 业务收入构成与占比分析",
            "venue_comparison": "🏢 多场馆经营横向对比报告",
        }
        lines.append(f"## {title_map.get(intent, '📊 经营分析报告')}\n")

        meta = result.meta
        if meta and meta.period and meta.scope:
            lines.append(
                f"- **统计周期**：`{meta.period.start_date or '-'}` 至 `{meta.period.end_date or '-'}` ({meta.period.granularity or 'DAY'})"
            )
            lines.append(
                f"- **数据范围**：`{meta.scope.venue_name or meta.scope.description or '全部场馆'}` (范围级别: `{meta.scope.level or 'ALL'}`)"
            )
            lines.append("")

        if result.kpis:
            lines.append("### 💡 核心指标摘要")
            for kpi in result.kpis:
                lines.append(f"- **{kpi.name}**：`{kpi.value}` {kpi.unit or ''}")
            lines.append("")

        actions: list[dict[str, Any]] = []
        if result.charts:
            for chart in result.charts:
                if chart.empty:
                    lines.append(f"ℹ️ **图表提示**：{chart.empty_text or '当前暂无相关经营数据'}")
                else:
                    lines.append(f"### 📉 图表展示：{chart.title or '分析图表'}")
                    chart_dict = chart.model_dump(by_alias=True)
                    actions.append(
                        {
                            "type": "render_chart",
                            "chart_type": chart.chart_type,
                            "title": chart.title,
                            "chart_data": chart_dict,
                        }
                    )

        if meta and meta.metrics:
            lines.append("\n### 📖 指标计算口径说明")
            for metric in meta.metrics:
                lines.append(
                    f"- **{metric.name}** (`{metric.key}`): {metric.definition} (单位: {metric.unit})"
                )

        return "\n".join(lines), actions

    async def _handle_court_availability(
        self,
        *,
        context_token: str,
        trace_id: str,
        start_date: str | None,
        venue_id: int | None,
        message: str,
    ) -> tuple[str, list[dict[str, Any]]]:
        if self._court_tool is None:
            return (
                "⚠️ 场地可用性查询服务暂未配置或就绪，请前往【场地预订】功能页面查看实时场地排期。",
                [],
            )

        target_date = date.today()
        if start_date:
            try:
                target_date = date.fromisoformat(start_date)
            except Exception:
                pass

        now_dt = datetime.now()
        start_h = max(8, min(21, now_dt.hour))
        end_h = min(23, start_h + 2)
        start_time = time_cls(start_h, 0)
        end_time = time_cls(end_h, 0)

        time_matches = re.findall(r"(\d{1,2}:\d{2})", message)
        if time_matches:
            try:
                p0 = [int(x) for x in time_matches[0].split(":")]
                start_time = time_cls(p0[0], p0[1])
                if len(time_matches) >= 2:
                    p1 = [int(x) for x in time_matches[1].split(":")]
                    end_time = time_cls(p1[0], p1[1])
                else:
                    end_time = time_cls(min(23, p0[0] + 2), p0[1])
            except Exception:
                pass
        elif "晚上" in message or "今晚" in message:
            start_time = time_cls(19, 0)
            end_time = time_cls(21, 0)
        elif "下午" in message:
            start_time = time_cls(14, 0)
            end_time = time_cls(16, 0)
        elif "上午" in message:
            start_time = time_cls(9, 0)
            end_time = time_cls(11, 0)

        target_venue_id = venue_id
        venue_name = ""
        if self._venue_tool is not None:
            try:
                venues = await self._venue_tool.list_venues(
                    context_token=context_token,
                    trace_id=trace_id,
                )
                if venues:
                    if target_venue_id is not None:
                        matched = next((v for v in venues if v.venue_id == target_venue_id), None)
                        if matched:
                            venue_name = matched.venue_name
                    else:
                        target_venue_id = venues[0].venue_id
                        venue_name = venues[0].venue_name
            except Exception as e:
                logger.warning("failed to fetch venues for court availability: %s", e)

        if target_venue_id is None:
            target_venue_id = 1

        try:
            courts = await self._court_tool.query_availability(
                venue_id=target_venue_id,
                date=target_date,
                start_time=start_time,
                end_time=end_time,
                context_token=context_token,
                trace_id=trace_id,
            )
        except ToolPermissionError:
            return (
                "❌ **访问拒绝**：权限不足，您无权查询该场馆的实时场地状态。",
                [],
            )
        except ToolError as exc:
            if "营业时间" in exc.message:
                return (
                    f"ℹ️ **场馆营业提示**：当前时段（{start_time.strftime('%H:%M')}-{end_time.strftime('%H:%M')}）非场馆营业时间。\n\n"
                    f"建议查询营业时段（如 09:00 - 22:00）的空闲场地排期。",
                    [],
                )
            return f"⚠️ 场地可用性查询失败：{exc.message}", []
        except Exception as exc:
            logger.warning("query_availability generic error: %s", exc)
            return f"⚠️ 查询场地可用性时发生异常：{exc}", []

        if not courts:
            return (
                f"## 🏸 场地实时空闲与占用情况\n\n"
                f"- **查询场馆**：`{venue_name or f'{target_venue_id}号场馆'}`\n"
                f"- **查询时段**：`{target_date.isoformat()} {start_time.strftime('%H:%M')} - {end_time.strftime('%H:%M')}`\n\n"
                f"ℹ️ 该场馆在当前时段暂无场地数据或未配置场地。",
                [],
            )

        free_courts = [c for c in courts if c.available]
        busy_courts = [c for c in courts if not c.available]
        total = len(courts)
        free_count = len(free_courts)
        busy_count = len(busy_courts)
        free_rate = (free_count / total * 100) if total > 0 else 0.0

        time_slot_desc = (
            f"{target_date.isoformat()} {start_time.strftime('%H:%M')} - {end_time.strftime('%H:%M')}"
        )
        lines: list[str] = [
            "## 🏸 场地实时空闲与占用情况\n",
            f"- **查询场馆**：`{venue_name or f'{target_venue_id}号场馆'}`",
            f"- **查询时段**：`{time_slot_desc}`\n",
        ]

        if free_courts:
            lines.append(f"### 🟢 当前空闲场地（共 {free_count} 块，随时可订）")
            for c in free_courts:
                c_name = c.court_name or f"{c.court_id}号场地"
                price_str = (
                    f"¥{c.price_per_hour:.2f}/时" if c.price_per_hour is not None else "标准计费"
                )
                lines.append(f"- **{c_name}**（{c.court_code or '标准场'}）— {price_str}")
            lines.append("")
        else:
            lines.append("### 🔴 当前时段所有场地均已约满（暂无空闲场地）\n")

        if busy_courts:
            lines.append(f"### 🔴 当前在用 / 已预约场地（共 {busy_count} 块）")
            busy_names = [c.court_name or f"{c.court_id}号场地" for c in busy_courts]
            lines.append(f"- {', '.join(busy_names)}")
            lines.append("")

        lines.append("### 📊 实时场态统计指标")
        lines.append(f"- **总场地数**：`{total}` 块")
        lines.append(f"- **空闲场地**：`{free_count}` 块 | **实时空闲率**：`{free_rate:.1f}%`")
        lines.append(f"- **在用场地**：`{busy_count}` 块 | **实时利用率**：`{(100 - free_rate):.1f}%`\n")
        lines.append(
            "> 💡 **预订指引**：如需预订上述空闲场地，可前往【场地预订】功能，或在顶部切换至【智能预订助手】直接通过自然语言完成核价与建单。"
        )
        return "\n".join(lines), []

"""预订 Agent：结构化提取 → Java 报价 → 用户确认（interrupt/resume）→ Java 创建待支付。

设计要点：
- 金额一律由 Java 计算，模型只做槽位提取与对话编排，绝不自行计算价格/优惠/余额。
- 采用 LangGraph ``interrupt``/``resume`` 实现确认闭环：报价后中断等待用户确认，
  收到明确确认后才携带幂等键调用创建接口；未确认绝不创建。
- 槽位提取以 LLM ``generate_structured`` 为主、确定性正则兜底；缺字段时每次只追问一个。
"""

import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import date as date_cls
from datetime import datetime, timedelta
from datetime import time as time_cls
from typing import Any, TypedDict, cast
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ConfigDict, Field

from app.agents.base import AgentMetadata, AgentResult
from app.agents.sse_utils import sse_json
from app.agents.tool_calling import (
    RegisteredTool,
    ToolExecutionOutcome,
    run_tool_calling_loop,
    supports_native_tool_calling,
)
from app.core.exceptions import AgentException
from app.llm.base import ChatModel
from app.llm.schemas import ChatMessage
from app.memory.checkpoint import AgentCheckpointStore, create_memory_checkpointer
from app.memory.session import Session
from app.observability.tracing import get_trace_id
from app.tools.base import ToolError
from app.tools.booking import BookingTool
from app.tools.court import CourtTool
from app.tools.venue import VenueTool

logger = logging.getLogger("bmp_agent")

_MODEL_LABEL = "booking-agent"

# 报价所需的必填槽位与追问顺序（每次只追问第一个缺失项）。
_REQUIRED_SLOTS = ("venue_id", "date", "start_time", "end_time", "court_ids")
_SLOT_QUESTIONS = {
    "venue_id": "请问您想预约哪个场馆？请提供场馆编号。",
    "date": "请问预约哪一天？（格式如 2025-01-20）",
    "start_time": "请问从几点开始？（格式 HH:MM，如 19:00）",
    "end_time": "请问到几点结束？（格式 HH:MM，如 21:00）",
    "court_ids": "请问预约哪几号场地？请提供场地编号。",
}

_CONFIRM_KEYWORDS = ("确认", "确定", "对的", "是的", "可以", "好的", "yes", "ok", "confirm")
_DECLINE_KEYWORDS = ("取消", "不用", "算了", "否", "no", "cancel")


def _get_extract_system_prompt() -> str:
    now_dt = datetime.now()
    today_str = now_dt.date().isoformat()
    now_time_str = now_dt.strftime("%H:%M")
    return (
        "你是羽毛球场馆预约助手的槽位抽取器。请从用户消息中抽取预约要素，"
        "只输出 JSON，不要计算任何价格。未提及的字段填 null，场地编号用整数数组。"
        "日期格式 yyyy-MM-dd，时间格式 HH:mm。"
        f"当前系统日期为：{today_str}，当前时间为：{now_time_str}。"
        f"若用户提及“当前”、“现在”，日期填 {today_str}，start_time 可填当前时间 {now_time_str}，"
        "若未提及结束时间，end_time 默认顺延 1-2 小时；"
        f"若用户提及“明天”、“后天”、“这周六”等相对日期，"
        f"请基于系统日期 {today_str} 准确计算为具体的 yyyy-MM-dd 日期。"
    )


class BookingSlots(BaseModel):
    """预约槽位：供 LLM 结构化抽取，字段全部可空以便多轮增量合并。"""

    model_config = ConfigDict(extra="ignore")

    venue_id: int | None = Field(default=None)
    court_ids: list[int] = Field(default_factory=list)
    date: str | None = Field(default=None)
    start_time: str | None = Field(default=None)
    end_time: str | None = Field(default=None)
    booking_mode: str | None = Field(default=None)
    pricing_mode: str | None = Field(default=None)
    player_count: int | None = Field(default=None, ge=1, le=20)


class BookingState(TypedDict, total=False):
    message: str
    context_token: str
    trace_id: str
    slots: dict[str, Any]
    quoted_result: dict[str, Any] | None
    idempotency_key: str
    pending_action_id: str
    last_action_id: str
    phase: str  # collecting | ready | created | cancelled
    response: str
    requires_action: bool
    actions: list[dict[str, Any]]
    references: list[dict[str, Any]]
    tool_calls: list[str]
    tokens_used: int
    turn: int


class _ListVenuesArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    keyword: str | None = Field(default=None, description="场馆名称关键词，不确定编号时使用")


class _BookingFreeWindowArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    venue_id: int = Field(ge=1, description="场馆 ID")
    date: str = Field(description="预约日期 yyyy-MM-dd")
    duration_hours: int = Field(default=1, ge=1, le=6, description="连续小时数")
    period: str | None = Field(default=None, description="MORNING、AFTERNOON、EVENING、NIGHT，不填表示全天营业时间")


class _BookingAvailabilityArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    venue_id: int = Field(ge=1, description="场馆 ID，不确定时先调用 list_venues 获取")
    date: str = Field(description="预约日期 yyyy-MM-dd")
    start_time: str = Field(description="开始时间 HH:mm")
    end_time: str = Field(description="结束时间 HH:mm")


class _BookingQuoteArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    venue_id: int = Field(ge=1, description="场馆 ID")
    court_ids: list[int] = Field(min_length=1, description="要预订的场地 ID 列表")
    date: str = Field(description="预约日期 yyyy-MM-dd")
    start_time: str = Field(description="开始时间 HH:mm")
    end_time: str = Field(description="结束时间 HH:mm")
    booking_mode: str | None = Field(default=None, description="预订模式，PACKAGE 包场或 SHARED 拼场")
    pricing_mode: str | None = Field(default=None, description="计价模式：PACKAGE_HOUR、SHARED_HOUR 或 SHARED_TIME")
    player_count: int | None = Field(default=None, ge=1, le=20, description="拼场人数，默认 1")


def _get_booking_tool_system_prompt(prior: dict[str, Any]) -> str:
    now_dt = datetime.now()
    today_str = now_dt.date().isoformat()
    now_time_str = now_dt.strftime("%H:%M")
    prior_desc = json.dumps(prior, ensure_ascii=False) if prior else "暂无"
    return (
        "你是羽擎（BMP）羽毛球场馆智能预订助手。\n"
        f"当前系统日期为：{today_str}，当前时间为：{now_time_str}。\n"
        f"当前会话已收集的预约要素：{prior_desc}。\n\n"
        "【核心规则】\n"
        "1. 金额一律由 Java 后端报价接口 `quote_booking` 计算，严禁自行估算或编造价格。\n"
        "2. 当用户提供了场馆名称而非编号时，先调用 `list_venues`，可传 keyword 按名称查找 `venue_id`。\n"
        "3. 用户只说“今晚”或“有空吗”时，调用 `query_free_windows`；已经给出起止时间时调用 `query_availability`。不可订原因以 unavailableReasonText 为准，已有拼场但仍有余位时不要说满场。\n"
        "4. 预约模式只能是 PACKAGE（包场）或 SHARED（拼场）。拼场按每人计费、包场按整场计费，总价只转述 quote_booking 返回的 totalAmount。\n"
        "5. 场馆、日期、起止时间和至少一块可用场地齐备后，立即调用 `quote_booking`。系统会弹出确认卡片，不能跳过确认直接建单。\n"
        "6. 仍缺关键信息时，用简短中文追问一项。"
    )


def _is_confirmation(text: str | None) -> bool:
    if not text:
        return False
    lowered = text.strip().lower()
    if any(word in lowered for word in _DECLINE_KEYWORDS):
        return False
    return any(word in lowered for word in _CONFIRM_KEYWORDS)


def _regex_extract(message: str) -> dict[str, Any]:
    """确定性兜底抽取：仅在 LLM 漏抽时填补，绝不覆盖已知槽位。"""
    found: dict[str, Any] = {}
    date_match = re.search(r"(\d{4}-\d{1,2}-\d{1,2})", message)
    if date_match:
        found["date"] = date_match.group(1)
    elif "当前" in message or "现在" in message or "今天" in message:
        found["date"] = datetime.now().date().isoformat()

    times = re.findall(r"(\d{1,2}:\d{2})", message)
    if times:
        found["start_time"] = times[0]
        if len(times) >= 2:
            found["end_time"] = times[1]
    elif "当前" in message or "现在" in message:
        now_dt = datetime.now()
        found["start_time"] = now_dt.strftime("%H:%M")
        found["end_time"] = f"{min(23, now_dt.hour + 2):02d}:{now_dt.minute:02d}"
    venue_match = re.search(r"(?:场馆|venue)\s*(\d+)", message, re.IGNORECASE)
    if venue_match:
        found["venue_id"] = int(venue_match.group(1))

    # 避开“场馆 / venue”等引发的“1号场馆”误匹配
    clean_msg = re.sub(r"(?:场馆|venue)\s*\d+", "", message, flags=re.IGNORECASE)
    court_ids = [int(n) for n in re.findall(r"(\d+)\s*号?\s*场(?:地)?(?!馆)", clean_msg)]
    if court_ids:
        found["court_ids"] = court_ids
    return found


def _missing_slot(slots: dict[str, Any]) -> str | None:
    for name in _REQUIRED_SLOTS:
        value = slots.get(name)
        if name == "court_ids":
            if not value:
                return name
        elif value in (None, ""):
            return name
    return None


class BookingAgent:
    """预订 Agent，满足 :class:`app.agents.base.Agent` 协议。"""

    def __init__(
        self,
        *,
        model: ChatModel,
        booking_tool: BookingTool,
        court_tool: CourtTool | None = None,
        venue_tool: VenueTool | None = None,
        checkpoint_store: AgentCheckpointStore | None = None,
    ) -> None:
        self._model = model
        self._booking_tool = booking_tool
        self._court_tool = court_tool
        self._venue_tool = venue_tool
        self._persistent_checkpoint_store = checkpoint_store
        self._checkpointer = create_memory_checkpointer()
        builder = StateGraph(BookingState)
        builder.add_node("extract", self._extract_node)
        builder.add_node("quote_confirm", self._quote_confirm_node)
        builder.add_edge(START, "extract")
        builder.add_conditional_edges(
            "extract",
            self._route_after_extract,
            {"quote": "quote_confirm", "end": END},
        )
        builder.add_edge("quote_confirm", END)
        self._graph = builder.compile(checkpointer=self._checkpointer)

    async def delete_thread(self, thread_id: str) -> None:
        await self._checkpointer.adelete_thread(thread_id)
        if self._persistent_checkpoint_store is not None:
            await self._persistent_checkpoint_store.delete_thread(thread_id)

    async def extract_slots(
        self, message: str, prior: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """公开的槽位抽取入口（供评测与测试直接复用核心提取逻辑）。"""
        return await self._merge_slots(message, prior or {})

    async def process_action(
        self,
        session: Session,
        action: dict[str, Any],
        message: str = "",
        context_token: str | None = None,
    ) -> AgentResult:
        """处理结构化动作确认/拒绝请求（强校验 action_id 并支持幂等回放）。"""
        config = RunnableConfig(configurable={"thread_id": session.thread_id})
        trace_id = get_trace_id()
        token = context_token or ""
        incoming_action_id = str(action.get("action_id", "")).strip()
        decision = str(action.get("decision", "")).strip().lower()
        remark = action.get("remark")

        snapshot = await self._graph.aget_state(config)
        if snapshot.next:
            pending_payload = _interrupt_payload_from_snapshot(snapshot)
            expected_action_id = pending_payload.get("action_id")
            if expected_action_id and incoming_action_id != str(expected_action_id):
                raise AgentException(status_code=409, message="待确认动作标识不匹配或已过期")
            resume_payload: dict[str, Any] = {
                "action_id": incoming_action_id,
                "decision": decision,
                "remark": remark,
            }
            result_state = await self._graph.ainvoke(
                Command(
                    resume=resume_payload,
                    update={
                        "context_token": token,
                        "trace_id": trace_id,
                        "message": message or decision,
                    },
                ),
                config=config,
            )
            return await self._build_result(config, result_state)

        values = snapshot.values if isinstance(snapshot.values, dict) else {}
        if incoming_action_id and values.get("last_action_id") == incoming_action_id:
            phase = values.get("phase")
            if (phase == "created" and decision == "confirm") or (
                phase == "cancelled" and decision == "reject"
            ):
                return await self._build_result(config, values)
        raise AgentException(status_code=409, message="当前会话没有待处理的确认动作或动作已失效")

    async def process(
        self, session: Session, message: str, context_token: str | None = None
    ) -> AgentResult:
        config = RunnableConfig(configurable={"thread_id": session.thread_id})
        trace_id = get_trace_id()
        token = context_token or ""

        snapshot = await self._graph.aget_state(config)
        awaiting_confirmation = bool(snapshot.next)

        if awaiting_confirmation:
            result_state = await self._graph.ainvoke(
                Command(
                    resume=message,
                    update={"context_token": token, "trace_id": trace_id, "message": message},
                ),
                config=config,
            )
        else:
            result_state = await self._graph.ainvoke(
                {"message": message, "context_token": token, "trace_id": trace_id},
                config=config,
            )

        return await self._build_result(config, result_state)

    async def process_stream(
        self,
        session: Session,
        message: str,
        context_token: str | None = None,
    ) -> AsyncIterator[str]:
        """分阶段 SSE 推送预订处理结果。

        事件格式（与 analytics_agent 保持一致）：
          {"type": "progress", "content": "..."}          — 进度提示
          {"type": "text",     "content": "..."}          — Markdown 文本块（按行）
          {"type": "confirmation", "content": "...",
           "actions": [...]}                              — 报价确认请求
          {"type": "actions",  "actions": [...]}          — 动作数据（非确认场景）
          {"type": "done",     "response_type": "..."}    — 流结束标记
        """
        config = RunnableConfig(configurable={"thread_id": session.thread_id})
        trace_id = get_trace_id()
        token = context_token or ""

        # aget_state 先于首次 yield，用于判断当前轮是"理解意图"还是"处理确认"
        snapshot = await self._graph.aget_state(config)
        awaiting_confirmation = bool(snapshot.next)

        # ── 阶段 1：立即反馈，避免客户端空等 ────────────────────────────
        if awaiting_confirmation:
            yield sse_json({"type": "progress", "content": "✅ 正在处理您的确认指令…"})
        else:
            yield sse_json({"type": "progress", "content": "🏸 正在理解您的预约意图…"})

        input_data: Any
        if awaiting_confirmation:
            input_data = Command(
                resume=message,
                update={"context_token": token, "trace_id": trace_id, "message": message},
            )
        else:
            input_data = {"message": message, "context_token": token, "trace_id": trace_id}

        # ── 阶段 2：监听图内部事件，推送关键节点进度 ────────────────────
        result_state: dict[str, Any] = {}
        try:
            async for event in self._graph.astream_events(input_data, config=config, version="v2"):
                kind = event.get("event", "")
                name = event.get("name", "")
                if kind == "on_chain_start" and name == "quote_confirm":
                    yield sse_json({"type": "progress", "content": "💰 正在获取报价信息…"})
                elif kind == "on_chain_end" and name in ("extract", "quote_confirm"):
                    output = event.get("data", {}).get("output")
                    if isinstance(output, dict):
                        result_state = output
        except Exception as exc:
            logger.error("booking process_stream astream_events failed", exc_info=exc)
            yield sse_json({"type": "text", "content": "⚠️ 处理预约请求时发生错误，请稍后重试。"})
            yield sse_json({"type": "done", "response_type": "text"})
            return

        # ── 阶段 3：构建最终结果并推送 ──────────────────────────────────
        try:
            result = await self._build_result(config, result_state)
        except Exception as exc:
            logger.error("booking process_stream build_result failed", exc_info=exc)
            yield sse_json({"type": "text", "content": "⚠️ 构建预约结果时发生错误，请稍后重试。"})
            yield sse_json({"type": "done", "response_type": "text"})
            return

        if result.type == "confirmation":
            # 报价确认：一次性推送 confirmation 事件，由客户端渲染确认卡片
            # references（报价单）已内嵌在 actions[0]["quote"] 中，无需单独推送
            yield sse_json({
                "type": "confirmation",
                "content": result.response,
                "actions": result.actions,
            })
        else:
            # 普通文本回复：按行推送，营造打字机效果
            for line in result.response.splitlines(keepends=True):
                if line.strip():
                    yield sse_json({"type": "text", "content": line})
            if result.actions:
                yield sse_json({"type": "actions", "actions": result.actions})
            # P7: references（如已创建的预约单）需显式推送给客户端
            if result.references:
                yield sse_json({"type": "references", "references": result.references})

        yield sse_json({"type": "done", "response_type": result.type})

    async def _build_result(
        self, config: RunnableConfig, result_state: dict[str, Any]
    ) -> AgentResult:
        snapshot = await self._graph.aget_state(config)
        turn = int(result_state.get("turn", 1) or 1)
        tool_calls = list(result_state.get("tool_calls", []) or [])
        tokens_used = int(result_state.get("tokens_used", 0) or 0)

        if snapshot.next:
            # 已在 quote_confirm 处中断，等待用户确认。
            payload = _interrupt_payload(result_state)
            if not payload:
                payload = _interrupt_payload_from_snapshot(snapshot)
            response = str(payload.get("prompt", "请确认预约信息。"))
            quote = payload.get("quote")
            references = [quote] if isinstance(quote, dict) else []
            return AgentResult(
                response=response,
                type="confirmation",
                requires_action=True,
                actions=[payload],
                references=references,
                metadata=self._metadata(tool_calls, turn, tokens_used=tokens_used),
            )

        response = str(result_state.get("response", ""))
        return AgentResult(
            response=response,
            requires_action=bool(result_state.get("requires_action", False)),
            actions=list(result_state.get("actions", []) or []),
            references=list(result_state.get("references", []) or []),
            metadata=self._metadata(tool_calls, turn, tokens_used=tokens_used),
        )

    def _metadata(
        self, tool_calls: list[str], turn: int, *, tokens_used: int = 0
    ) -> AgentMetadata:
        return AgentMetadata(
            model=_MODEL_LABEL,
            tokens_used=tokens_used,
            duration_ms=0,
            tool_calls=tool_calls,
            turn=turn,
        )

    def _route_after_extract(self, state: BookingState) -> str:
        return "quote" if state.get("phase") == "ready" else "end"

    async def _extract_node(self, state: BookingState) -> BookingState:
        turn = int(state.get("turn", 0)) + 1
        prior = dict(state.get("slots", {}))

        # 预约已创建后，同一会话的后续消息直接给出结果摘要，不再重复报价。
        if state.get("phase") == "created":
            return {
                "turn": turn,
                "response": state.get("response", "您的预约已创建，请尽快前往支付。"),
                "requires_action": False,
            }

        message = str(state.get("message", ""))
        token = str(state.get("context_token", ""))
        trace_id = str(state.get("trace_id", "")) or get_trace_id()

        # 原生 Tool Calling 路径：只暴露只读查询 + Java 报价工具，绝不暴露 create_pending。
        # 一旦 quote_booking 成功即停止循环并交由下游 quote_confirm 节点执行人工确认中断。
        if supports_native_tool_calling(self._model):
            try:
                tc_state = await self._extract_via_tool_calling(
                    message=message,
                    prior=prior,
                    state=state,
                    turn=turn,
                    token=token,
                    trace_id=trace_id,
                )
                if tc_state is not None:
                    return tc_state
            except Exception as exc:
                logger.warning(
                    "booking native tool calling failed, falling back to structured extraction: %s",
                    exc,
                )

        merged = await self._merge_slots(message, prior)

        # 若基础要素齐全但场地为空，尝试自动匹配空闲场地；无空场时搜索相邻替代方案。
        if (
            merged.get("venue_id")
            and merged.get("date")
            and merged.get("start_time")
            and merged.get("end_time")
            and not merged.get("court_ids")
        ):
            selected_courts, alt_msg = await self._auto_select_court_or_suggest_alternatives(
                merged, token, trace_id
            )
            if selected_courts:
                merged["court_ids"] = selected_courts
            elif alt_msg:
                return {
                    "turn": turn,
                    "slots": merged,
                    "phase": "collecting",
                    "response": alt_msg,
                    "requires_action": False,
                    "tool_calls": ["query_availability"],
                }

        missing = _missing_slot(merged)
        if missing is not None:
            return {
                "turn": turn,
                "slots": merged,
                "phase": "collecting",
                "response": _SLOT_QUESTIONS[missing],
                "requires_action": False,
            }
        return {
            "turn": turn,
            "slots": merged,
            "quoted_result": None,
            "phase": "ready",
            "idempotency_key": state.get("idempotency_key") or _new_idempotency_key(),
            "pending_action_id": state.get("pending_action_id") or _new_action_id(),
        }

    async def _extract_via_tool_calling(
        self,
        *,
        message: str,
        prior: dict[str, Any],
        state: BookingState,
        turn: int,
        token: str,
        trace_id: str,
    ) -> BookingState | None:
        tools = self._build_booking_discovery_tools(token, trace_id)
        loop_result = await run_tool_calling_loop(
            model=self._model,
            system_prompt=_get_booking_tool_system_prompt(prior),
            user_message=message,
            tools=tools,
            max_rounds=5,
        )

        merged = dict(prior)
        for key, value in _regex_extract(message).items():
            if value not in (None, "", []):
                merged[key] = value
        partial_slots = loop_result.artifacts.get("partial_slots")
        if isinstance(partial_slots, dict):
            for key, value in partial_slots.items():
                if value not in (None, "", []):
                    merged[key] = value

        quoted_payload = loop_result.artifacts.get("quoted_result")
        quoted_slots = loop_result.artifacts.get("quoted_slots")
        if isinstance(quoted_payload, dict) and isinstance(quoted_slots, dict):
            merged.update(quoted_slots)
            return {
                "turn": turn,
                "slots": merged,
                "quoted_result": quoted_payload,
                "phase": "ready",
                "idempotency_key": state.get("idempotency_key") or _new_idempotency_key(),
                "pending_action_id": state.get("pending_action_id") or _new_action_id(),
                "tool_calls": loop_result.tool_calls,
                "tokens_used": loop_result.tokens_used,
            }

        response_text = loop_result.content.strip()
        if not response_text:
            missing = _missing_slot(merged)
            response_text = _SLOT_QUESTIONS[missing] if missing else "请补充或确认您的预约信息。"

        return {
            "turn": turn,
            "slots": merged,
            "quoted_result": None,
            "phase": "collecting",
            "response": response_text,
            "requires_action": False,
            "tool_calls": loop_result.tool_calls,
            "tokens_used": loop_result.tokens_used,
        }

    def _build_booking_discovery_tools(
        self, token: str, trace_id: str
    ) -> list[RegisteredTool]:
        tools: list[RegisteredTool] = []

        if self._venue_tool is not None:
            venue_tool = self._venue_tool

            async def _list_venues(args: _ListVenuesArgs) -> ToolExecutionOutcome:
                venues = await venue_tool.list_venues(
                    context_token=token,
                    trace_id=trace_id,
                    keyword=args.keyword,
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
                    description="按名称关键词查询场馆，返回场馆 ID、名称、地址和营业时间。",
                    args_model=_ListVenuesArgs,
                    handler=_list_venues,
                    progress_label="🏟️ 正在查询营业中的场馆…",
                )
            )

        if self._court_tool is not None:
            court_tool = self._court_tool

            async def _query_avail(args: _BookingAvailabilityArgs) -> ToolExecutionOutcome:
                d_val = date_cls.fromisoformat(args.date)
                st_parts = args.start_time.split(":")
                et_parts = args.end_time.split(":")
                courts = await court_tool.query_availability(
                    venue_id=args.venue_id,
                    date=d_val,
                    start_time=time_cls(int(st_parts[0]), int(st_parts[1])),
                    end_time=time_cls(int(et_parts[0]), int(et_parts[1])),
                    context_token=token,
                    trace_id=trace_id,
                )
                return ToolExecutionOutcome(
                    content=json.dumps(
                        [c.model_dump(mode="json") for c in courts],
                        ensure_ascii=False,
                    ),
                    artifacts={
                        "partial_slots": {
                            "venue_id": args.venue_id,
                            "date": args.date,
                            "start_time": args.start_time,
                            "end_time": args.end_time,
                        }
                    },
                )

            tools.append(
                RegisteredTool(
                    name="query_availability",
                    description="查询指定场馆、日期和时段的可用场地与占用情况，满场时可改查相邻时段。",
                    args_model=_BookingAvailabilityArgs,
                    handler=_query_avail,
                    progress_label="🏸 正在查询空闲场地…",
                )
            )

            async def _query_free_windows(args: _BookingFreeWindowArgs) -> ToolExecutionOutcome:
                windows = await court_tool.query_free_windows(
                    venue_id=args.venue_id,
                    date=date_cls.fromisoformat(args.date),
                    duration_hours=args.duration_hours,
                    period=args.period,
                    context_token=token,
                    trace_id=trace_id,
                )
                return ToolExecutionOutcome(
                    content=json.dumps(
                        [w.model_dump(mode="json", by_alias=True) for w in windows],
                        ensure_ascii=False,
                    ),
                    artifacts={
                        "partial_slots": {
                            "venue_id": args.venue_id,
                            "date": args.date,
                        }
                    },
                )

            tools.append(
                RegisteredTool(
                    name="query_free_windows",
                    description="按营业时间扫描连续可订时段，适合用户只说“今晚有场吗”时查询；"
                    "period 可选 MORNING/AFTERNOON/EVENING/NIGHT。",
                    args_model=_BookingFreeWindowArgs,
                    handler=_query_free_windows,
                    progress_label="🗓️ 正在查找可预约时段…",
                )
            )

        async def _quote_booking(args: _BookingQuoteArgs) -> ToolExecutionOutcome:
            quote = await self._booking_tool.quote(
                venue_id=args.venue_id,
                court_ids=list(args.court_ids),
                date=args.date,
                start_time=args.start_time,
                end_time=args.end_time,
                booking_mode=args.booking_mode,
                pricing_mode=args.pricing_mode,
                player_count=args.player_count,
                context_token=token,
                trace_id=trace_id,
            )
            quote_dump = quote.model_dump(mode="json", by_alias=True)
            quoted_slots: dict[str, Any] = {
                "venue_id": args.venue_id,
                "court_ids": list(args.court_ids),
                "date": args.date,
                "start_time": args.start_time,
                "end_time": args.end_time,
            }
            if args.booking_mode:
                quoted_slots["booking_mode"] = args.booking_mode
            if args.pricing_mode:
                quoted_slots["pricing_mode"] = args.pricing_mode
            if args.player_count is not None:
                quoted_slots["player_count"] = args.player_count
            return ToolExecutionOutcome(
                content=json.dumps(quote_dump, ensure_ascii=False),
                artifacts={
                    "quoted_result": quote_dump,
                    "quoted_slots": quoted_slots,
                },
            )

        tools.append(
            RegisteredTool(
                name="quote_booking",
                description="向 Java 后端请求指定场馆、场地和时段的精确预约报价（成功后系统将弹出人工确认卡片，绝不直接建单）。",
                args_model=_BookingQuoteArgs,
                handler=_quote_booking,
                progress_label="💰 正在向系统获取精确报价…",
                stop_after_success=True,
            )
        )
        return tools

    async def _merge_slots(self, message: str, prior: dict[str, Any]) -> dict[str, Any]:
        extracted: dict[str, Any] = {}
        try:
            slots = await self._model.generate_structured(
                [
                    ChatMessage(role="system", content=_get_extract_system_prompt()),
                    ChatMessage(role="user", content=_extract_user_prompt(message, prior)),
                ],
                BookingSlots,
            )
            extracted = slots.model_dump(exclude_none=True)
            if not extracted.get("court_ids"):
                extracted.pop("court_ids", None)
        except Exception as exc:  # LLM 不可用/解析失败时退化为确定性抽取。
            logger.warning(
                "booking slot llm extraction failed, falling back to regex",
                extra={"exception_type": type(exc).__name__},
            )

        fallback = _regex_extract(message)
        for key, value in fallback.items():
            extracted.setdefault(key, value)

        merged = dict(prior)
        for key, value in extracted.items():
            if value in (None, "", []):
                continue
            merged[key] = value
        return merged

    async def _auto_select_court_or_suggest_alternatives(
        self, slots: dict[str, Any], token: str, trace_id: str
    ) -> tuple[list[int], str | None]:
        """在缺失场地或满场时自动匹配空场地，或搜索相邻替代时段。"""
        if self._court_tool is None:
            return slots.get("court_ids", []), None

        try:
            d_val = date_cls.fromisoformat(str(slots["date"]))
            st_parts = str(slots["start_time"]).split(":")
            et_parts = str(slots["end_time"]).split(":")
            st_val = time_cls(int(st_parts[0]), int(st_parts[1]))
            et_val = time_cls(int(et_parts[0]), int(et_parts[1]))
        except Exception:
            return slots.get("court_ids", []), None

        try:
            avail = await self._court_tool.query_availability(
                venue_id=int(slots["venue_id"]),
                date=d_val,
                start_time=st_val,
                end_time=et_val,
                context_token=token,
                trace_id=trace_id,
            )
            open_courts = [c.court_id for c in avail if c.available]
            if open_courts:
                return open_courts[:1], None
        except Exception as exc:
            logger.warning("court availability check failed: %s", exc)

        alternatives = await self._find_adjacent_alternatives(
            venue_id=int(slots["venue_id"]),
            target_date=d_val,
            target_start=st_val,
            target_end=et_val,
            token=token,
            trace_id=trace_id,
        )
        if alternatives:
            alt_str = "\n".join(
                f"- {alt['start_time']}-{alt['end_time']} ({alt['court_name'] or str(alt['court_id']) + '号场地'})"
                for alt in alternatives
            )
            msg = (
                f"抱歉，{slots['date']} {slots['start_time']}-{slots['end_time']} 暂无可用场地。"
                f"为您找到以下相邻替代方案：\n{alt_str}\n请问是否调整预约时段？"
            )
            return [], msg

        return [], f"抱歉，{slots['date']} {slots['start_time']}-{slots['end_time']} 及相邻时段均无空余场地，请尝试更换日期或场馆。"

    async def _find_adjacent_alternatives(
        self,
        *,
        venue_id: int,
        target_date: date_cls,
        target_start: time_cls,
        target_end: time_cls,
        token: str,
        trace_id: str,
    ) -> list[dict[str, Any]]:
        if self._court_tool is None:
            return []

        duration_hours = max(1, target_end.hour - target_start.hour)
        offsets = [-2, -1, 1, 2]
        alts: list[dict[str, Any]] = []

        for offset in offsets:
            new_st_hour = target_start.hour + offset
            new_et_hour = new_st_hour + duration_hours
            if new_st_hour < 0 or new_et_hour > 23:
                continue
            try:
                st = time_cls(new_st_hour, target_start.minute)
                et = time_cls(new_et_hour, target_end.minute)
                avail = await self._court_tool.query_availability(
                    venue_id=venue_id,
                    date=target_date,
                    start_time=st,
                    end_time=et,
                    context_token=token,
                    trace_id=trace_id,
                )
                open_courts = [c for c in avail if c.available]
                if open_courts:
                    court = open_courts[0]
                    alts.append(
                        {
                            "start_time": st.strftime("%H:%M"),
                            "end_time": et.strftime("%H:%M"),
                            "court_id": court.court_id,
                            "court_name": court.court_name,
                        }
                    )
                    if len(alts) >= 3:
                        break
            except Exception:
                continue

        return alts

    async def _quote_confirm_node(self, state: BookingState) -> BookingState:
        slots = dict(state.get("slots", {}))
        token = str(state.get("context_token", ""))
        trace_id = str(state.get("trace_id", "")) or get_trace_id()
        prequoted = state.get("quoted_result")

        quoted_player_count = slots.get("player_count")
        if isinstance(prequoted, dict) and prequoted.get("totalAmount") is not None:
            quote_dump = prequoted
        else:
            try:
                quote = await self._booking_tool.quote(
                    venue_id=int(slots["venue_id"]),
                    court_ids=[int(c) for c in slots["court_ids"]],
                    date=str(slots["date"]),
                    start_time=str(slots["start_time"]),
                    end_time=str(slots["end_time"]),
                    booking_mode=slots.get("booking_mode"),
                    pricing_mode=slots.get("pricing_mode"),
                    player_count=slots.get("player_count"),
                    context_token=token,
                    trace_id=trace_id,
                )
                quote_dump = quote.model_dump(mode="json", by_alias=True)
            except ToolError as exc:
                _, alt_msg = await self._auto_select_court_or_suggest_alternatives(
                    slots, token, trace_id
                )
                response_msg = (
                    f"暂时无法完成当前预约（{exc}）。\n{alt_msg}"
                    if alt_msg
                    else f"暂时无法完成预约：{exc}。请尝试更改预约时间或更换场地。"
                )
                return {
                    "phase": "collecting",
                    "response": response_msg,
                    "requires_action": False,
                    "tool_calls": ["quote"],
                }

        key = str(state.get("idempotency_key", ""))
        action_id = str(state.get("pending_action_id") or "") or _new_action_id()
        prompt_text = _confirmation_prompt(quote_dump)
        payload: dict[str, Any] = {
            "action_id": action_id,
            "type": "confirm_booking",
            "title": "请确认场地预约报价",
            "description": prompt_text,
            "prompt": prompt_text,
            "quote": quote_dump,
            "idempotency_key": key,
        }

        decision = interrupt(payload)

        confirmed = False
        remark: str | None = None
        if isinstance(decision, dict):
            confirmed = str(decision.get("decision", "")).lower() == "confirm"
            raw_remark = decision.get("remark")
            if isinstance(raw_remark, str) and raw_remark.strip():
                remark = raw_remark.strip()
        else:
            confirmed = _is_confirmation(decision if isinstance(decision, str) else str(decision))

        if not confirmed:
            return {
                "phase": "cancelled",
                "last_action_id": action_id,
                "response": "已为您取消本次预约，未产生任何订单。",
                "requires_action": False,
                "tool_calls": ["quote"],
            }

        if _needs_lock_refresh(quote_dump):
            # 报价卡片缺失 lockToken 或短锁已过期（含 10 秒安全缓冲），确认前重新报价换取新锁。
            try:
                quote = await self._booking_tool.quote(
                    venue_id=int(slots["venue_id"]),
                    court_ids=[int(c) for c in slots["court_ids"]],
                    date=str(slots["date"]),
                    start_time=str(slots["start_time"]),
                    end_time=str(slots["end_time"]),
                    booking_mode=slots.get("booking_mode"),
                    pricing_mode=slots.get("pricing_mode"),
                    player_count=slots.get("player_count"),
                    context_token=token,
                    trace_id=trace_id,
                )
                quote_dump = quote.model_dump(mode="json", by_alias=True)
            except ToolError as exc:
                return {
                    "phase": "collecting",
                    "response": f"当前报价已过期（{exc}），请重新选择时段或场地。",
                    "requires_action": False,
                    "tool_calls": ["quote"],
                }
            if not quote_dump.get("available", True) or not quote_dump.get("lockToken"):
                return {
                    "phase": "collecting",
                    "response": "当前时段刚刚被其他用户占用或暂不可预约，请重新选择时段或场地。",
                    "requires_action": False,
                    "tool_calls": ["quote"],
                }
        quoted_player_count = quote_dump.get("playerCount", quoted_player_count)

        try:
            create_kwargs: dict[str, Any] = {
                "venue_id": int(slots["venue_id"]),
                "court_ids": [int(c) for c in slots["court_ids"]],
                "date": str(slots["date"]),
                "start_time": str(slots["start_time"]),
                "end_time": str(slots["end_time"]),
                "booking_mode": slots.get("booking_mode"),
                "pricing_mode": slots.get("pricing_mode"),
                "idempotency_key": key,
                "context_token": token,
                "trace_id": trace_id,
                "lock_token": quote_dump.get("lockToken"),
                "player_count": slots.get("player_count", quoted_player_count),
            }
            if remark is not None:
                create_kwargs["remark"] = remark
            result = await self._booking_tool.create_pending(**create_kwargs)
        except ToolError as exc:
            return {
                "phase": "cancelled",
                "last_action_id": action_id,
                "response": f"创建预约失败：{exc}",
                "requires_action": False,
                "tool_calls": ["quote", "create_pending"],
            }

        created = result.model_dump(mode="json", by_alias=True)
        return {
            "phase": "created",
            "last_action_id": action_id,
            "response": _created_prompt(created),
            "requires_action": False,
            "actions": [{"type": "booking_created", "booking": created}],
            "references": [created],
            "tool_calls": ["quote", "create_pending"],
        }


def _needs_lock_refresh(quote_dump: dict[str, Any]) -> bool:
    if not quote_dump.get("lockToken"):
        return True
    expires_raw = quote_dump.get("lockExpiresAt")
    if not isinstance(expires_raw, str) or not expires_raw.strip():
        return False
    try:
        expires_at = datetime.fromisoformat(expires_raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return True
    now = datetime.now(expires_at.tzinfo) if expires_at.tzinfo is not None else datetime.now()
    return expires_at <= now + timedelta(seconds=10)


def _new_idempotency_key() -> str:
    # 每个预约一个稳定幂等键（存入会话状态）：重复确认由 Java 侧回放首次结果，只创建一个预约。
    return f"booking-{uuid4().hex}"


def _new_action_id() -> str:
    return f"act_{uuid4().hex[:16]}"


def _extract_user_prompt(message: str, prior: dict[str, Any]) -> str:
    if prior:
        return f"已知槽位：{prior}\n新消息：{message}"
    return f"新消息：{message}"


def _interrupt_payload(result_state: dict[str, Any]) -> dict[str, Any]:
    interrupts = result_state.get("__interrupt__")
    if not interrupts:
        return {}
    first = interrupts[0]
    value = getattr(first, "value", first)
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _interrupt_payload_from_snapshot(snapshot: Any) -> dict[str, Any]:
    for task in getattr(snapshot, "tasks", ()):  # StateSnapshot.tasks
        for intr in getattr(task, "interrupts", ()):
            value = getattr(intr, "value", None)
            if isinstance(value, dict):
                return cast(dict[str, Any], value)
    return {}


def _confirmation_prompt(quote: dict[str, Any]) -> str:
    return (
        f"报价确认：场馆 {quote.get('venueId')}、日期 {quote.get('date')}、"
        f"{quote.get('startTime')}-{quote.get('endTime')}、"
        f"场地 {quote.get('courtIds')}，时长 {quote.get('duration')} 小时，"
        f"合计 {quote.get('totalAmount')} 元。确认预约请回复“确认”，取消请回复“取消”。"
    )


def _created_prompt(created: dict[str, Any]) -> str:
    return (
        f"已为您创建待支付预约：单号 {created.get('bookingNo')}，"
        f"金额 {created.get('totalAmount')} 元，请尽快前往支付。"
    )


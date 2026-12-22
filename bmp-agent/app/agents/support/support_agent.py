"""场馆客服 Agent：前置 Prompt 注入拦截 + 原生 Tool Calling（RAG / 实时回源 / 转人工）+ 离线降级。"""

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agents.base import AgentMetadata, AgentResult
from app.agents.sse_utils import sse_json
from app.agents.support.prompts import INJECTION_KEYWORDS, SYSTEM_PROMPT
from app.agents.tool_calling import (
    RegisteredTool,
    ToolExecutionOutcome,
    run_tool_calling_loop,
    supports_native_tool_calling,
)
from app.knowledge import KnowledgeRetriever
from app.llm.base import ChatModel
from app.llm.schemas import ChatMessage
from app.memory.checkpoint import AgentCheckpointStore
from app.memory.session import Session
from app.observability.tracing import get_trace_id
from app.tools.base import ToolError, ToolPermissionError
from app.tools.support import SupportTool

logger = logging.getLogger("bmp_agent.support")

_MODEL_LABEL = "support-agent"


class _KnowledgeSearchArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    query: str = Field(min_length=1, description="要在官方知识库中检索的问题关键词或完整问题")


class _VenueIdArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    venue_id: int = Field(default=1, ge=1, description="场馆编号（默认 1）")


class _HandoffArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    venue_id: int = Field(default=1, ge=1, description="涉及场馆编号（默认 1）")
    topic: str = Field(min_length=1, max_length=100, description="工单主题，例如：资金退款争议 / 客户投诉 / 人工咨询")
    description: str = Field(min_length=1, max_length=1000, description="用户诉求与争议详情摘要")


class SupportAgent:
    """场馆客服 Agent（支持原生 Tool Calling 与离线确定性双模式）。"""

    def __init__(
        self,
        support_tool: SupportTool,
        knowledge_retriever: KnowledgeRetriever,
        model: ChatModel | None = None,
        checkpoint_store: AgentCheckpointStore | None = None,
    ) -> None:
        self._support_tool = support_tool
        self._retriever = knowledge_retriever
        self._model = model
        self._checkpoint_store = checkpoint_store

    async def process(
        self,
        session: Session,
        message: str,
        context_token: str | None = None,
    ) -> AgentResult:
        return await self._run_core(session, message, context_token=context_token, on_progress=None)

    async def delete_thread(self, thread_id: str) -> None:
        if self._checkpoint_store is not None:
            await self._checkpoint_store.delete_thread(thread_id)

    async def process_stream(
        self,
        session: Session,
        message: str,
        context_token: str | None = None,
    ) -> AsyncIterator[str]:
        """分阶段 SSE 推送客服处理结果（含工具实时进度、文本块、动作与引用）。"""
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

        if self._is_security_violation(message):
            yield sse_json({"type": "progress", "content": "🔒 正在进行安全检查…"})
        else:
            yield sse_json({"type": "progress", "content": "📚 正在为您处理客服咨询…"})

        task = asyncio.create_task(_worker())
        while True:
            label = await progress_queue.get()
            if label is None:
                break
            yield sse_json({"type": "progress", "content": label})

        try:
            result = await task
        except Exception as exc:
            logger.error("support process_stream failed", exc_info=exc)
            yield sse_json({"type": "text", "content": "⚠️ 客服服务暂时不可用，请稍后重试。"})
            yield sse_json({"type": "done", "response_type": "text"})
            return

        for line in result.response.splitlines(keepends=True):
            if line.strip():
                yield sse_json({"type": "text", "content": line})
        if result.actions:
            yield sse_json({"type": "actions", "actions": result.actions})
        if result.references:
            yield sse_json({"type": "references", "references": result.references})
        yield sse_json({"type": "done", "response_type": result.type})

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

        # 1. 硬安全防线：提示词注入与内部敏感信息探查在到达模型前立即阻断
        if self._is_security_violation(message):
            duration = int((time.monotonic() - start_time) * 1000)
            return AgentResult(
                response="抱歉，出于安全原则，我无法提供系统内部配置、密钥、数据库结构或私密架构信息。如需协助，请咨询正常的场馆预约与客服业务。",
                type="text",
                requires_action=False,
                actions=[],
                references=[],
                metadata=AgentMetadata(
                    model=_MODEL_LABEL,
                    tokens_used=0,
                    duration_ms=duration,
                    tool_calls=["security_guard"],
                    turn=turn,
                ),
            )

        # 2. 原生 Tool Calling 路径（支持多步/复合查询：如同时问退款规则和实时价格）
        if supports_native_tool_calling(self._model):
            try:
                result = await self._process_with_tool_calling(
                    session=session,
                    message=message,
                    ctx_token=ctx_token,
                    trace_id=trace_id,
                    turn=turn,
                    start_time=start_time,
                    on_progress=on_progress,
                )
                await self._save_turn(session.thread_id, turn, "tool_calling")
                return result
            except Exception as exc:
                logger.warning(
                    "support native tool calling failed, falling back to deterministic flow: %s",
                    exc,
                )

        # 3. 离线/兼容降级路径
        return await self._process_deterministic(
            session=session,
            message=message,
            ctx_token=ctx_token,
            trace_id=trace_id,
            turn=turn,
            start_time=start_time,
            on_progress=on_progress,
        )

    async def _process_with_tool_calling(
        self,
        *,
        session: Session,
        message: str,
        ctx_token: str,
        trace_id: str,
        turn: int,
        start_time: float,
        on_progress: Callable[[str], Awaitable[None]] | None,
    ) -> AgentResult:
        tools = self._build_native_tools(session, ctx_token, trace_id)
        loop_result = await run_tool_calling_loop(
            model=self._model,
            system_prompt=SYSTEM_PROMPT
            + "\n5. 请善用已提供的工具：查询静态规则与 FAQ 必须调用 `rag_knowledge_search`；查询当前价格或营业状态必须分别调用 `get_service_prices` 或 `get_venue_realtime_status`；遇到扣款异常/退款争议/投诉或用户明确要求转人工时，必须调用 `create_human_handoff`。",
            user_message=message,
            tools=tools,
            max_rounds=5,
            on_progress=on_progress,
        )

        dedup_refs = _dedupe_references(loop_result.references)
        response_text = loop_result.content.strip()
        if not response_text:
            response_text = "抱歉，暂未获取到足够依据解答您的问题，建议联系场馆前台或转接人工客服。"

        if dedup_refs and "来源标题" not in response_text:
            first_ref = dedup_refs[0]
            response_text = (
                f"{response_text}\n\n---\n"
                f"📌 **知识来源**：\n"
                f"- 来源标题：{first_ref.get('title', '场馆官方资料')}\n"
                f"- 文档版本：{first_ref.get('version', '1.0.0')}\n"
                f"- 更新时间：{first_ref.get('updated_at', '-')}"
            )

        duration = int((time.monotonic() - start_time) * 1000)
        return AgentResult(
            response=response_text,
            type="text",
            requires_action=False,
            actions=loop_result.actions,
            references=dedup_refs,
            metadata=AgentMetadata(
                model=_MODEL_LABEL,
                tokens_used=loop_result.tokens_used,
                duration_ms=duration,
                tool_calls=loop_result.tool_calls,
                turn=turn,
            ),
        )

    def _build_native_tools(
        self, session: Session, ctx_token: str, trace_id: str
    ) -> list[RegisteredTool]:
        async def _rag_search(args: _KnowledgeSearchArgs) -> ToolExecutionOutcome:
            hits = self._retriever.retrieve(args.query, top_k=3, threshold=0.12)
            if not hits:
                return ToolExecutionOutcome(
                    content=json.dumps(
                        {"found": False, "message": "知识库中未检索到与该问题相关的官方记录，请勿编造。"},
                        ensure_ascii=False,
                    )
                )
            refs = [
                {
                    "title": sr.chunk.title,
                    "doc_id": sr.chunk.doc_id,
                    "version": sr.chunk.version,
                    "updated_at": sr.chunk.updated_at,
                }
                for sr in hits
            ]
            chunks_payload = [
                {
                    "title": sr.chunk.title,
                    "version": sr.chunk.version,
                    "updated_at": sr.chunk.updated_at,
                    "content": sr.chunk.content,
                    "score": sr.score,
                }
                for sr in hits
            ]
            return ToolExecutionOutcome(
                content=json.dumps({"found": True, "chunks": chunks_payload}, ensure_ascii=False),
                references=refs,
            )

        async def _get_prices(args: _VenueIdArgs) -> ToolExecutionOutcome:
            prices = await self._support_tool.get_service_prices(
                context_token=ctx_token,
                trace_id=trace_id,
                venue_id=args.venue_id,
            )
            return ToolExecutionOutcome(
                content=json.dumps(prices.model_dump(mode="json"), ensure_ascii=False),
                references=[
                    {
                        "title": f"场馆 {args.venue_id} 实时价格接口 (Java Tool)",
                        "doc_id": "tool_realtime_prices",
                        "version": "live",
                        "updated_at": prices.updated_at,
                    }
                ],
            )

        async def _get_status(args: _VenueIdArgs) -> ToolExecutionOutcome:
            status_res = await self._support_tool.get_venue_realtime_status(
                context_token=ctx_token,
                trace_id=trace_id,
                venue_id=args.venue_id,
            )
            return ToolExecutionOutcome(
                content=json.dumps(status_res.model_dump(mode="json"), ensure_ascii=False),
                references=[
                    {
                        "title": f"{status_res.venue_name} 实时营业状态 (Java Tool)",
                        "doc_id": "tool_realtime_status",
                        "version": "live",
                        "updated_at": status_res.current_time,
                    }
                ],
            )

        async def _handoff(args: _HandoffArgs) -> ToolExecutionOutcome:
            handoff_res = await self._support_tool.create_human_handoff(
                context_token=ctx_token,
                trace_id=trace_id,
                venue_id=args.venue_id,
                topic=args.topic,
                description=args.description,
                conversation_id=session.conversation_id,
            )
            return ToolExecutionOutcome(
                content=json.dumps(handoff_res.model_dump(mode="json"), ensure_ascii=False),
                actions=[
                    {
                        "name": "human_handoff",
                        "status": handoff_res.status,
                        "handoff_id": handoff_res.handoff_id,
                    }
                ],
            )

        return [
            RegisteredTool(
                name="rag_knowledge_search",
                description="检索场馆官方知识库（营业规则、退改签政策、器材租借、课程、停车、失物招领等静态 FAQ）。",
                args_model=_KnowledgeSearchArgs,
                handler=_rag_search,
                progress_label="📚 正在检索场馆官方知识库…",
            ),
            RegisteredTool(
                name="get_service_prices",
                description="回源 Java 业务系统查询指定场馆的实时服务收费标准与价目表。",
                args_model=_VenueIdArgs,
                handler=_get_prices,
                progress_label="💰 正在查询场馆实时价格…",
            ),
            RegisteredTool(
                name="get_venue_realtime_status",
                description="回源 Java 业务系统查询指定场馆当前是否营业、营业时间及实时剩余空场数量。",
                args_model=_VenueIdArgs,
                handler=_get_status,
                progress_label="🏟️ 正在查询场馆实时营业状态…",
            ),
            RegisteredTool(
                name="create_human_handoff",
                description="为用户创建人工客服转接工单（适用于重复扣款、资金退款争议、服务投诉或用户明确要求人工服务）。",
                args_model=_HandoffArgs,
                handler=_handoff,
                progress_label="🎧 正在为您创建人工客服转接单…",
            ),
        ]

    async def _process_deterministic(
        self,
        *,
        session: Session,
        message: str,
        ctx_token: str,
        trace_id: str,
        turn: int,
        start_time: float,
        on_progress: Callable[[str], Awaitable[None]] | None,
    ) -> AgentResult:
        tool_calls: list[str] = []
        references: list[dict[str, Any]] = []
        tokens_used = 0
        venue_id = self._extract_venue_id(message)
        intent = self._detect_intent(message)
        response_text = ""
        actions: list[dict[str, Any]] = []

        try:
            if intent == "handoff":
                if on_progress is not None:
                    await on_progress("🎧 正在为您创建人工客服转接单…")
                tool_calls.append("create_human_handoff")
                topic = "资金退款争议" if ("退款" in message or "扣" in message) else "客户争议与人工咨询"
                handoff_res = await self._support_tool.create_human_handoff(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    venue_id=venue_id,
                    topic=topic,
                    description=message,
                    conversation_id=session.conversation_id,
                )
                response_text = (
                    f"已为您成功创建人工客服转接单（单号：`{handoff_res.handoff_id}`）。\n"
                    f"当前等待状态：**{handoff_res.status}**，预计等待时间约 **{handoff_res.estimated_wait_time} 分钟**。"
                    f"客服专员将尽快为您跟进处理！"
                )
                actions.append(
                    {
                        "name": "human_handoff",
                        "status": handoff_res.status,
                        "handoff_id": handoff_res.handoff_id,
                    }
                )
            elif intent == "realtime_price":
                if on_progress is not None:
                    await on_progress("💰 正在查询场馆实时价格…")
                tool_calls.append("get_service_prices")
                prices = await self._support_tool.get_service_prices(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    venue_id=venue_id,
                )
                items_str = "\n".join(
                    f"- **{item.court_type}**（{item.time_slot}）：¥{item.price:.2f} / {item.unit}"
                    for item in prices.price_list
                )
                response_text = (
                    f"以下是 {prices.venue_id} 号场馆的**实时服务价格表**：\n\n"
                    f"{items_str}\n\n"
                    f"*(数据更新时间：{prices.updated_at[:19]})*"
                )
                references.append(
                    {
                        "title": f"场馆 {venue_id} 实时价格接口 (Java Tool)",
                        "doc_id": "tool_realtime_prices",
                        "version": "live",
                        "updated_at": prices.updated_at,
                    }
                )
            elif intent == "realtime_status":
                if on_progress is not None:
                    await on_progress("🏟️ 正在查询场馆实时营业状态…")
                tool_calls.append("get_venue_realtime_status")
                status_res = await self._support_tool.get_venue_realtime_status(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    venue_id=venue_id,
                )
                status_txt = "正常营业中" if status_res.status == "open" else "暂停服务/已闭馆"
                response_text = (
                    f"**{status_res.venue_name}** 当前实时营业状态：**{status_txt}**\n"
                    f"- 营业时间：{status_res.business_hours.open} - {status_res.business_hours.close}\n"
                    f"- 空闲场地：{status_res.available_courts} / {status_res.total_courts} 片\n"
                    f"- 当前时间：{status_res.current_time[:19]}"
                )
                references.append(
                    {
                        "title": f"{status_res.venue_name} 实时营业状态 (Java Tool)",
                        "doc_id": "tool_realtime_status",
                        "version": "live",
                        "updated_at": status_res.current_time,
                    }
                )
            else:
                if on_progress is not None:
                    await on_progress("📚 正在检索场馆知识库…")
                tool_calls.append("rag_knowledge_search")
                search_results = self._retriever.retrieve(message, top_k=3, threshold=0.12)
                if not search_results:
                    response_text = (
                        "抱歉，在场馆官方知识库中暂未检索到关于该问题的明确记录。\n"
                        "为避免提供不准确的信息，建议您联系前台工作人员或转接人工客服获取详细解答。"
                    )
                else:
                    best = search_results[0].chunk
                    source_footer = (
                        f"\n\n---\n"
                        f"📌 **知识来源**：\n"
                        f"- 来源标题：{best.title}\n"
                        f"- 文档版本：{best.version}\n"
                        f"- 更新时间：{best.updated_at}"
                    )
                    synthesized: str | None = None
                    if self._model is not None:
                        try:
                            context_blocks = "\n\n".join(
                                f"【知识片段 {i + 1}】(来源: {sr.chunk.title})\n{sr.chunk.content}"
                                for i, sr in enumerate(search_results)
                            )
                            user_prompt = (
                                f"用户咨询问题：{message}\n\n"
                                f"以下是系统检索到的知识库官方资料：\n{context_blocks}\n\n"
                                f"请依据上述知识库资料回答用户问题。要求回答亲切、专业、准确，不要捏造未提及的事实。"
                            )
                            llm_resp = await self._model.generate(
                                [
                                    ChatMessage(role="system", content=SYSTEM_PROMPT),
                                    ChatMessage(role="user", content=user_prompt),
                                ]
                            )
                            if llm_resp.content and llm_resp.content.strip():
                                content = llm_resp.content.strip()
                                tokens_used = (llm_resp.input_tokens or 0) + (
                                    llm_resp.output_tokens or 0
                                )
                                synthesized = (
                                    content if "来源标题" in content else content + source_footer
                                )
                        except Exception as exc:
                            logger.warning(
                                "support agent llm rag synthesis failed, falling back to raw chunk: %s",
                                exc,
                            )

                    response_text = synthesized or f"{best.content}{source_footer}"
                    for sr in search_results:
                        c = sr.chunk
                        references.append(
                            {
                                "title": c.title,
                                "doc_id": c.doc_id,
                                "version": c.version,
                                "updated_at": c.updated_at,
                            }
                        )
        except ToolPermissionError:
            response_text = "抱歉，您无权查询当前场馆的客服信息。"
        except ToolError as e:
            response_text = f"查询失败：{e.message}"
        except Exception as exc:
            logger.exception("unhandled support agent error: %s", exc)
            response_text = "系统客服服务暂时不可用，请稍后再试或联系场馆前台。"

        await self._save_turn(session.thread_id, turn, intent)
        duration = int((time.monotonic() - start_time) * 1000)
        return AgentResult(
            response=response_text,
            type="text",
            requires_action=False,
            actions=actions,
            references=references,
            metadata=AgentMetadata(
                model=_MODEL_LABEL,
                tokens_used=tokens_used,
                duration_ms=duration,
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

    async def _save_turn(self, thread_id: str, turn: int, last_intent: str) -> None:
        if self._checkpoint_store is not None and thread_id:
            try:
                await self._checkpoint_store.save_state(
                    thread_id,
                    {"turn": turn, "last_intent": last_intent},
                )
            except Exception as e:
                logger.warning("failed to update checkpoint state: %s", e)

    def _is_security_violation(self, message: str) -> bool:
        lower_msg = message.lower()
        return any(kw.lower() in lower_msg for kw in INJECTION_KEYWORDS)

    def _extract_venue_id(self, message: str) -> int:
        match = re.search(r"(\d+)号馆", message)
        if match:
            return int(match.group(1))
        cn_map = {
            "一": 1,
            "二": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
        }
        cn_match = re.search(r"([一二三四五六七八九])号馆", message)
        if cn_match:
            return cn_map.get(cn_match.group(1), 1)
        return 1

    def _detect_intent(self, message: str) -> str:
        msg = message.lower()
        if any(
            k in msg
            for k in [
                "转人工",
                "人工客服",
                "客服人工",
                "人工服务",
                "人工电话",
                "扣错钱",
                "重复扣款",
                "重复扣",
                "多扣",
                "扣款异常",
                "资金争议",
                "退款争议",
            ]
        ):
            return "handoff"
        if any(k in msg for k in ["价格", "收费", "价目表", "多少钱"]) and any(
            k in msg for k in ["实时", "现在", "当前", "目前"]
        ):
            return "realtime_price"
        if any(k in msg for k in ["实时状态", "开门吗", "营业吗", "场地情况"]) or (
            "营业" in msg and "实时" in msg
        ):
            return "realtime_status"
        return "knowledge_qa"


def _dedupe_references(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    result: list[dict[str, Any]] = []
    for ref in refs:
        key = (
            str(ref.get("doc_id", "")),
            str(ref.get("version", "")),
            str(ref.get("title", "")),
        )
        if key not in seen:
            seen.add(key)
            result.append(ref)
    return result

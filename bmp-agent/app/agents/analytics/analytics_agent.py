"""经营分析 Agent：处理经营总览、趋势图表、热力图、财务构成与场馆对比请求。

主要设计点：
- 严格遵循受控工具原则：模型与 Agent 绝不生成或执行任意 SQL。
- 身份与范围完全依赖 Java 服务端裁定：忽略前端/模型伪造的范围。
- 格式化标准输出：包含统计周期、数据范围、指标口径及受控 ECharts 图表数据。
"""

import logging
import re
import time
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from datetime import time as time_cls
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.base import AgentMetadata, AgentResult
from app.agents.sse_utils import sse_json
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
    """经营分析 Agent 意图识别结构。"""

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
        description="用户意图分类：overview(总览), booking_trend(预约趋势), court_heatmap(利用率热力图), finance_trend(财务趋势), revenue_breakdown(收入构成), venue_comparison(场馆对比), court_availability(实时场地空闲与占用查询), chitchat(问候/自我介绍/模型功能问答), out_of_scope(无关问题)",
    )
    start_date: str | None = Field(default=None, description="开始日期 yyyy-MM-dd")
    end_date: str | None = Field(default=None, description="结束日期 yyyy-MM-dd")
    venue_id: int | None = Field(default=None, description="场馆ID")
    chitchat_response: str | None = Field(
        default=None,
        description="针对 chitchat 或 out_of_scope 意图时，直接生成的友好回复或引导提示",
    )


def _get_intent_system_prompt() -> str:
    today_str = date.today().isoformat()
    return (
        "你是羽毛球场馆经营分析助手的意图识别与参数分流器。\n"
        "你的任务是分析用户的自然语言输入，准确识别用户的意图并提取相关参数。\n"
        f"当前系统日期为：{today_str}。\n\n"
        "意图分类说明：\n"
        "- overview: 经营总览、综合概况、整体指标汇报、经营数据\n"
        "- booking_trend: 场地预约量、预订趋势、场次变化\n"
        "- court_heatmap: 场地利用率、热力图、高峰时段、繁忙程度\n"
        "- finance_trend: 财务收支、支出走势、净收益\n"
        "- revenue_breakdown: 业务收入构成、占比、分类来源\n"
        "- venue_comparison: 各场馆对比、多场馆横向比较\n"
        "- court_availability: 查询实时空闲场地、当前/今日哪些场地是空闲的、场地空闲与占用情况实时快照（如“帮我查一下当前哪些场地是空闲的”、“查空闲场地”、“现在有哪些场地是空的”、“今晚有哪些空场”等）\n"
        "- chitchat: 问候招呼（如“你好”、“在吗”）、自我介绍询问（如“你是什么模型”、“你是谁”、“你能干什么”）、身份确认\n"
        "- out_of_scope: 完全无关的提问（如“天气怎么样”、“帮我写一段代码”等），以及需要直接支付或创建订单的预订写操作（如“我要支付订场”、“帮我建一个预约单”等）。\n\n"
        "重要：若用户仅询问实时场地空闲或当前场地占用情况，请准确判定为 court_availability 意图；若用户明确要求直接扣款/建单支付，请判定为 out_of_scope，并在 chitchat_response 字段中友好说明我是经营分析助手，支持实时空闲状态与经营数据查询，若需完成支付建单请前往【场地预订】功能或切换至【智能预订助手】。\n\n"
        "当 intent 为 chitchat 或 out_of_scope 时，请在 chitchat_response 字段中生成一段亲切专业的自然语言回复，"
        "自我介绍为“羽毛球场馆经营分析助手”，并告知用户您可以提供实时空闲场地查询、经营总览、预约趋势、利用率热力图、财务收支及场馆对比分析。"
    )


class AnalyticsAgent:
    """经营分析 Agent。"""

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
        start_time = time.monotonic()
        trace_id = get_trace_id()
        ctx_token = context_token or ""

        # 读取轮次历史
        turn = 1
        if self._checkpoint_store is not None and session.thread_id:
            try:
                state = await self._checkpoint_store.load_state(session.thread_id)
                if state and isinstance(state, dict):
                    turn = int(state.get("turn", 0)) + 1
            except Exception as e:
                logger.warning("failed to fetch checkpoint state: %s", e)

        # 意图识别与参数抽取
        intent, start_date, end_date, venue_id, chitchat_resp = await self._parse_intent_and_params(message)

        tool_calls: list[str] = []
        actions: list[dict[str, Any]] = []
        response_type = "analytics"

        try:
            if intent in ("chitchat", "out_of_scope"):
                response_type = "text"
                formatted_response = (
                    chitchat_resp
                    or "你好！我是羽毛球场馆经营分析助手 📊\n\n我可以为您提供经营总览、预约趋势、场地利用率热力图、财务收支走势、业务构成及多场馆对比等数据。"
                )
            elif intent == "booking_trend":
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
                formatted_response, actions = await self._handle_court_availability(
                    context_token=ctx_token,
                    trace_id=trace_id,
                    start_date=start_date,
                    venue_id=venue_id,
                    message=message,
                )
            else:  # default overview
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
            actions = []
        except ToolError as exc:
            formatted_response = f"⚠️ 数据查询失败：{exc.message}"
            actions = []
        except Exception as exc:
            logger.error("analytics agent process error", exc_info=exc)
            formatted_response = "⚠️ 系统在处理经营分析请求时遇到了异常，请稍后重试。"
            actions = []

        # 保存轮次
        if self._checkpoint_store is not None and session.thread_id:
            try:
                await self._checkpoint_store.save_state(session.thread_id, {"turn": turn})
            except Exception as e:
                logger.warning("failed to save checkpoint state: %s", e)

        duration_ms = int((time.monotonic() - start_time) * 1000)

        metadata = AgentMetadata(
            model=_MODEL_LABEL,
            tokens_used=0,
            duration_ms=duration_ms,
            tool_calls=tool_calls,
            turn=turn,
        )

        return AgentResult(
            response=formatted_response,
            type=response_type,
            requires_action=False,
            actions=actions,
            references=[],
            metadata=metadata,
        )

    async def process_stream(
        self,
        session: Session,
        message: str,
        context_token: str | None = None,
    ) -> AsyncIterator[str]:
        """流式处理经营分析请求，通过 SSE 分阶段推送结果。

        推送事件格式（JSON Lines，每行以 \n\n 结尾）：
          {"type": "progress", "content": "..."}   — 进度提示
          {"type": "text",     "content": "..."}   — Markdown 文本块
          {"type": "actions",  "actions": [...]}    — 图表/动作数据
          {"type": "done"}                          — 流结束标记
        """
        ctx_token = context_token or ""
        trace_id = get_trace_id()

        # ── 阶段 1：推送进度提示 ──────────────────────────────────────────
        yield sse_json({"type": "progress", "content": "🔍 正在分析您的问题…"})

        # ── 阶段 2：意图识别（必须非流，等结构化 JSON 结果）───────────────
        try:
            intent, start_date, end_date, venue_id, chitchat_resp = (
                await self._parse_intent_and_params(message)
            )
        except Exception as exc:
            logger.error("analytics stream intent parsing failed", exc_info=exc)
            yield sse_json({"type": "text", "content": "⚠️ 意图识别失败，请稍后重试。"})
            yield sse_json({"type": "done"})
            return

        # ── 阶段 3：工具调用 ─────────────────────────────────────────────
        formatted_response: str
        actions: list[dict[str, Any]] = []
        response_type = "analytics"

        if intent in ("chitchat", "out_of_scope"):
            response_type = "text"
            formatted_response = (
                chitchat_resp
                or (
                    "你好！我是羽毛球场馆经营分析助手 📊\n\n"
                    "我可以为您提供经营总览、预约趋势、场地利用率热力图、"
                    "财务收支走势、业务构成及多场馆对比等数据。"
                )
            )
        else:
            # 非闲聊意图：告知用户正在查询数据
            yield sse_json({"type": "progress", "content": "📡 正在查询经营数据…"})
            try:
                if intent == "booking_trend":
                    res = await self._analytics_tool.get_booking_trend(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "court_heatmap":
                    res = await self._analytics_tool.get_court_heatmap(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "finance_trend":
                    res = await self._analytics_tool.get_finance_trend(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "revenue_breakdown":
                    res = await self._analytics_tool.get_revenue_breakdown(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "venue_comparison":
                    res = await self._analytics_tool.get_venue_comparison(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
                elif intent == "court_availability":
                    formatted_response, actions = await self._handle_court_availability(
                        context_token=ctx_token,
                        trace_id=trace_id,
                        start_date=start_date,
                        venue_id=venue_id,
                        message=message,
                    )
                else:  # overview
                    res = await self._analytics_tool.get_overview(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                    formatted_response, actions = self._format_agent_output(intent, res)
            except ToolPermissionError:
                formatted_response = (
                    "❌ **访问拒绝**：权限不足。\n\n"
                    "经营分析数据仅对平台会长（`PRESIDENT`）和场馆管理者（`VENUE_MANAGER`）开放。"
                    "请检查您的当前登录账号角色。"
                )
                response_type = "text"
            except ToolError as exc:
                formatted_response = f"⚠️ 数据查询失败：{exc.message}"
                response_type = "text"
            except Exception as exc:
                logger.error("analytics agent stream tool error", exc_info=exc)
                formatted_response = "⚠️ 系统在处理经营分析请求时遇到了异常，请稍后重试。"
                response_type = "text"

        # ── 阶段 4：流式推送 Markdown 文本（按行分块）───────────────────
        for line in formatted_response.splitlines(keepends=True):
            if line.strip():
                yield sse_json({"type": "text", "content": line})

        # ── 阶段 5：推送图表/动作数据 ────────────────────────────────────
        if actions:
            yield sse_json({"type": "actions", "actions": actions})

        # ── 阶段 6：流结束 ───────────────────────────────────────────────
        yield sse_json({"type": "done", "response_type": response_type})

    async def delete_thread(self, thread_id: str) -> None:
        if self._checkpoint_store is not None and thread_id:
            try:
                await self._checkpoint_store.delete_thread(thread_id)
            except Exception as e:
                logger.warning("failed to delete thread checkpoint: %s", e)

    async def _parse_intent_and_params(
        self, message: str
    ) -> tuple[str, str | None, str | None, int | None, str | None]:
        # 1. 尝试使用 LLM 进行结构化意图识别与参数抽取
        if self._model is not None:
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
                    "analytics agent llm intent parsing failed, falling back to rules: %s",
                    exc,
                )

        # 2. 确定性规则兜底（降级策略）
        return self._regex_parse_intent_and_params(message)

    def _regex_parse_intent_and_params(
        self, message: str
    ) -> tuple[str, str | None, str | None, int | None, str | None]:
        msg = message.lower()
        chitchat_response: str | None = None

        # Intent detection
        if any(k in msg for k in ["空闲", "空场", "哪些场地是空", "查场地", "空闲场地"]):
            intent = "court_availability"
        elif any(k in msg for k in ["预订场地", "订场", "订场地", "我要订场地", "立即建单"]):
            intent = "out_of_scope"
            chitchat_response = (
                "我是羽毛球场馆经营分析助手 📊，主要为您提供实时空闲场地查询、经营总览、预约趋势、场地利用率热力图等宏观经营数据分析。\n\n"
                "如需直接提交预约订单或支付，请前往系统【场地预订】页面或在上方切换至【智能预订助手】。"
            )
        elif any(k in msg for k in ["对比", "比较", "横向", "各场馆"]):
            intent = "venue_comparison"
        elif any(k in msg for k in ["热力图", "利用率", "高峰", "繁忙时段", "时段"]):
            intent = "court_heatmap"
        elif any(k in msg for k in ["构成", "占比", "业务", "来源", "分类"]):
            intent = "revenue_breakdown"
        elif any(k in msg for k in ["财务", "收支", "支出", "净收益"]):
            intent = "finance_trend"
        elif any(k in msg for k in ["预约量", "预订量", "场次", "趋势"]):
            intent = "booking_trend"
        elif any(k in msg for k in ["总览", "概况", "整体", "经营分析", "数据看板"]):
            intent = "overview"
        elif any(
            k in msg
            for k in [
                "你好",
                "在吗",
                "哈喽",
                "hello",
                "hi",
                "模型",
                "你是谁",
                "你能干什么",
                "介绍",
                "名字",
            ]
        ):
            intent = "chitchat"
        else:
            intent = "out_of_scope"

        if chitchat_response is None and intent in ("chitchat", "out_of_scope"):
            chitchat_response = (
                "你好！我是羽毛球场馆经营分析助手 📊\n\n"
                "您可以向我询问：\n"
                "- 📊 **经营总览**（例如：“查看本月经营总览”）\n"
                "- 📈 **预约趋势**（例如：“最近一周预约趋势”）\n"
                "- 🔥 **利用率热力图**（例如：“场地利用率热力图”）\n"
                "- 💰 **财务收支**（例如：“本月财务收支走势”）\n"
                "- 🍩 **收入构成**（例如：“业务收入构成占比”）\n"
                "- 🏢 **多场馆对比**（例如：“各场馆经营数据对比”）"
            )

        # Date range extraction
        today = date.today()
        start_date_str = None
        end_date_str = None

        iso_dates = []
        for raw_d in re.findall(r"\d{4}-\d{2}-\d{2}", message):
            try:
                date.fromisoformat(raw_d)
                iso_dates.append(raw_d)
            except ValueError:
                pass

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

        # Venue ID extraction
        venue_id = None
        venue_match = re.search(r"(\d+)号(?:场馆|馆)", message)
        if venue_match:
            venue_id = int(venue_match.group(1))

        return intent, start_date_str, end_date_str, venue_id, chitchat_response

    def _format_agent_output(
        self, intent: str, result: AnalyticsResult
    ) -> tuple[str, list[dict[str, Any]]]:
        lines: list[str] = []

        # 1. 标题与头部
        title_map = {
            "overview": "📊 经营总览分析报告",
            "booking_trend": "📈 场地预约趋势报告",
            "court_heatmap": "🔥 场地利用率与热力图分析",
            "finance_trend": "💰 财务收支趋势报告",
            "revenue_breakdown": "🍩 业务收入构成与占比分析",
            "venue_comparison": "🏢 多场馆经营横向对比报告",
        }
        lines.append(f"## {title_map.get(intent, '📊 经营分析报告')}\n")

        # 2. 统计周期与数据范围
        meta = result.meta
        if meta and meta.period and meta.scope:
            lines.append(
                f"- **统计周期**：`{meta.period.start_date or '-'}` 至 `{meta.period.end_date or '-'}` ({meta.period.granularity or 'DAY'})"
            )
            lines.append(
                f"- **数据范围**：`{meta.scope.venue_name or meta.scope.description or '全部场馆'}` (范围级别: `{meta.scope.level or 'ALL'}`)"
            )
            lines.append("")

        # 3. 核心 KPI 摘要
        if result.kpis:
            lines.append("### 💡 核心指标摘要")
            for kpi in result.kpis:
                lines.append(f"- **{kpi.name}**：`{kpi.value}` {kpi.unit or ''}")
            lines.append("")

        # 4. 图表表达说明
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

        # 5. 固化指标口径说明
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
        cur_hour = now_dt.hour
        start_h = max(8, min(21, cur_hour))
        end_h = min(23, start_h + 2)
        start_time = time_cls(start_h, 0)
        end_time = time_cls(end_h, 0)

        # 尝试从消息中抽取具体时间，例如 19:00 或 19:00-21:00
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

        # 确定场馆 ID 与名称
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

        time_slot_desc = f"{target_date.isoformat()} {start_time.strftime('%H:%M')} - {end_time.strftime('%H:%M')}"
        lines: list[str] = [
            "## 🏸 场地实时空闲与占用情况\n",
            f"- **查询场馆**：`{venue_name or f'{target_venue_id}号场馆'}`",
            f"- **查询时段**：`{time_slot_desc}`\n",
        ]

        if free_courts:
            lines.append(f"### 🟢 当前空闲场地（共 {free_count} 块，随时可订）")
            for c in free_courts:
                c_name = c.court_name or f"{c.court_id}号场地"
                price_str = f"¥{c.price_per_hour:.2f}/时" if c.price_per_hour is not None else "标准计费"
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

        lines.append("> 💡 **预订指引**：如需预订上述空闲场地，可前往【场地预订】功能，或在顶部切换至【智能预订助手】直接通过自然语言完成核价与建单。")

        return "\n".join(lines), []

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
from datetime import date, timedelta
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
        "chitchat",
        "out_of_scope",
    ] = Field(
        default="overview",
        description="用户意图分类：overview(总览), booking_trend(预约趋势), court_heatmap(利用率热力图), finance_trend(财务趋势), revenue_breakdown(收入构成), venue_comparison(场馆对比), chitchat(问候/自我介绍/模型功能问答), out_of_scope(无关问题)",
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
        "- chitchat: 问候招呼（如“你好”、“在吗”）、自我介绍询问（如“你是什么模型”、“你是谁”、“你能干什么”）、身份确认\n"
        "- out_of_scope: 完全无关的提问（如“天气怎么样”、“帮我写一段代码”等）\n\n"
        "当 intent 为 chitchat 或 out_of_scope 时，请在 chitchat_response 字段中生成一段亲切专业的自然语言回复，"
        "自我介绍为“羽毛球场馆经营分析助手”，并告知用户您可以提供经营总览、预约趋势、利用率热力图、财务收支及场馆对比分析。"
    )


class AnalyticsAgent:
    """经营分析 Agent。"""

    def __init__(
        self,
        analytics_tool: AnalyticsTool,
        model: ChatModel | None = None,
        checkpoint_store: AgentCheckpointStore | None = None,
    ) -> None:
        self._analytics_tool = analytics_tool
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
                state = await self._checkpoint_store.get(session.thread_id)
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
                await self._checkpoint_store.put(session.thread_id, {"turn": turn})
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
                elif intent == "court_heatmap":
                    res = await self._analytics_tool.get_court_heatmap(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                elif intent == "finance_trend":
                    res = await self._analytics_tool.get_finance_trend(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                elif intent == "revenue_breakdown":
                    res = await self._analytics_tool.get_revenue_breakdown(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date, venue_id=venue_id,
                    )
                elif intent == "venue_comparison":
                    res = await self._analytics_tool.get_venue_comparison(
                        context_token=ctx_token, trace_id=trace_id,
                        start_date=start_date, end_date=end_date,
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
                await self._checkpoint_store.delete(thread_id)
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

        # Intent detection
        if any(k in msg for k in ["对比", "比较", "横向", "各场馆"]):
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

        chitchat_response = None
        if intent in ("chitchat", "out_of_scope"):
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
            for i, chart in enumerate(result.charts):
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

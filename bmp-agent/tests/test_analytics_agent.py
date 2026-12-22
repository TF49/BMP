import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.agents.analytics.analytics_agent import AnalyticsAgent
from app.agents.base import AgentType
from app.memory.session import Session
from app.tools.analytics import (
    AnalyticsChart,
    AnalyticsMeta,
    AnalyticsPeriod,
    AnalyticsResult,
    AnalyticsScope,
    AnalyticsTool,
)
from app.tools.base import ToolError, ToolPermissionError


@pytest.fixture
def session_fixture() -> Session:
    created_at = datetime.now(UTC)
    return Session(
        conversation_id="conv-analytics-1",
        user_id="user-123",
        agent_type=AgentType.ANALYTICS,
        thread_id="thread-analytics-123",
        created_at=created_at,
        expires_at=created_at + timedelta(hours=1),
    )


@pytest.fixture
def mock_analytics_tool() -> AnalyticsTool:
    tool = AsyncMock(spec=AnalyticsTool)
    fake_result = AnalyticsResult(
        meta=AnalyticsMeta(
            period=AnalyticsPeriod(
                startDate="2026-07-16",
                endDate="2026-07-22",
                granularity="DAY",
                description="2026-07-16 至 2026-07-22",
            ),
            scope=AnalyticsScope(
                level="ALL",
                venueId=None,
                venueName="全部场馆",
                description="全部场馆",
            ),
            metrics=[],
        ),
        kpis=[],
        charts=[
            AnalyticsChart(
                chartType="bar",
                title="测试图表",
                categories=["2026-07-16", "2026-07-17"],
                series=[],
                empty=False,
            )
        ],
    )
    tool.get_overview.return_value = fake_result
    tool.get_booking_trend.return_value = fake_result
    tool.get_court_heatmap.return_value = fake_result
    tool.get_finance_trend.return_value = fake_result
    tool.get_revenue_breakdown.return_value = fake_result
    tool.get_venue_comparison.return_value = fake_result
    return tool


@pytest.mark.asyncio
async def test_analytics_agent_overview_intent(
    mock_analytics_tool: AsyncMock, session_fixture: Session
) -> None:
    agent = AnalyticsAgent(analytics_tool=mock_analytics_tool)
    result = await agent.process(session_fixture, "查看全馆经营总览", context_token="ctx-token-1")

    assert result.type == "analytics"
    assert "经营总览" in result.response
    assert len(result.actions) == 1
    assert result.actions[0]["type"] == "render_chart"
    mock_analytics_tool.get_overview.assert_called_once()


@pytest.mark.asyncio
async def test_analytics_agent_intents(
    mock_analytics_tool: AsyncMock, session_fixture: Session
) -> None:
    agent = AnalyticsAgent(analytics_tool=mock_analytics_tool)

    # booking trend
    res_trend = await agent.process(session_fixture, "查看最近7天预约量趋势图", context_token="ctx")
    assert "预约趋势" in res_trend.response
    mock_analytics_tool.get_booking_trend.assert_called_once()

    # court heatmap
    res_heat = await agent.process(session_fixture, "查看场地利用率热力图", context_token="ctx")
    assert "热力图" in res_heat.response
    mock_analytics_tool.get_court_heatmap.assert_called_once()

    # finance trend
    res_fin = await agent.process(session_fixture, "查看财务收支走势", context_token="ctx")
    assert "财务" in res_fin.response
    mock_analytics_tool.get_finance_trend.assert_called_once()

    # revenue breakdown
    res_rev = await agent.process(session_fixture, "显示收入构成与业务占比", context_token="ctx")
    assert "收入构成" in res_rev.response
    mock_analytics_tool.get_revenue_breakdown.assert_called_once()

    # venue comparison
    res_comp = await agent.process(session_fixture, "横向对比各个场馆经营数据", context_token="ctx")
    assert "多场馆" in res_comp.response
    mock_analytics_tool.get_venue_comparison.assert_called_once()


@pytest.mark.asyncio
async def test_analytics_agent_permission_denied_handling(
    mock_analytics_tool: AsyncMock, session_fixture: Session
) -> None:
    mock_analytics_tool.get_overview.side_effect = ToolPermissionError("权限不足")
    agent = AnalyticsAgent(analytics_tool=mock_analytics_tool)

    result = await agent.process(session_fixture, "查看经营总览", context_token="ctx-user-token")

    assert "访问拒绝" in result.response
    assert "权限不足" in result.response
    assert result.actions == []


@pytest.mark.asyncio
async def test_analytics_agent_generic_tool_error(
    mock_analytics_tool: AsyncMock, session_fixture: Session
) -> None:
    mock_analytics_tool.get_overview.side_effect = ToolError("服务不可用")
    agent = AnalyticsAgent(analytics_tool=mock_analytics_tool)

    result = await agent.process(session_fixture, "查看经营总览", context_token="ctx-token")
    assert "查询失败" in result.response


@pytest.mark.asyncio
async def test_analytics_agent_chitchat_handling(
    mock_analytics_tool: AsyncMock, session_fixture: Session
) -> None:
    agent = AnalyticsAgent(analytics_tool=mock_analytics_tool)

    # 1. 询问模型/问候
    res_greet = await agent.process(session_fixture, "你好，你是什么模型", context_token="ctx")
    assert res_greet.type == "text"
    assert "羽毛球场馆经营分析助手" in res_greet.response
    assert mock_analytics_tool.get_overview.call_count == 0

    # 2. 无关问题
    res_other = await agent.process(session_fixture, "今天天气怎么样", context_token="ctx")
    assert res_other.type == "text"
    assert "羽毛球场馆经营分析助手" in res_other.response
    assert mock_analytics_tool.get_overview.call_count == 0


@pytest.mark.asyncio
async def test_analytics_agent_with_llm_model(
    mock_analytics_tool: AsyncMock, session_fixture: Session
) -> None:
    from app.agents.analytics.analytics_agent import AnalyticsIntentResult
    from app.llm.base import ChatModel

    mock_llm = AsyncMock(spec=ChatModel)
    mock_llm.generate_structured.return_value = AnalyticsIntentResult(
        intent="chitchat",
        chitchat_response="您好！我是AI经营分析助手，可以为您解答场馆经营指标。",
    )

    agent = AnalyticsAgent(analytics_tool=mock_analytics_tool, model=mock_llm)

    res = await agent.process(session_fixture, "Hi，你能做什么", context_token="ctx")
    assert res.type == "text"
    assert "AI经营分析助手" in res.response
    mock_llm.generate_structured.assert_called_once()
    mock_analytics_tool.get_overview.assert_not_called()


@pytest.mark.asyncio
async def test_analytics_agent_court_availability_intent(
    mock_analytics_tool: AsyncMock, session_fixture: Session
) -> None:
    from decimal import Decimal

    from app.tools.court import CourtAvailability, CourtTool
    from app.tools.venue import VenueSummary, VenueTool

    mock_court_tool = AsyncMock(spec=CourtTool)
    mock_court_tool.query_availability.return_value = [
        CourtAvailability(
            court_id=1,
            court_code="C01",
            court_name="1号场地",
            venue_id=1,
            billing_type="STANDARD",
            price_per_hour=Decimal("50.00"),
            available=True,
            date="2026-10-11",
            start_time="19:00",
            end_time="21:00",
        ),
        CourtAvailability(
            court_id=2,
            court_code="C02",
            court_name="2号场地",
            venue_id=1,
            billing_type="STANDARD",
            price_per_hour=Decimal("50.00"),
            available=False,
            date="2026-10-11",
            start_time="19:00",
            end_time="21:00",
        ),
    ]

    mock_venue_tool = AsyncMock(spec=VenueTool)
    mock_venue_tool.list_venues.return_value = [
        VenueSummary(
            venue_id=1,
            venue_name="羽毛球中心1号馆",
            status=1,
        )
    ]

    agent = AnalyticsAgent(
        analytics_tool=mock_analytics_tool,
        court_tool=mock_court_tool,
        venue_tool=mock_venue_tool,
    )

    res = await agent.process(session_fixture, "帮我查一下当前哪些场地是空闲的", context_token="ctx")
    assert "场地实时空闲与占用情况" in res.response
    assert "1号场地" in res.response
    assert "空闲" in res.response
    assert "query_availability" in res.metadata.tool_calls
    mock_court_tool.query_availability.assert_called_once()


def test_evals_jsonl_validity() -> None:
    cases_path = Path(__file__).parent.parent / "evals" / "analytics" / "analytics_cases.jsonl"
    assert cases_path.exists()

    with open(cases_path, encoding="utf-8") as f:
        lines = [line.strip() for line in f if line.strip()]

    assert len(lines) >= 30, f"Expected at least 30 evaluation cases, got {len(lines)}"

    for line in lines:
        case = json.loads(line)
        assert "id" in case
        assert "category" in case
        assert "input" in case
        assert "expected_tool" in case
        assert "user_role" in case

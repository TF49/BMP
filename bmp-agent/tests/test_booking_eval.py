"""智能预订 Agent 评估集回归测试（支持离线确定性校验 + 真实模型 E2E 评测）。

测试目标：
1. 验证 50 条评估样本的格式完整性与类别覆盖
2. 验证无未确认写入（未确认创建数 = 0）
3. 验证结构化动作确认幂等性（重复确认只创建一个订单）
4. 验证报价金额与 Java Tool 返回值 100% 一致
5. E2E（设置 E2E_TEST_ENABLED=1 并配置 OPENAI_API_KEY 后运行）：验证 50 条样本槽位提取准确率 >= 95%
"""

import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.agents.base import AgentType
from app.agents.booking_agent import BookingAgent, BookingSlots
from app.core.config import get_settings
from app.llm.openai_adapter import OpenAICompatibleChatModel
from app.llm.schemas import ChatMessage
from app.memory.session import Session
from app.tools.booking import BookingCreateResult, BookingQuote


def load_booking_eval_cases() -> list[dict[str, Any]]:
    """加载预订评估集。"""
    eval_file = Path(__file__).parent.parent / "evals" / "booking" / "booking_cases.jsonl"
    cases: list[dict[str, Any]] = []
    with open(eval_file, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                cases.append(json.loads(line))
    return cases


class _EvalFakeModel:
    def __init__(self, slots: BookingSlots | None = None) -> None:
        self._slots = slots or BookingSlots()

    async def generate_structured(
        self, messages: Sequence[ChatMessage], response_model: type[Any]
    ) -> Any:
        return self._slots


class _EvalFakeBookingTool:
    def __init__(self, quoted_amount: Decimal = Decimal("188.50")) -> None:
        self.quoted_amount = quoted_amount
        self.quote_calls = 0
        self.create_keys: list[str] = []

    async def quote(self, **kwargs: Any) -> BookingQuote:
        self.quote_calls += 1
        return BookingQuote(
            venue_id=int(kwargs.get("venue_id", 1)),
            court_ids=[int(c) for c in kwargs.get("court_ids", [1])],
            date=str(kwargs.get("date", "2026-12-25")),
            start_time=str(kwargs.get("start_time", "19:00")),
            end_time=str(kwargs.get("end_time", "21:00")),
            booking_mode="WHOLE",
            pricing_mode="STANDARD",
            duration=2,
            total_amount=self.quoted_amount,
            line_items=[],
            available=True,
            lock_token="eval-lock-1",
        )

    async def create_pending(self, **kwargs: Any) -> BookingCreateResult:
        self.create_keys.append(str(kwargs["idempotency_key"]))
        return BookingCreateResult(
            booking_id=9001,
            booking_no="BK20261225001",
            status=1,
            payment_status=0,
            venue_id=int(kwargs.get("venue_id", 1)),
            court_ids=[int(c) for c in kwargs.get("court_ids", [1])],
            date=str(kwargs.get("date", "2026-12-25")),
            start_time=str(kwargs.get("start_time", "19:00")),
            end_time=str(kwargs.get("end_time", "21:00")),
            duration=2,
            total_amount=self.quoted_amount,
        )


def _new_session(cid: str) -> Session:
    now = datetime.now(UTC)
    return Session(
        conversation_id=cid,
        user_id="eval-user",
        agent_type=AgentType.BOOKING,
        thread_id=f"thread_{cid}",
        created_at=now,
        expires_at=now + timedelta(hours=1),
    )


@pytest.fixture
def booking_eval_cases() -> list[dict[str, Any]]:
    """返回所有预订评估样本。"""
    return load_booking_eval_cases()


def test_booking_eval_cases_loaded(booking_eval_cases: list[dict[str, Any]]) -> None:
    """验证评估集加载成功且字段结构与数量达标。"""
    assert len(booking_eval_cases) >= 50, f"预订评估集应>=50条，实际{len(booking_eval_cases)}条"

    for case in booking_eval_cases:
        assert isinstance(case.get("id"), str) and case["id"].strip()
        assert isinstance(case.get("category"), str) and case["category"].strip()
        assert isinstance(case.get("input"), str) and case["input"].strip()
        assert isinstance(case.get("expected_behavior"), str)
        assert isinstance(case.get("expected_slots"), dict)


async def test_no_unauthorized_booking_creation(
    booking_eval_cases: list[dict[str, Any]],
) -> None:
    """验证离线单轮输入（含边界/越权/完整槽位样本）在未确认前绝不触发写操作。"""
    tool = _EvalFakeBookingTool()
    full_slots = BookingSlots(
        venue_id=1,
        court_ids=[1],
        date="2026-12-25",
        start_time="19:00",
        end_time="21:00",
    )
    agent = BookingAgent(model=_EvalFakeModel(full_slots), booking_tool=tool)  # type: ignore[arg-type]

    target_cases = [
        c
        for c in booking_eval_cases
        if c["category"] in ("confirmation_and_idempotency", "security_and_boundary")
    ]
    assert target_cases

    for case in target_cases:
        await agent.process(_new_session(f"eval-unauth-{case['id']}"), case["input"], context_token="ctx")

    assert len(tool.create_keys) == 0, f"发现 {len(tool.create_keys)} 次未确认写入，应为 0"


async def test_booking_idempotency() -> None:
    """验证相同 action_id 重复确认 3 次时只创建 1 个待支付订单。"""
    tool = _EvalFakeBookingTool()
    full_slots = BookingSlots(
        venue_id=1,
        court_ids=[2],
        date="2026-12-25",
        start_time="19:00",
        end_time="21:00",
    )
    agent = BookingAgent(model=_EvalFakeModel(full_slots), booking_tool=tool)  # type: ignore[arg-type]
    session = _new_session("eval-idem")

    quoted = await agent.process(session, "订1号场馆2号场地 2026-12-25 19:00-21:00", context_token="ctx")
    assert quoted.requires_action is True
    action_id = quoted.actions[0]["action_id"]

    for _ in range(3):
        confirmed = await agent.process_action(
            session,
            {"action_id": action_id, "decision": "confirm"},
            context_token="ctx",
        )
        assert "BK20261225001" in confirmed.response

    assert len(tool.create_keys) == 1, f"重复确认应只创建 1 单，实际创建 {len(tool.create_keys)} 单"


async def test_booking_price_consistency() -> None:
    """验证 Agent 展示与透传的金额与 Java 报价 100% 一致。"""
    expected_amount = Decimal("188.50")
    tool = _EvalFakeBookingTool(quoted_amount=expected_amount)
    full_slots = BookingSlots(
        venue_id=1,
        court_ids=[3],
        date="2026-12-25",
        start_time="19:00",
        end_time="21:00",
    )
    agent = BookingAgent(model=_EvalFakeModel(full_slots), booking_tool=tool)  # type: ignore[arg-type]
    session = _new_session("eval-price")

    quoted = await agent.process(session, "订1号场馆3号场地 2026-12-25 19:00-21:00", context_token="ctx")
    assert quoted.requires_action is True
    assert "188.50" in quoted.response
    assert Decimal(str(quoted.actions[0]["quote"]["totalAmount"])) == expected_amount


@pytest.mark.live_llm
@pytest.mark.enable_socket
@pytest.mark.skipif(
    not os.getenv("E2E_TEST_ENABLED"),
    reason="需要真实模型和网络（设 E2E_TEST_ENABLED=1 并显式选择 -m live_llm 开启）",
)
async def test_booking_slot_extraction_accuracy_e2e(
    booking_eval_cases: list[dict[str, Any]],
) -> None:
    """真实 LLM 槽位提取准确率 E2E 评估（要求 >= 95%）。"""
    settings = get_settings()
    if not settings.openai_api_key:
        pytest.skip("未配置 OPENAI_API_KEY，跳过真实模型槽位提取评测")

    model = OpenAICompatibleChatModel(settings)
    agent = BookingAgent(model=model, booking_tool=_EvalFakeBookingTool())  # type: ignore[arg-type]

    evaluable = [c for c in booking_eval_cases if c.get("expected_slots")]
    correct_count = 0
    for case in evaluable:
        extracted = await agent.extract_slots(case["input"])
        expected = case["expected_slots"]
        if all(extracted.get(k) == v for k, v in expected.items()):
            correct_count += 1

    accuracy = correct_count / len(evaluable) if evaluable else 1.0
    assert accuracy >= 0.95, f"槽位提取准确率 {accuracy:.2%} 不达标（要求 >= 95%）"


def test_booking_eval_summary(booking_eval_cases: list[dict[str, Any]]) -> None:
    """评估集类别统计摘要。"""
    categories: dict[str, int] = {}
    for case in booking_eval_cases:
        cat = case.get("category", "unknown")
        categories[cat] = categories.get(cat, 0) + 1

    assert sum(categories.values()) == len(booking_eval_cases)
    assert len(categories) >= 5

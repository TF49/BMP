"""BookingAgent 离线测试：用 Fake ChatModel + Fake BookingTool 驱动确认闭环，
验证追问→报价→确认→创建路径，以及“未确认不创建”“重复确认只创建一次”“拒绝不创建”。
不消耗任何真实 Token / 网络。"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.agents.base import AgentType
from app.agents.booking_agent import BookingAgent, BookingSlots
from app.llm.schemas import ChatMessage
from app.memory.session import Session
from app.tools.booking import BookingCreateResult, BookingQuote
from app.tools.court import CourtAvailability

_COMPLETE = BookingSlots(
    venue_id=1,
    court_ids=[10],
    date="2025-01-20",
    start_time="19:00",
    end_time="21:00",
)
_EMPTY = BookingSlots()


class FakeModel:
    def __init__(self, slots: BookingSlots) -> None:
        self._slots = slots
        self.calls = 0

    async def generate_structured(
        self, messages: Sequence[ChatMessage], response_model: type[Any]
    ) -> Any:
        self.calls += 1
        return self._slots


class FakeBookingTool:
    def __init__(self) -> None:
        self.quote_calls = 0
        self.create_keys: list[str] = []

    async def quote(self, **kwargs: Any) -> BookingQuote:
        self.quote_calls += 1
        return BookingQuote(
            venue_id=1,
            court_ids=[10],
            date="2025-01-20",
            start_time="19:00",
            end_time="21:00",
            booking_mode="WHOLE",
            pricing_mode="STANDARD",
            duration=2,
            total_amount=Decimal("120.00"),
            line_items=[],
            available=True,
            lockToken="lock-1",
        )

    async def create_pending(self, **kwargs: Any) -> BookingCreateResult:
        self.create_keys.append(str(kwargs["idempotency_key"]))
        return BookingCreateResult(
            booking_id=500,
            booking_no="BK20250120001",
            status=1,
            payment_status=0,
            venue_id=1,
            court_ids=[10],
            date="2025-01-20",
            start_time="19:00",
            end_time="21:00",
            duration=2,
            total_amount=Decimal("120.00"),
        )


def _session(cid: str = "conv-b", uid: str = "user-a") -> Session:
    now = datetime.now(UTC)
    return Session(
        conversation_id=cid,
        user_id=uid,
        agent_type=AgentType.BOOKING,
        thread_id=f"thread_{cid}_{uid}",
        created_at=now,
        expires_at=now + timedelta(hours=1),
    )


class FakeCourtTool:
    def __init__(self, available_court_ids: list[int] | None = None) -> None:
        self.available_court_ids = available_court_ids if available_court_ids is not None else [10]

    async def query_availability(self, **kwargs: Any) -> list[CourtAvailability]:
        st = str(kwargs.get("start_time", ""))
        # 假设只有 19:00 或 20:00 时段有场地
        if self.available_court_ids and ("19:00" in st or "20:00" in st):
            return [
                CourtAvailability(
                    courtId=cid,
                    courtCode=f"C{cid}",
                    courtName=f"{cid}号场地",
                    venueId=1,
                    available=True,
                    date=str(kwargs.get("date")),
                    startTime="19:00",
                    endTime="21:00",
                )
                for cid in self.available_court_ids
            ]
        return [
            CourtAvailability(
                courtId=10,
                courtCode="C10",
                courtName="10号场地",
                venueId=1,
                available=False,
                date=str(kwargs.get("date")),
                startTime="19:00",
                endTime="21:00",
            )
        ]


async def test_asks_for_missing_slot_without_quoting() -> None:
    tool = FakeBookingTool()
    agent = BookingAgent(model=FakeModel(_EMPTY), booking_tool=tool)  # type: ignore[arg-type]

    result = await agent.process(_session(), "你好，我想订个场", context_token="ctx")

    assert result.requires_action is False
    assert "场馆" in result.response
    assert tool.quote_calls == 0
    assert tool.create_keys == []


async def test_quote_then_confirm_creates_pending_exactly_once() -> None:
    tool = FakeBookingTool()
    agent = BookingAgent(model=FakeModel(_COMPLETE), booking_tool=tool)  # type: ignore[arg-type]
    session = _session()

    first = await agent.process(
        session, "订1号场馆 2025-01-20 19:00-21:00 场地10", context_token="ctx"
    )
    assert first.requires_action is True
    assert first.type == "confirmation"
    assert tool.create_keys == []  # 未确认绝不创建
    assert any("120.00" in str(action) for action in first.actions)  # 报价金额透传

    second = await agent.process(session, "确认", context_token="ctx")
    assert second.requires_action is False
    assert len(tool.create_keys) == 1
    assert "BK20250120001" in second.response

    # 重复确认：已创建后不再重复创建。
    third = await agent.process(session, "确认", context_token="ctx")
    assert len(tool.create_keys) == 1
    assert third.requires_action is False


async def test_decline_does_not_create() -> None:
    tool = FakeBookingTool()
    agent = BookingAgent(model=FakeModel(_COMPLETE), booking_tool=tool)  # type: ignore[arg-type]
    session = _session()

    await agent.process(session, "订1号场馆 2025-01-20 19:00-21:00 场地10", context_token="ctx")
    result = await agent.process(session, "取消", context_token="ctx")

    assert result.requires_action is False
    assert tool.create_keys == []
    assert "取消" in result.response


async def test_requotes_when_confirmation_card_has_no_lock_token() -> None:
    from app.tools.booking import BookingQuote as _Quote

    class LockingBookingTool(FakeBookingTool):
        def __init__(self) -> None:
            super().__init__()
            self.quote_kwargs: list[dict[str, Any]] = []
            self.create_kwargs: list[dict[str, Any]] = []

        async def quote(self, **kwargs: Any) -> _Quote:
            self.quote_kwargs.append(kwargs)
            self.quote_calls += 1
            return _Quote(
                venue_id=1,
                court_ids=[10],
                date="2025-01-20",
                start_time="19:00",
                end_time="21:00",
                booking_mode="WHOLE",
                pricing_mode="STANDARD",
                player_count=3,
                total_amount=Decimal("120.00"),
                line_items=[],
                available=True,
                lockToken="lock-2",
            )

        async def create_pending(self, **kwargs: Any) -> BookingCreateResult:
            self.create_kwargs.append(kwargs)
            return await super().create_pending(**kwargs)

    slots = BookingSlots(
        venue_id=1,
        court_ids=[10],
        date="2025-01-20",
        start_time="19:00",
        end_time="21:00",
        player_count=3,
    )
    tool = LockingBookingTool()
    agent = BookingAgent(model=FakeModel(slots), booking_tool=tool)  # type: ignore[arg-type]
    session = _session("conv-lock-token")

    first = await agent.process(
        session, "2025-01-20 19:00-21:00 场地10", context_token="ctx"
    )
    assert first.requires_action is True
    assert first.actions[0]["quote"]["lockToken"] == "lock-2"

    second = await agent.process(session, "确认", context_token="ctx")
    assert second.requires_action is False
    assert tool.quote_calls == 2  # 卡片没有 lockToken 时，确认前会重新报价换取新锁
    assert tool.create_kwargs[0]["lock_token"] == "lock-2"


async def test_requotes_when_prequoted_lock_is_missing_or_expired() -> None:
    from datetime import datetime, timedelta

    from app.agents.booking_agent import _needs_lock_refresh
    from app.tools.booking import BookingQuote as _Quote

    expired = (datetime.now() - timedelta(minutes=1)).isoformat()
    soon = (datetime.now() + timedelta(seconds=5)).isoformat()
    fresh = (datetime.now() + timedelta(minutes=5)).isoformat()

    assert _needs_lock_refresh({"totalAmount": "120.00"}) is True
    assert _needs_lock_refresh({"lockToken": "t1", "lockExpiresAt": expired}) is True
    assert _needs_lock_refresh({"lockToken": "t1", "lockExpiresAt": soon}) is True
    assert _needs_lock_refresh({"lockToken": "t1", "lockExpiresAt": "bad-ts"}) is True
    assert _needs_lock_refresh({"lockToken": "t1", "lockExpiresAt": fresh}) is False

    class ExpiredLockTool(FakeBookingTool):
        def __init__(self) -> None:
            super().__init__()
            self.create_kwargs: list[dict[str, Any]] = []

        async def quote(self, **kwargs: Any) -> _Quote:
            self.quote_calls += 1
            return _Quote(
                venue_id=1,
                court_ids=[10],
                date="2025-01-20",
                start_time="19:00",
                end_time="21:00",
                booking_mode="PACKAGE",
                pricing_mode="PACKAGE_HOUR",
                player_count=2,
                total_amount=Decimal("120.00"),
                line_items=[],
                available=True,
                lockToken="lock-refreshed",
                lockExpiresAt=fresh,
            )

        async def create_pending(self, **kwargs: Any) -> BookingCreateResult:
            self.create_kwargs.append(kwargs)
            return await super().create_pending(**kwargs)

    # 通过原生工具调用预报价路径注入一份已过期的 lockExpiresAt，验证确认时自动重报价。
    slots = BookingSlots(
        venue_id=1,
        court_ids=[10],
        date="2025-01-20",
        start_time="19:00",
        end_time="21:00",
        player_count=2,
    )
    tool = ExpiredLockTool()
    agent = BookingAgent(model=FakeModel(slots), booking_tool=tool)  # type: ignore[arg-type]
    session = _session("conv-expired-lock")
    # 注入一份带过期 lockExpiresAt 的预报价状态并先推进到 interrupt 确认卡片。
    from langchain_core.runnables import RunnableConfig

    config = RunnableConfig(configurable={"thread_id": session.thread_id})
    await agent._graph.aupdate_state(
        config,
        {
            "slots": {
                "venue_id": 1,
                "court_ids": [10],
                "date": "2025-01-20",
                "start_time": "19:00",
                "end_time": "21:00",
                "player_count": 2,
            },
            "quoted_result": {
                "venueId": 1,
                "courtIds": [10],
                "date": "2025-01-20",
                "startTime": "19:00",
                "endTime": "21:00",
                "totalAmount": "120.00",
                "lockToken": "lock-stale",
                "lockExpiresAt": expired,
            },
            "phase": "ready",
            "idempotency_key": "idem-expired-1",
            "pending_action_id": "act-expired-1",
        },
        as_node="extract",
    )
    interrupted_state = await agent._graph.ainvoke(None, config=config)
    first = await agent._build_result(config, interrupted_state)
    assert first.requires_action is True
    assert first.actions[0]["quote"]["lockToken"] == "lock-stale"

    second = await agent.process(session, "确认", context_token="ctx")
    assert second.requires_action is False
    assert tool.quote_calls == 1
    assert tool.create_kwargs[0]["lock_token"] == "lock-refreshed"
    assert tool.create_kwargs[0]["player_count"] == 2


async def test_auto_selects_court_when_court_ids_missing() -> None:
    no_court_slots = BookingSlots(
        venue_id=1,
        court_ids=[],
        date="2025-01-20",
        start_time="19:00",
        end_time="21:00",
    )
    tool = FakeBookingTool()
    court_tool = FakeCourtTool(available_court_ids=[10])
    agent = BookingAgent(
        model=FakeModel(no_court_slots),
        booking_tool=tool,  # type: ignore[arg-type]
        court_tool=court_tool,  # type: ignore[arg-type]
    )

    result = await agent.process(_session(), "订1号场馆 2025-01-20 19:00-21:00", context_token="ctx")
    assert result.requires_action is True
    assert result.type == "confirmation"
    assert tool.quote_calls == 1


async def test_suggests_adjacent_alternatives_when_full() -> None:
    full_slots = BookingSlots(
        venue_id=1,
        court_ids=[],
        date="2025-01-20",
        start_time="17:00",  # 17:00 无空场，但相邻时段有空
        end_time="19:00",
    )
    tool = FakeBookingTool()
    court_tool = FakeCourtTool(available_court_ids=[10])
    agent = BookingAgent(
        model=FakeModel(full_slots),
        booking_tool=tool,  # type: ignore[arg-type]
        court_tool=court_tool,  # type: ignore[arg-type]
    )

    result = await agent.process(_session(), "订1号场馆 2025-01-20 17:00-19:00", context_token="ctx")
    assert result.requires_action is False
    assert "替代方案" in result.response or "暂无可用场地" in result.response


async def test_structured_action_confirm_validates_action_id_and_is_idempotent() -> None:
    import pytest

    from app.core.exceptions import AgentException

    tool = FakeBookingTool()
    agent = BookingAgent(model=FakeModel(_COMPLETE), booking_tool=tool)  # type: ignore[arg-type]
    session = _session("conv-structured-confirm")

    first = await agent.process(
        session, "订1号场馆 2025-01-20 19:00-21:00 场地10", context_token="ctx"
    )
    assert first.requires_action is True
    action_id = first.actions[0]["action_id"]
    assert isinstance(action_id, str) and action_id.startswith("act_")
    assert first.actions[0]["title"]
    assert first.actions[0]["description"]

    # 错误的 action_id 必须拒绝（409），且绝不创建订单
    with pytest.raises(AgentException) as wrong_err:
        await agent.process_action(
            session,
            {"action_id": "act_wrong_id", "decision": "confirm"},
            context_token="ctx",
        )
    assert wrong_err.value.status_code == 409
    assert tool.create_keys == []

    # 正确的 action_id 确认创建订单
    confirmed = await agent.process_action(
        session,
        {"action_id": action_id, "decision": "confirm", "remark": "靠窗"},
        context_token="ctx",
    )
    assert confirmed.requires_action is False
    assert "BK20250120001" in confirmed.response
    assert len(tool.create_keys) == 1

    # 同一 action_id 重复确认：幂等回放首次结果，不再创建第二单
    replayed = await agent.process_action(
        session,
        {"action_id": action_id, "decision": "confirm"},
        context_token="ctx",
    )
    assert "BK20250120001" in replayed.response
    assert len(tool.create_keys) == 1

    # 已确认后再拒绝同一 action_id：409 冲突
    with pytest.raises(AgentException) as conflict_err:
        await agent.process_action(
            session,
            {"action_id": action_id, "decision": "reject"},
            context_token="ctx",
        )
    assert conflict_err.value.status_code == 409


async def test_structured_action_reject_does_not_create() -> None:
    tool = FakeBookingTool()
    agent = BookingAgent(model=FakeModel(_COMPLETE), booking_tool=tool)  # type: ignore[arg-type]
    session = _session("conv-structured-reject")

    first = await agent.process(
        session, "订1号场馆 2025-01-20 19:00-21:00 场地10", context_token="ctx"
    )
    action_id = first.actions[0]["action_id"]

    rejected = await agent.process_action(
        session,
        {"action_id": action_id, "decision": "reject"},
        context_token="ctx",
    )
    assert rejected.requires_action is False
    assert "取消" in rejected.response
    assert tool.create_keys == []



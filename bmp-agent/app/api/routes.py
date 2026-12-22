import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse

from app.agents.base import Agent, AgentResult
from app.api.schemas import ApiResponse, HealthData, ProcessRequest
from app.core.exceptions import AgentException
from app.core.health import HealthService
from app.core.ratelimit import InMemoryRateLimiter
from app.core.replay import ReplayGuard
from app.core.security import AgentContextVerifier, VerifiedAgentContext
from app.memory.session import Session, SessionStore
from app.observability.tracing import get_trace_id

logger = logging.getLogger("bmp_agent.routes")
router = APIRouter()



# ─────────────────────────────────────────────────────────────────────────────
# 公共鉴权 / 限流辅助
# ─────────────────────────────────────────────────────────────────────────────

async def _verify_and_rate_limit(
    request: Request,
    context_token: str | None,
    *,
    scope: str,
    operation: str,
) -> VerifiedAgentContext:
    """执行短期签名上下文验签、防重放声明与分层限流。"""
    verifier: AgentContextVerifier = request.app.state.context_verifier
    limiter: InMemoryRateLimiter = request.app.state.rate_limiter
    replay_guard: ReplayGuard = request.app.state.replay_guard
    trace_id = get_trace_id()

    context = verifier.verify(context_token, trace_id)
    claimed = await replay_guard.claim(
        nonce=context.nonce,
        expires_at_ms=context.expires_at,
        scope=scope,
    )
    if not claimed:
        raise AgentException(status_code=401, message="agent context token has already been used")

    client_ip = request.client.host if request.client is not None else "unknown"
    rate_limit_keys = (
        f"ip:{client_ip}",
        f"user:{context.user_id}",
        f"route:{request.method}:{request.url.path}",
        f"operation:{operation}",
    )
    for key in rate_limit_keys:
        if hasattr(limiter, "atry_acquire"):
            decision = await limiter.atry_acquire(key)
        else:
            decision = limiter.try_acquire(key)
        if not decision.allowed:
            raise AgentException(
                status_code=429,
                message="rate limit exceeded",
                data={"retry_after_seconds": decision.retry_after_seconds, "retryable": True},
            )
    return context


async def _authorize_and_prepare(
    request: Request,
    payload: ProcessRequest,
    context_token: str | None,
) -> tuple[Any, Session]:
    """执行鉴权、重放防护、限流，返回 (agent, session)。
    若校验失败则抛出 AgentException。
    """
    store: SessionStore = request.app.state.session_store
    agent: Agent = _resolve_agent(request, payload.agent_type)
    context = await _verify_and_rate_limit(
        request,
        context_token,
        scope="process",
        operation="agent-process",
    )
    session = await store.get_or_create(payload.conversation_id, context, payload.agent_type)
    return agent, session


# ─────────────────────────────────────────────────────────────────────────────
# 路由
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/health", response_model=ApiResponse[HealthData])
async def health(request: Request) -> ApiResponse[HealthData]:
    health_service: HealthService = request.app.state.health_service
    services = await health_service.check()
    status: Literal["healthy", "degraded"] = (
        "degraded" if "unhealthy" in services.values() else "healthy"
    )
    data = HealthData(status=status, timestamp=datetime.now(UTC), services=services)
    return ApiResponse(code=200, message="success", data=data, trace_id=get_trace_id())


@router.post("/api/v1/agent/process", response_model=ApiResponse[AgentResult])
async def process_message(
    payload: ProcessRequest,
    request: Request,
    context_token: Annotated[str | None, Header(alias="X-Agent-Context-Token")] = None,
) -> ApiResponse[AgentResult]:
    """非流式端点：等待 Agent 完整处理后返回全量 JSON。"""
    store: SessionStore = request.app.state.session_store
    agent, session = await _authorize_and_prepare(request, payload, context_token)
    trace_id = get_trace_id()

    async with store.processing_lock(session):
        if payload.action is not None:
            if not hasattr(agent, "process_action"):
                raise AgentException(status_code=409, message="当前助手不支持动作确认操作")
            result = await agent.process_action(
                session,
                payload.action.model_dump(exclude_none=True),
                message=payload.message.content,
                context_token=context_token,
            )
        else:
            result = await agent.process(
                session, payload.message.content, context_token=context_token
            )
    return ApiResponse(code=200, message="success", data=result, trace_id=trace_id)


@router.delete(
    "/api/v1/agent/conversations/{conversation_id}",
    response_model=ApiResponse[dict[str, bool]],
)
async def delete_conversation(
    conversation_id: str,
    request: Request,
    context_token: Annotated[str | None, Header(alias="X-Agent-Context-Token")] = None,
) -> ApiResponse[dict[str, bool]]:
    """删除本人会话并同步清理 Checkpoint 与内存状态。"""
    store: SessionStore = request.app.state.session_store
    context = await _verify_and_rate_limit(
        request,
        context_token,
        scope="delete",
        operation="agent-delete",
    )
    deleted = await store.delete(conversation_id, context)
    return ApiResponse(
        code=200,
        message="success",
        data={"deleted": deleted},
        trace_id=get_trace_id(),
    )


@router.post("/api/v1/agent/stream")
async def stream_message(
    payload: ProcessRequest,
    request: Request,
    context_token: Annotated[str | None, Header(alias="X-Agent-Context-Token")] = None,
) -> StreamingResponse:
    """流式端点（SSE）：Agent 分阶段推送结果，客户端可实时渲染。

    响应格式为 text/event-stream，每条事件为：
        data: {"type": "progress"|"text"|"confirmation"|"actions"|"references"|"done", ...}\\n\\n

    事件类型说明：
    - progress     : 处理进度提示（如"正在分析意图…"）
    - text         : Markdown 文本块，逐行推送
    - confirmation : 报价确认请求，含 content 和 actions；客户端应渲染确认卡片
    - actions      : 图表/动作数据 JSON 数组，在文本结束后一次性推送
    - references   : 引用数据（如已创建预约单），在 actions 之后推送
    - done         : 流结束标记，客户端收到后应关闭连接
    """
    store: SessionStore = request.app.state.session_store
    agent, session = await _authorize_and_prepare(request, payload, context_token)

    async def _event_generator() -> AsyncIterator[str]:
        """SSE 事件生成器。内部捕获所有异常并推送 error 事件，
        确保客户端不会因未预期的中断而挂起。
        客户端断开时提前退出，避免继续消耗 LLM token 和服务器资源。
        """
        try:
            if hasattr(agent, "process_stream"):
                async with store.processing_lock(session):
                    async for chunk in agent.process_stream(
                        session, payload.message.content, context_token=context_token
                    ):
                        if await request.is_disconnected():
                            logger.info("sse client disconnected, stopping stream")
                            return
                        yield chunk
            else:
                # 降级：调用普通 process，格式化为 SSE 兼容输出
                if await request.is_disconnected():
                    return
                async with store.processing_lock(session):
                    result = await agent.process(
                        session, payload.message.content, context_token=context_token
                    )
                for line in result.response.splitlines(keepends=True):
                    if line.strip():
                        if await request.is_disconnected():
                            return
                        payload_str = json.dumps(
                            {"type": "text", "content": line}, ensure_ascii=False
                        )
                        yield f"data: {payload_str}\n\n"
                if result.actions:
                    payload_str = json.dumps(
                        {"type": "actions", "actions": result.actions},
                        ensure_ascii=False,
                    )
                    yield f"data: {payload_str}\n\n"
                done_str = json.dumps(
                    {"type": "done", "response_type": result.type}, ensure_ascii=False
                )
                yield f"data: {done_str}\n\n"
        except Exception as exc:
            # 生成器内部异常：SSE headers 已发送，只能推送 error 事件通知客户端
            logger.error("sse stream error", exc_info=exc)
            err_str = json.dumps(
                {"type": "error", "message": "服务器内部错误，请稍后重试"},
                ensure_ascii=False,
            )
            yield f"data: {err_str}\n\n"
            yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"


    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",       # 关闭 Nginx 缓冲，确保实时推送
            "Connection": "keep-alive",
        },
    )


def _resolve_agent(request: Request, agent_type: str) -> Agent:
    """按 ``agent_type`` 从注册表选择 Agent；未命中时回退到 mock_agent。"""
    registry: dict[str, Agent] | None = getattr(request.app.state, "agent_registry", None)
    if registry:
        agent = registry.get(agent_type)
        if agent is not None:
            return agent
    return cast(Agent, request.app.state.mock_agent)

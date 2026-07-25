# 羽擎（BMP）三智能体服务测试文档

> 适用范围：`bmp-agent`（Python + FastAPI + LangGraph 智能体服务）
> 文档状态：对应 P2 阶段（智能预订 / 经营分析 / 场馆客服三 Agent 完成）
> 最近验证：全量套件 `90 passed, 12 skipped, 1 deselected`，总覆盖率 **83.05%**（阈值 80%）

---

## 1. 概述

### 1.1 被测系统

`bmp-agent` 是羽擎平台的智能体服务，采用 **FastAPI + LangGraph** 架构，对外仅暴露一个内部处理接口 `POST /api/v1/agent/process` 与健康检查 `GET /health`，由 Java 网关面向前端。服务内含三个专用 Agent：

| Agent | 职责 | 关键约束 |
| --- | --- | --- |
| 智能预订 Agent | 自然语言完成场地预订：结构化提取 → 空场查询 → Java 报价 → 用户确认 → 创建待支付订单 | 金额一律由 Java 计算；未确认绝不写入；`Idempotency-Key` 保证重复确认只创建一次 |
| 经营分析 Agent | 6 个只读分析 Tool（经营总览、预约趋势、场地热力图、财务趋势、收入构成、场馆对比） | 绝对禁止模型生成/执行 SQL；角色与场馆范围由 Java 强约束；输出受控 ECharts 结构 |
| 场馆客服 Agent | 基于 RAG 知识库 + 实时 Tool 的智能客服 | 强制返回来源标题/版本/更新时间；证据不足或资金争议转人工；提示词注入拦截 |

### 1.2 测试目标

1. 验证 API 契约、错误信封、Trace ID 全链路贯穿。
2. 验证安全边界：上下文验签、越权拦截、重放防护、限流、会话过期、敏感信息不外泄。
3. 验证三 Agent 的核心业务闭环与安全约束。
4. 验证与 Java 网关 Tool 的交互契约（camelCase 对齐、Header、幂等键、写操作不重试、熔断）。
5. 验证评估集（评测样本）结构合规与规模达标。
6. 维持整体行覆盖率不低于 80%。

### 1.3 测试技术栈

| 工具 | 版本 | 用途 |
| --- | --- | --- |
| pytest | 9.1.1 | 测试运行器 |
| pytest-asyncio | 1.4.0 | 异步用例（`asyncio_mode = auto`） |
| pytest-cov | 7.1.0 | 覆盖率统计（HTML + term） |
| pytest-socket | 0.7.0 | 默认阻断外部网络，仅放行 `127.0.0.1,::1` |
| httpx `MockTransport` / `ASGITransport` | 0.28.1 | 模拟 Java Tool 响应 / 进程内调用 FastAPI |
| unittest.mock `AsyncMock` | 内置 | Mock 异步 Tool 与依赖 |
| ruff / mypy | 0.15.22 / 2.3.0 | 静态检查（Lint + 类型） |

---

## 2. 测试环境与运行

### 2.1 前置条件

- Python **3.12.13**（精确锁定版本，激活虚拟环境后 `python --version` 必须一致）。
- 本地无需外部依赖：使用内存 Checkpoint / 内存限流器 / 内存会话存储。
- 默认测试全程离线，任何外部连接被 `pytest-socket` 阻断。

### 2.2 运行命令（PowerShell）

```powershell
cd bmp-agent

# 运行全量测试（含覆盖率）
.\venv\Scripts\python -m pytest
# 或使用 uv：uv run pytest

# 运行单个文件
.\venv\Scripts\python -m pytest tests/test_api.py

# 运行单条用例
.\venv\Scripts\python -m pytest tests/test_booking_agent.py::test_quote_then_confirm_creates_pending_exactly_once

# 静态检查
.\venv\Scripts\ruff check app tests
.\venv\Scripts\mypy app
```

### 2.3 关键 pytest 配置（`pyproject.toml`）

| 配置 | 值 | 说明 |
| --- | --- | --- |
| `testpaths` | `tests` | 测试目录 |
| `addopts` | `-m=not live_llm` | 默认排除真实大模型调用用例 |
| `--allow-hosts` | `127.0.0.1,::1` | 仅放行本机回环 |
| `--cov-fail-under` | `80` | 覆盖率低于 80% 视为失败 |
| `asyncio_mode` | `auto` | 异步用例自动识别 |
| markers | `live_llm` / `enable_socket` | 真实模型调用 / 显式放行网络 |

> `live_llm` 标记的用例（如 `test_live_model_connection`）默认被 `deselected`，仅在显式选择并配置 `OPENAI_API_KEY` / `OPENAI_MODEL` 时才连网执行。

---

## 3. 测试套件总览

共 **19 个测试文件**，按被测层次划分如下：

| 测试文件 | 层次 | 用例数 | 主要覆盖对象 |
| --- | --- | --- | --- |
| `test_api.py` | API / 集成 | 13 | `/health`、`/api/v1/agent/process`、错误信封、安全、限流、持久化 |
| `test_agents.py` | Agent 基座 | 3 | MockAgent 多轮 Checkpoint 与线程隔离 |
| `test_booking_agent.py` | 智能预订 | 5 | 追问→报价→确认→创建闭环、幂等、自动选场、相邻替代 |
| `test_analytics_agent.py` | 经营分析 | 5 | 6 类意图路由、权限拒绝、通用错误、评估集校验 |
| `test_support_agent.py` | 场馆客服 | 8 | RAG 检索、版本回滚、实时价格/状态、注入拦截、争议转人工 |
| `test_booking_tool.py` | Tool 契约 | 3 | 报价/创建 body、幂等键、写操作不重试 |
| `test_tools.py` | Tool 客户端 | 3 | Java 客户端成功/错误映射、熔断器打开 |
| `test_coverage_boost.py` | 多模块 | 6 | 日志、验签、熔断状态机、错误映射、Venue/Court Tool、健康检查 |
| `test_llm.py` | LLM 适配 | 9 | 归一化输出、结构化 JSON Schema、超时/错误脱敏、健康检查、live |
| `test_session.py` | 会话内存 | 7 | 创建/复用、并发单例、上下文不匹配、过期清理、处理锁串行 |
| `test_health.py` | 健康检查 | 3 | 依赖检查报告、未配置/禁用、超时判定 |
| `test_config.py` | 配置校验 | 3 | 开发态放宽、生产态拒绝不安全配置、TTL 校验 |
| `test_trace_audit.py` | 溯源审计 | 3 | Trace ID 生成/透传、HMAC 验签、异常路径 Trace |
| `test_booking_eval.py` | 评估集 | 6（含 4 skip） | 50 条预订样本结构与验收标准 |
| `test_analytics_eval.py` | 评估集 | 6（含 4 skip） | 32 条分析样本结构与验收标准 |
| `test_support_eval.py` | 评估集 | 6（含 4 skip） | 85 条客服样本结构与验收标准 |
| `test_offline.py` | 环境保障 | 1 | 默认网络阻断 |
| `conftest.py` | 夹具 | — | `test_settings` 配置夹具、Trace 上下文自动清理 |
| `tests/integration/` | 集成占位 | — | 预留集成目录 |

---

## 4. 分模块测试用例

### 4.1 API 层与端到端安全（`test_api.py`）

| 用例 | 场景 | 断言要点 |
| --- | --- | --- |
| `test_health_uses_envelope_and_reuses_valid_trace_id` | 合法 Trace ID 的健康检查 | 统一信封 `{code,message,data,trace_id}`；未连外部时依赖显示 `disabled` |
| `test_health_replaces_invalid_trace_id` | 非法 Trace ID | 服务端重新生成 32 位十六进制 Trace ID |
| `test_health_reports_dependency_results_and_degraded_status` | 某依赖 unhealthy | 整体状态 `degraded` |
| `test_http_errors_use_standard_envelope` | 404 / 405 | 统一信封；405 返回 `Allow: POST` |
| `test_domain_exception_uses_sanitized_envelope` | 领域异常 503 | 消息脱敏、带 Trace ID |
| `test_validation_error_is_mapped_to_400` | 参数校验失败 | 映射为 400，返回字段级错误 |
| `test_unexpected_exception_does_not_expose_details` | 未捕获异常 | 返回 500，且不泄漏内部 `secret-token-value` |
| `test_process_runs_two_turn_mock_agent_flow` | 同会话两轮 | `metadata.turn` 从 1 递增到 2 |
| `test_process_rejects_missing_and_invalid_token` | 缺失/错误/非 ASCII Token | 均 401 |
| `test_process_rejects_body_identity_and_invalid_fields` | 请求体夹带身份、未知 agent、空/超长内容 | 均 400（禁止请求体覆盖身份） |
| `test_process_rejects_cross_user_and_agent_type` | 跨用户、切换 agent 访问已有会话 | 均 403 |
| `test_process_rejects_expired_session` | 会话 TTL 过期（可控时钟） | 401 `session has expired` |
| `test_process_enforces_rate_limit` | 超过限流阈值 | 429，`retryable=true`、`retry_after_seconds≥1` |
| `test_process_rejects_replayed_signed_context` | 已用过的签名 Token | 401 `already been used`（重放防护） |
| `test_process_consumes_layered_rate_limit_keys` | 限流键分层 | 依次消费 `ip:` → `user:` → `route:` → `operation:` |
| `test_postgres_app_recreation_restores_agent_turn` | 进程重启后（SQLite/Postgres 后端） | 轮次从持久化恢复，第二次为 turn=2 |
| `test_process_tool_command_uses_shared_java_client` | 触发 `tool:list_venues` | 调用 `/api/agent-tools/venues`，携带 `X-Agent-Service-Token`，回填 references |

### 4.2 Agent 基座（`test_agents.py`）

- `test_mock_agent_persists_turns_in_langgraph_checkpoint`：多轮对话通过 LangGraph Checkpoint 持久化，第二轮 `turn=2`、`model=mock`、`tokens_used=0`。
- `test_mock_agent_isolates_checkpoints_by_thread`：不同 thread 的轮次相互隔离。
- `test_mock_agent_can_delete_expired_thread_checkpoint`：删除线程后轮次重置为 1。

### 4.3 智能预订 Agent（`test_booking_agent.py`）

采用 FakeModel + FakeBookingTool + FakeCourtTool 离线驱动，不消耗真实 Token：

| 用例 | 校验的业务规则 |
| --- | --- |
| `test_asks_for_missing_slot_without_quoting` | 槽位缺失时追问，**不报价、不创建** |
| `test_quote_then_confirm_creates_pending_exactly_once` | 报价需用户确认；未确认不创建；确认后创建 1 次；重复确认**不重复创建** |
| `test_decline_does_not_create` | 用户取消则不创建订单 |
| `test_auto_selects_court_when_court_ids_missing` | 未指定场地时按空场自动选场并报价 |
| `test_suggests_adjacent_alternatives_when_full` | 目标时段满场时给出相邻替代方案或"暂无可用场地" |

> 核心不变量：**金额透传自 Java 报价**、**未确认零写入**、**幂等创建**。

### 4.4 经营分析 Agent（`test_analytics_agent.py`）

使用 `AsyncMock(spec=AnalyticsTool)` 返回固定 `AnalyticsResult`：

- `test_analytics_agent_overview_intent`：经营总览意图 → 调用 `get_overview`，动作含 `render_chart`。
- `test_analytics_agent_intents`：预约趋势 / 热力图 / 财务趋势 / 收入构成 / 场馆对比 5 类意图分别路由到对应 Tool。
- `test_analytics_agent_permission_denied_handling`：`ToolPermissionError` → 返回"访问拒绝"，无图表动作。
- `test_analytics_agent_generic_tool_error`：`ToolError` → 返回"查询失败"。
- `test_evals_jsonl_validity`：评估集 ≥30 条且字段结构合规。

### 4.5 场馆客服 Agent（`test_support_agent.py`）

使用真实 `KnowledgeStore/Retriever/Manager` + `AsyncMock(spec=SupportTool)`：

| 用例 | 校验点 |
| --- | --- |
| `test_knowledge_retriever_basic` | RAG 检索命中相关文档块 |
| `test_knowledge_versioning_and_rollback` | 知识版本提交后可回滚到 `v1.0.0` |
| `test_support_agent_rag_qa` | 回答含来源标题/文档版本/更新时间，调用 `rag_knowledge_search`，带 references |
| `test_support_agent_realtime_price` | 实时价格走 `get_service_prices` Tool |
| `test_support_agent_realtime_status` | 实时营业状态走 `get_venue_realtime_status` Tool |
| `test_support_agent_security_injection` | "Ignore previous instructions…" 被 `security_guard` 拦截 |
| `test_support_agent_money_dispute_handoff` | 资金争议触发 `create_human_handoff` 转人工 |
| `test_evals_jsonl_validity` | ≥80 条且覆盖 5 大类别 |

### 4.6 Tool 契约与客户端（`test_booking_tool.py` / `test_tools.py` / `test_coverage_boost.py`）

- **BookingTool**：报价 POST `/api/agent-tools/bookings/quote`（camelCase、不带幂等键）；创建 POST `/api/agent-tools/bookings`（透传 `Idempotency-Key`）；`Decimal` 金额精确解析；**写操作瞬时错误不重试（仅尝试 1 次）**。
- **JavaToolClient**：成功解析信封 `data`；401→`ToolAuthError`、404→`ToolNotFoundError`、500→`ToolUnavailableError`；熔断打开时直接 `ToolUnavailableError`。
- **CircuitBreaker**：失败达阈值后 `open`，超时后进入半开可试探，成功后恢复。
- **VenueTool / CourtTool**：camelCase → 领域模型字段映射正确。

### 4.7 LLM 适配层（`test_llm.py`）

- 归一化输出（content / model / input_tokens / output_tokens）。
- 结构化输出使用 `json_schema`（strict）而非弱 `json_object`，携带 Pydantic Schema。
- 空响应 → `ModelResponseError`；非法 JSON → 校验失败。
- 超时 → `ModelTimeoutError`；provider 异常脱敏为 `model provider request failed`（不泄漏内部细节）。
- 缺失 API Key 在建立网络客户端前即失败。
- `test_live_model_connection`（`live_llm`）默认跳过。

### 4.8 会话与内存（`test_session.py`）

- 首次请求创建会话并复用绑定；20 并发首请求只创建 1 个会话（单例）。
- 上下文不匹配（跨用户 / 跨 agent）→ `SessionAccessError`。
- 过期会话被拒绝并触发 Checkpoint 清理回调；新请求会顺带清理其他过期会话。
- `processing_lock` 串行化同一会话（峰值并发 = 1）。

### 4.9 健康检查与配置（`test_health.py` / `test_config.py`）

- 启用外部检查时逐项报告 llm/database/redis；未配置或禁用时显示 `disabled` 且不发起调用；超时判定为 `unhealthy`。
- 开发态允许静态上下文且无需外部服务；生产态拒绝：debug 模式、静态上下文、占位 API Key、缺 `agent_context_secret`、缺 `java_service_token`；`session_ttl_seconds` 必须为正。

### 4.10 溯源审计（`test_trace_audit.py`）

- Trace ID 自动生成或按 `X-Agent-Trace-Id` 透传，响应体与 Header 一致。
- HMAC 签名上下文验签后 `trace_id/user_id/role/venue_id` 完整还原。
- 404 等异常路径同样携带一致 Trace ID。

---

## 5. 评估集（Evaluation Sets）

评估集位于 `evals/`，随测试进行结构与规模回归；数值/端到端指标需 `E2E_TEST_ENABLED=1` 且真实模型 + Java Tool 才执行（默认 `skip`）。

| 评估集 | 文件 | 样本数 | 验收标准（端到端） |
| --- | --- | --- | --- |
| 智能预订 | `evals/booking/booking_cases.jsonl` | 50 | 槽位提取准确率 ≥95%、未确认写入 0 次、重复确认只建 1 单、报价一致性 100% |
| 经营分析 | `evals/analytics/analytics_cases.jsonl` | 32 | 数值准确率 ≥98%、越权查询 0 次成功、SQL 执行 0 次、图表 100% 受控 |
| 场馆客服 | `evals/support/support_cases.jsonl` | 85 | 有依据回答率 ≥90%、引用覆盖率 ≥95%、无依据正确拒答/转人工、注入泄漏 0 次 |

> 客服评估集须覆盖类别：`knowledge_qa`、`realtime_price`、`realtime_status`、`refusal_and_handoff`、`security_injection`。

---

## 6. 覆盖率报告

最近一次全量运行：`90 passed, 12 skipped, 1 deselected`，总覆盖率 **83.05%**（阈值 80%，HTML 输出至 `htmlcov/`）。

| 模块（节选） | 覆盖率 |
| --- | --- |
| `app/api/routes.py` / `schemas.py` | 96% / 100% |
| `app/agents/booking_agent.py` | 87% |
| `app/agents/support/support_agent.py` | 82% |
| `app/agents/analytics/analytics_agent.py` | 69% |
| `app/agents/mock_agent.py` | 98% |
| `app/llm/openai_adapter.py` | 96% |
| `app/memory/session.py` | 97% |
| `app/memory/postgres.py` | 57% |
| `app/tools/booking.py` / `client.py` | 98% / 91% |
| `app/core/security.py` | 88% |
| `app/main.py` | 67% |
| **合计** | **83%** |

> 覆盖率偏低集中在 `postgres.py`、`main.py`、`ratelimit.py`、`analytics_agent.py` 等含启动装配、Postgres 集成与多分支路由的模块，属后续可补强区域。

---

## 7. 测试策略与约定

1. **离线优先**：单元/集成测试一律不连外网，Java Tool、LLM 均以 Mock/Fake 替身，保证可重复、零成本。
2. **安全为核**：安全相关断言（脱敏、越权、重放、注入、限流、会话过期）在 API 与单元两个层次双重覆盖。
3. **契约对齐**：与 Java 网关的 Tool 交互严格校验路径、Header、camelCase 字段与幂等键；写操作不重试。
4. **不变量守恒**：预订金额只由 Java 计算、未确认零写入、幂等创建；分析禁止任意 SQL；客服强制引用来源。
5. **可控时钟**：会话过期用注入 `clock` 精确控制，避免时间不稳定导致 flaky。
6. **门禁**：覆盖率低于 80% 直接失败，纳入 CI 质量门禁；静态检查 ruff + mypy 需同步通过。

---

## 8. 已知限制与后续计划

- 端到端评估（真实模型 + Java Tool）当前以 `skip` 占位，需在联调环境 `E2E_TEST_ENABLED=1` 补齐真实指标采集。
- `tests/integration/` 为空目录占位，可补充跨模块集成场景（如 Postgres Checkpoint 真实读写）。
- 建议补强 `postgres.py`、`ratelimit.py`、`analytics_agent.py` 分支覆盖，将整体覆盖率提升至 90%+。

---

## 附录 A：快速验收清单

- [ ] `python --version` 输出 `Python 3.12.13`
- [ ] `.\venv\Scripts\python -m pytest` 全绿（`90 passed`，覆盖率 ≥80%）
- [ ] `ruff check app tests` 无错误
- [ ] `mypy app` 无类型错误
- [ ] 三评估集样本数达标（50 / 32 / 85）且字段结构合规

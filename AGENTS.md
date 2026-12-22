# AGENTS.md — 羽擎（BMP）协作与开发约束

本文件是面向人类开发者与 AI Coding Agent 的极简工作手册。API 细节以各端源码和 OpenAPI（`/swagger-ui.html`、`http://localhost:8000/docs`）为唯一事实源，不单独维护手写接口清单。

## 1. 仓库结构

| 目录 | 技术栈 | 职责 |
| :--- | :--- | :--- |
| `src/` | Java 17 + Spring Boot 3.2 + MyBatis-Plus + MySQL 8 | 核心业务事实源、JWT 鉴权、`/api/agent/**` 网关、`/api/agent-tools/**` 受控内部工具 |
| `bmp-agent/` | Python 3.12.13 + FastAPI + LangGraph | 三智能体独立服务（预订 / 经营分析 / 场馆客服）、会话与 Checkpoint、评估集 |
| `vue/` | Vue 3.5 + Element Plus + ECharts + Vue CLI 5 | 官网 + 管理后台 + 教练端 + 用户端 Web + Agent 工作台 |
| `BMP-uniapp/` | UniApp 3 + Vue 3 + TypeScript + Pinia + Vitest | 微信小程序（用户端 + 移动管理端 + 教练端 + 智能助手） |
| `docs/01-技术与安全架构设计.md` | Markdown | 系统架构边界与六道安全防线（保留的核心约束文档） |

## 2. 不可违背的硬约束（红线）

1. **零直连业务库**：`bmp-agent` 严禁直连 BMP 的 MySQL 数据库，所有业务数据读写必须经由带双向鉴权的 Java `/api/agent-tools/**` 接口完成。
2. **确定性逻辑归 Java**：价格计算、优惠、余额、场地冲突检查与扣款一律由 Java 后端完成；大模型绝不自行算价或编造价格。
3. **写操作必须确认 + 幂等**：创建预约等写动作必须经过用户明确确认（绑定 `action_id` + `Idempotency-Key`），且只允许创建**待支付**订单，绝不自动扣款。
4. **身份零信任**：请求体中的 `user_id` / `role` / `venue_id` 一律忽略。Java 网关校验 JWT 后签发短期 `HMAC-SHA256` 上下文（`X-Agent-Context-Token`）并做 Nonce 防重放；Tool 层以验签后的身份和所属场馆为准。
5. **经营分析严禁任意 SQL**：仅允许调用预置的 6 个只读聚合接口，跨场馆对比仅限 `PRESIDENT`，图表只输出受控 JSON 数据结构。
6. **客服强引用与防注入**：回答必须附带来源标题与更新时间；实时价格/营业状态强制回源 Java Tool；资金争议/无依据问题拒绝编造并引导转人工；提示词注入必须阻断。
7. **异常脱敏**：对外错误响应禁止暴露 SQL、堆栈、上游供应商报错细节或任何密钥。

## 3. 常用验证命令（PowerShell）

```powershell
# 1. Java 后端单测
mvn test

# 2. Python Agent 离线测试（物理断网 + >=80% 覆盖率门禁）与静态检查
cd bmp-agent
.\venv\Scripts\python -m pytest
.\venv\Scripts\ruff check app tests
.\venv\Scripts\mypy app

# 3. Python Agent 真实模型 E2E 评估（需配置 OPENAI_API_KEY）
$env:E2E_TEST_ENABLED="1"
.\venv\Scripts\python -m pytest -m live_llm tests/test_booking_eval.py tests/test_analytics_eval.py tests/test_support_eval.py -v

# 4. Web 端生产构建校验
cd vue
npm run build

# 5. UniApp 类型检查与单测
cd BMP-uniapp
npm run type-check
npm test
```

## 4. 本地与容器启动

- **本地最小启动**：仅需 MySQL 8 + Java（`mvn spring-boot:run`，无 Redis 时自动降级内存缓存/幂等）+ `bmp-agent`（`uvicorn app.main:app --reload --port 8000`，默认内存会话/限流）。
- **Agent 依赖一键编排**：根目录执行 `docker compose -f docker-compose.agent.yml up -d` 启动 PostgreSQL (pgvector) + Redis + `bmp-agent`。

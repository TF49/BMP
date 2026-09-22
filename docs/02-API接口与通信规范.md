# BMP 三智能体 API 接口与通信规范

> 文档版本：v2.0（精炼版）  
> 状态：P0/P1/P2 已全面落地（2026-07-23）  
> 适用：前后端联调、Java 网关与 Python Agent 接口契约

---

## 1. 通用通信协议

### 1.1 统一响应信封
所有面向前端与面向内部的 API 均遵循同一响应格式：

```json
{
  "code": 200,
  "message": "success",
  "data": {},
  "trace_id": "4a7b9c2e5d1f8a3b4c5d6e7f8a9b0c1d"
}
```

### 1.2 HTTP 状态码与业务码映射
| HTTP 状态码 | 业务 code | 语义说明 | 客户端应对策略 |
| :--- | :--- | :--- | :--- |
| **200 OK** | 200 | 请求成功处理 | 渲染内容或展示卡片 |
| **400 Bad Request** | 400 | 参数缺失或违反业务规则 | 引导用户补充参数或修正意图 |
| **401 Unauthorized** | 401 | JWT 无效、签名过期或防重放命中 | 重新登录或刷新会话 |
| **403 Forbidden** | 403 | 角色权限不足或跨场馆越权访问 | 提示无权执行，不暴露资源详情 |
| **429 Too Many Requests** | 429 | 触发限流阈值（响应带 `Retry-After`） | 展示等待倒计时，禁止连续重试 |
| **503 Service Unavailable**| 503 | 模型超时、Tool 熔断或服务不可用 | 优雅降级为传统页面入口 |

### 1.3 全链路 Trace ID 规范
- Header 名称：`X-Agent-Trace-Id`（32 位十六进制小写字符串）。
- 若前端或网关传入合法的 Trace ID，各级服务必须透传；若缺失或非法，服务首站自动生成并在响应头及信封中回填。

---

## 2. 内部安全通信契约

### 2.1 短期上下文签名 (`X-Agent-Context-Token`)
Java 网关向 FastAPI 转发用户消息，以及 Agent 调用内部 Tool 时，必须附带由 HMAC-SHA256 签名的上下文 Token：

* **载荷结构（Payload）**：
  ```json
  {
    "user_id": "1001",
    "role": "MEMBER",
    "venue_id": "venue_01",
    "trace_id": "4a7b9c2e5d1f8a3b4c5d6e7f8a9b0c1d",
    "issued_at_ms": 1721520000000,
    "expires_at_ms": 1721520300000,
    "nonce": "uuid-v4-random-string"
  }
  ```
* **约束规则**：
  1. 有效期（TTL）严格控制在 **5 分钟** 以内；
  2. 严禁篡改，任何验签失败立即响应 `401 Unauthorized`；
  3. `nonce` 结合请求指纹经由 Redis / 内存缓存校验，同一 Token **严禁二次重放**。

### 2.2 服务身份认证 (`X-Agent-Service-Token`)
用于确认调用来源为经过授权的内部 `bmp-agent` 进程，密钥通过环境变量注入，禁止提交至仓库。

---

## 3. 面向前端的 Java Agent 网关 API

前端（Vue 3 / UniApp）统一调用由 Spring Boot 暴露的网关接口，鉴权使用通用 Bearer JWT：

| 方法 | 接口路径 | 用途 | 关键参数 |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/agent/conversations` | 创建 Agent 会话 | `agent_type` (`booking`/`analytics`/`support`), `venue_id` |
| `POST` | `/api/agent/conversations/{id}/messages` | 发送用户消息 | `content`（用户自然语言文本）, `message_id` |
| `POST` | `/api/agent/conversations/{id}/actions/{actionId}/confirm` | 确认待执行操作 | 消费特定 `actionId`（如确认预订） |
| `POST` | `/api/agent/conversations/{id}/actions/{actionId}/reject` | 拒绝/取消操作 | 取消特定 `actionId`，解除等待状态 |
| `GET` | `/api/agent/conversations/{id}` | 查询会话详情 | 会话 ID |
| `DELETE`| `/api/agent/conversations/{id}` | 删除/注销会话 | 同步清理 Checkpoint 与内存状态 |

#### 消息响应关键结构（`AgentResponseVO`）
```json
{
  "code": 200,
  "data": {
    "message_id": "msg_001",
    "response": "已为您查询到 2 号场地符合要求，价格为 60 元。",
    "type": "action_required", 
    "requires_action": true,
    "actions": [
      {
        "action_id": "act_9918",
        "action_type": "confirm_booking",
        "summary": "预订 2026-07-24 18:00~19:00 2号场地",
        "payload": { "quote_id": "q_123", "court_id": 2, "price": 60.00 },
        "expires_at": "2026-07-24T10:05:00Z"
      }
    ],
    "references": [
      { "title": "场馆退款规则v1.0", "source": "knowledge_base", "version": "v1.0.0" }
    ],
    "chart": null
  },
  "trace_id": "trace_xxx"
}
```

---

## 4. 内部受限 Tool API 规范 (`/api/agent-tools/**`)

仅允许 `bmp-agent` 携带合法服务凭据与签名上下文调用，**直接面向浏览器不可达**：

### 4.1 场馆与场地查询
* `GET /api/agent-tools/venues`：查询营业中的场馆列表；
* `GET /api/agent-tools/courts/availability`：查询指定场馆、日期与时段的可用场地。
  * 自动校验工作日/周末营业时间，开门前或闭馆后的查询直接拒绝返回 400。

### 4.2 预订与报价
* `POST /api/agent-tools/bookings/quote`：根据所选场地与时段生成有效报价单；
  * 报价包含唯一的 `quote_id`、总金额与 TTL（通常为 5 分钟）。大模型只能透传此报价。
* `POST /api/agent-tools/bookings`：创建待支付预约单。
  * **写操作强制要求**：请求头必须携带 `Idempotency-Key`；请求体必须携带 `quote_id` 与经确认的 `action_id`；
  * 执行成功仅生成**待支付订单**，绝不进行扣款或直接变为已支付。

### 4.3 经营分析统计（只读聚合，严禁 SQL）
* `GET /api/agent-tools/analytics/summary`：综合经营数据大盘；
* `GET /api/agent-tools/analytics/booking-trend`：预约量日/周/月趋势；
* `GET /api/agent-tools/analytics/occupancy-heatmap`：场地时段利用率热力图；
* `GET /api/agent-tools/analytics/finance-trend`：收入与支出趋势统计；
* `GET /api/agent-tools/analytics/business-ratio`：会员/普通/散客业务占比；
* `GET /api/agent-tools/analytics/venue-comparison`：跨场馆横向对比（**仅限会长角色 PRESIDENT**）。

### 4.4 场馆客服支持
* `GET /api/agent-tools/support/venues/{id}`：获取场馆最新设施及营业状态实时快照；
* `GET /api/agent-tools/support/venues/{id}/prices`：获取当前实时服务收费标准；
* `POST /api/agent-tools/support/handoffs`：创建人工咨询工单（用于资金争议、退款申诉及无法识别的问题转人工）。

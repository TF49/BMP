# 羽擎（BMP）三智能体系统文档索引

> **项目定位**：在现有 Spring Boot 3.2 + Vue 3 + UniApp 羽毛球管理平台（BMP）旁，引入基于 **Python 3.12 + FastAPI + LangGraph** 的独立智能体服务，实现智能预订、经营分析、场馆客服三智能体协同。  
> **当前状态**：**P0/P1/P2 全部完成**（离线单测 90 项通过，覆盖率 83.05%），处于 **P2 集成联调与 P3 生产化（LLMOps）启动阶段**。

---

## 📚 文档导航

| 文档编号 | 核心内容 | 重点速览 |
| :--- | :--- | :--- |
| [01-技术与安全架构设计.md](01-技术与安全架构设计.md) | **系统架构、分层存储与安全防线** | 单服务三子图架构、MySQL/PostgreSQL/Redis 职责划分、API 六道防线（签名、验签、防重放、幂等、分层限流、单探针熔断） |
| [02-API接口与通信规范.md](02-API接口与通信规范.md) | **接口协议与全双工通信契约** | 统一信封 `{code, message, data, trace_id}`、HMAC-SHA256 上下文签名协议、Java Agent 网关接口、受控内部 Tool API 规范 |
| [03-三智能体业务与实施计划.md](03-三智能体业务与实施计划.md) | **业务逻辑闭环与 P0~P3 实施路线** | 智能预订（槽位提取/Java报价/人工确认/幂等）、经营分析（6类只读指标/禁止SQL/受控ECharts）、场馆客服（RAG/实时回源/转人工）、P3生产化任务清单 |
| [04-测试体系与验收规范.md](04-测试体系与验收规范.md) | **质量工程、测试套件与评估回归** | 离线网络隔离（pytest-socket）、19个测试套件、覆盖率报告（83.05%）、三智能体评估集（50/32/85条）、端到端回归操作指南 |

---

## 🚀 架构速览

```mermaid
flowchart LR
    subgraph Client["多端交互"]
        Web[Vue 3 管理端]
        App[UniApp 移动端]
    end

    subgraph Gateway["Java 业务网关 (Spring Boot)"]
        GW[Agent 网关 /api/agent/**]
        Sec[JWT 认证 & HMAC-SHA256 签名]
        Tools[/api/agent-tools/** 受限工具层]
        MySQL[(MySQL 业务库)]
    end

    subgraph AgentService["Agent 核心服务 (FastAPI + LangGraph)"]
        Router[会话路由与安全过滤]
        subgraph Subgraphs["三子图"]
            B[智能预订 Agent]
            A[经营分析 Agent]
            S[场馆客服 Agent]
        end
        PG[(PostgreSQL / pgvector)]
        RD[(Redis 限流 & 幂等)]
    end

    Web -->|JWT + 用户消息| GW
    App -->|JWT + 用户消息| GW
    GW --> Sec
    Sec -->|短期签名上下文| Router
    Router --> B & A & S
    B & A & S -->|受限 Tool 调用| Tools
    Tools --> MySQL
    Router -.-> PG & RD
```

## 🔒 核心不变量与设计准则

1. **事实源与控制权分离（Zero-Trust）**：Agent 绝不直连 MySQL，数据读写 100% 经由 Java 业务 Tool API 鉴权执行。
2. **确定性优先**：价格、库存、资金等业务逻辑 100% 由 Java 负责；大模型绝不参与算价。
3. **安全闭环**：写操作强制“人工明确确认 + `Idempotency-Key` 幂等创建”，绝不自动扣款。
4. **受控透明**：经营分析严禁执行任意 SQL；场馆客服回答强制包含引用来源与更新时间。

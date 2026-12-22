# 羽擎（Badminton Management Platform，BMP）

> 面向羽毛球场馆经营场景的单仓多端管理系统：**Spring Boot 后端** + **FastAPI / LangGraph 三智能体服务** + **Vue 3 Web** + **UniApp 微信小程序**。  
> 核心业务平台（v1.0.0）与智能体服务底座（预订 / 经营分析 / 场馆客服）均已落地，适合作为全栈工程展示或继续演进的仓库。

## 功能概览

| 类别 | 能力 |
|------|------|
| 场馆经营 | 场馆、场地、营业时间、状态日志、三套定价、占用与时间轴 |
| 会员与资金 | 会员档案、充值、消费记录、财务流水、审计日志、对账 |
| 预约与服务 | 场地预约（拼场/包场）、课程与课程预约、器材租借、赛事报名、穿线工单 |
| 人员与权限 | 五角色 RBAC、JWT 双 Token、教练学员视图、课程考勤状态机 |
| 运营辅助 | Dashboard / 官网公开概览、综合搜索、通知、天气、地图、WebSocket / STOMP 推送 |
| 支付治理 | 待支付订单超时自动取消（可配置秒级超时，前后端倒计时一致） |
| 智能体服务 | 智能预订（报价确认 + 幂等建单）、经营分析（只读聚合 + 受控 ECharts）、场馆客服（知识库引用 + 实时回源 + 转人工） |

## 技术栈

| 端 | 技术 |
|----|------|
| 后端 | Java 17、Spring Boot 3.2、Spring Security、MyBatis-Plus、MySQL 8、Redis（可选）、WebSocket |
| 智能体服务 | Python 3.12.13、FastAPI、LangGraph、OpenAI 兼容接口、PostgreSQL（可选）、Redis（可选） |
| Web | Vue 3.5、Vue Router 4、Element Plus、ECharts、Axios、Vue CLI 5 |
| 移动端 | UniApp 3、Vue 3、TypeScript、Pinia、Vite、uview-plus |

## 项目规模（2026-07-16）

| 范围 | 数量 |
|------|------|
| 后端业务模块 | `16`（含 `payment`） |
| 模块 API Controller | `30`（共 `243` 个方法级 HTTP 映射） |
| Java 源文件 | `212` |
| 后端测试 | `13` 个测试类 / `54` 个用例 |
| 数据库物理表 | `27` |
| Web 页面（`vue/src/views`） | `51` |
| UniApp 页面 | `107` 个 `pages.json` 注册页（`109` 个页面 `.vue` 文件） |
| UniApp API 封装 | `36` |
| UniApp 组件 | `23` |
| UniApp 单元测试 | `7` 文件 / `35` 用例 |

## 多端角色与入口

### Web（`vue/`）

| 角色 | 代码 | 典型入口 |
|------|------|----------|
| 官网 | — | `/site` |
| 管理端 | `PRESIDENT`、`VENUE_MANAGER` | `/dashboard` 及业务管理路由 |
| 用户端 | `USER`、`MEMBER` | `/user/*` |
| 教练端 | `COACH` | `/coach/*` |

### UniApp（`BMP-uniapp/`）

| 场景 | 目录 | 角色 |
|------|------|------|
| 用户主链路 | `pages/index`、`booking`、`course` 等 | `USER`、`MEMBER` |
| 移动管理 | `pages/president/**` | `PRESIDENT`、`VENUE_MANAGER` |
| 教练工作台 | `pages/coach/**` | `COACH` |

## 构建验证（2026-07-16）

| 范围 | 命令 | 结果 |
|------|------|------|
| 后端测试 | `mvn test` | 通过（54/54） |
| Web 生产构建 | `cd vue && npm run build` | 通过（有 CSS 顺序、包体积、Browserslist 与 Sass 弃用告警） |
| UniApp 类型检查 | `cd BMP-uniapp && npm run type-check` | 通过 |
| UniApp 单元测试 | `cd BMP-uniapp && npm test` | 通过（35/35） |

> 说明：后端测试目前集中覆盖支付自动取消、教练学员查询/权限/降级、课程考勤与 WebSocket；其他业务域仍以编译、构建和联调回归为主。Web 入口合计约 `2.28 MiB`，上线前建议继续做分包与按需加载优化。

## 快速开始

### 环境要求

- JDK 17+
- Maven 3.8+
- Node.js 18+（Web / UniApp）
- MySQL 8.x
- Redis（开发环境可选并自动使用 Caffeine；`prod` 配置要求提供 Redis）

### 1. 初始化数据库

在 MySQL 中执行：

```text
src/main/resources/sql/badminton.sql
```

初始化后可使用演示账号（密码均为 **`123456`**，BCrypt 存储）：

| 用户名 | 角色 | 说明 |
|--------|------|------|
| `admin` | `PRESIDENT` | 系统管理员 / 会长 |
| `venue_manager_1` | `VENUE_MANAGER` | 场馆管理者（绑定场馆 1） |
| `user001` | `USER` | 普通用户 |

更多演示数据见 SQL 脚本中的 `sys_user` 插入语句。

### 2. 配置后端

编辑 `src/main/resources/application.properties`（或通过环境变量覆盖）：

```properties
spring.datasource.username=你的数据库用户
spring.datasource.password=你的数据库密码
# 本地无 Redis 时，保持 spring.data.redis.* 配置为注释状态
```

启动：

```bash
mvn spring-boot:run
```

- 默认端口：`9090`
- Swagger UI：<http://localhost:9090/swagger-ui.html>

### 3. 启动 Web

```bash
cd vue
npm install
npm run serve
```

- 默认端口：`8080`（代理 API 至 `http://localhost:9090`）

### 4. 启动 UniApp（微信小程序）

```bash
cd BMP-uniapp
npm install
npm run dev:mp-weixin
```

使用微信开发者工具打开 `BMP-uniapp/dist/dev/mp-weixin` 目录预览。

### 5. 启动智能体服务（可选，`bmp-agent/`）

```powershell
cd bmp-agent
Copy-Item .env.example .env   # 填入 OPENAI_API_KEY 及与 Java 一致的签名/服务密钥
.\venv\Scripts\uvicorn app.main:app --reload --port 8000
```

或使用根目录容器编排一键拉起 PostgreSQL + Redis + `bmp-agent`：

```powershell
docker compose -f docker-compose.agent.yml up -d
```

- FastAPI 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>

## 支付超时自动取消

业务订单支持「待支付超时自动取消」，配置以秒为主：

| 配置项 | 说明 |
|--------|------|
| `bmp.payment.auto-cancel.enabled` | 是否启用 |
| `bmp.payment.auto-cancel.timeout-seconds` | 超时秒数（主配置） |
| `bmp.payment.auto-cancel.scan-interval-ms` | 扫描间隔毫秒 |

开发环境默认 `timeout-seconds=5` 便于联调；`application-prod.properties` 的生产默认值为 **900 秒超时 + 60000 毫秒扫描**。提测或发布时可通过环境变量覆盖，例如：

```properties
BMP_PAYMENT_AUTO_CANCEL_TIMEOUT_SECONDS=900
BMP_PAYMENT_AUTO_CANCEL_SCAN_INTERVAL_MS=60000
```

只读配置接口：`GET /api/payment/auto-cancel/config`（含 `timeoutSeconds`、`serverTime`）。

## 教练学员与实时通信

- 教练只读学员接口：`/api/coach/students`，关系由本人课程和近 180 天有效课程预约动态推导
- 考勤命令：`PUT /api/course/booking/for-coach/attendance`，动作包括 `CHECK_IN`、`COMPLETE`、`ABSENT`
- Web 使用 SockJS 端点 `/ws`，UniApp 使用原生 WebSocket 端点 `/ws-native`
- STOMP `CONNECT` 通过 `token` 或 `Authorization: Bearer ...` 鉴权，客户端订阅 `/user/queue/notifications`
- 学员风险阈值由 `coach.risk-threshold.attendance-rate`（默认 70）和 `coach.risk-threshold.inactive-days`（默认 14）控制

> `SecurityConfig` 已放行 `/ws`、`/ws/**` 与 `/ws-native`、`/ws-native/**` 的匿名握手，鉴权统一在 STOMP `CONNECT` 阶段由 `WebSocketAuthInterceptor` 完成；生产部署前请配置 `WS_ALLOWED_ORIGINS` 为正式域名。

## 仓库结构

```text
BMP/
├── pom.xml                          # Maven 后端
├── src/main/java/                   # Spring Boot 源码（含 modules/agent 网关与 Tool 层）
├── src/main/resources/sql/          # 数据库全量脚本 badminton.sql
├── bmp-agent/                       # FastAPI + LangGraph 三智能体独立服务
├── vue/                             # Vue 3 Web（官网 + 管理 + 用户 + 教练 + Agent 工作台）
├── BMP-uniapp/                      # UniApp 小程序
├── docker-compose.agent.yml         # Agent 服务与 PG/Redis 容器编排
├── docs/01-技术与安全架构设计.md     # 智能体架构与安全防线
├── AGENTS.md                        # 协作红线与常用验证命令
└── README.md                        # 本文件
```

## 可选环境变量（生产）

| 变量 | 用途 |
|------|------|
| `SPRING_PROFILES_ACTIVE` | 切换 `dev` / `prod` |
| `DB_USERNAME` / `DB_PASSWORD` | 数据库账号 |
| `REDIS_HOST` / `REDIS_PORT` / `REDIS_PASSWORD` | 生产 Redis；`REDIS_HOST` 在 `prod` 下必填 |
| `JWT_SECRET` | JWT 密钥（建议 ≥256 bit） |
| `WS_ALLOWED_ORIGINS` | WebSocket 允许来源；开发环境默认 `*` |
| `QWEATHER_API_KEY` | 和风天气 |
| `TENCENT_MAP_KEY` | 腾讯地图逆地理编码 |
| `BMP_PAYMENT_AUTO_CANCEL_*` | 支付超时自动取消 |

## 文档导航

| 文档 | 说明 |
|------|------|
| [AGENTS.md](./AGENTS.md) | 仓库结构、核心安全红线与全栈验证命令 |
| [docs/01-技术与安全架构设计.md](./docs/01-技术与安全架构设计.md) | 三智能体混合架构、存储分层与六道安全防线 |
| [bmp-agent/README.md](./bmp-agent/README.md) | Python 智能体服务启动、测试与评测说明 |
| [BMP-uniapp/README.md](./BMP-uniapp/README.md) | 移动端专项说明 |

## 提交到 GitHub 前检查

- [x] 确认 `.gitignore` 已排除 `node_modules/`、`target/`、`uploads/`、`logs/`、`.env*`、`.venv/`、`venv/`
- [ ] 勿提交真实数据库密码、JWT 密钥、大模型与第三方 API Key（生产务必用环境变量注入）
- [x] SQL 与 `vue/src/config/contact.ts` 已使用演示占位数据（手机号/身份证/联系方式为虚构值）
- [ ] 在仓库 Description 中注明：Java 17 + FastAPI/LangGraph + Vue 3 + UniApp 羽毛球场馆智能管理系统

## 许可证

本仓库暂未附带 LICENSE 文件。若公开发布，请自行添加合适的开源协议（如 MIT）。

---

**版本**：1.0.0  
**最后更新**：2026-07-16

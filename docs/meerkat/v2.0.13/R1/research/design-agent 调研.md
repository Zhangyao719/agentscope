# design-agent 调研

## 1. 调研对象与结论

调研对象：`E:\projects\design-agent`。

需要注意：本地 `design-agent` 当前检出的 `main` 分支没有 A2A / Nacos 实现；相关代码在远端分支：

```text
origin/feat/provider-integrations-and-guides
commit: 07f68e4 Expose shared agent customization API
```

本调研基于该分支读取，未切换本地分支。

结论：

1. `design-agent` 是单智能体项目，但已经具备完整的“对外服务面”：
   - HTTP thread API
   - A2A 1.0
   - Nacos 3.3 Agent 注册
   - Agent 指令配置
   - Skill 上传/删除
   - MCP 配置
   - 模型配置
2. Meerkat 要和它协作，不能只做“能力等价”，必须做**接口契约等价**：
   - 路径一致
   - 方法一致
   - 请求/响应结构一致
   - 认证语义一致
   - A2A 方法语义一致
   - 费用与进度元数据一致
3. AgentScope 已有很多底层能力，但路径和契约不同，需要一层 **design-agent compatibility surface** 做转发，不直接改 AgentScope 内核。

## 2. design-agent 对外接口清单

### 2.1 健康检查

```http
GET /health
```

返回语义：

```json
{
  "ok": true,
  "sandbox": "<runtime-name>",
  "nacos": {
    "registered": true,
    "error": null
  }
}
```

位置：

```text
src/design_agent/surfaces/api/app.py
```

注意：该接口不要求登录。

### 2.2 A2A 1.0

```http
GET  /.well-known/agent-card.json
POST /a2a
```

`POST /a2a` 是 JSON-RPC binding，要求：

```http
A2A-Version: 1.0
Authorization: Bearer <caller-token>
```

支持的方法：

```text
SendMessage
SendStreamingMessage
GetTask
ListTasks
SubscribeToTask
CancelTask
```

语义：

- `SendMessage`：提交任务，支持 `configuration.returnImmediately=true`。
- `SendStreamingMessage`：SSE 输出任务状态和 artifact。
- `GetTask` / `ListTasks` / `SubscribeToTask`：查询和订阅当前 caller 的任务。
- `CancelTask`：明确返回 task-not-cancelable，不虚假取消后台任务。
- Push notification：Card 声明不支持，配置后请求被拒绝。
- 输入：只接受 `ROLE_USER` 的 text parts。
- 输出：text artifact 和文件 URL artifact。
- 隔离：`caller + contextId` 派生内部 thread，不同 caller 不可互相读取任务或文件。
- 持久化：Task 存在现有 SQLite/Postgres store；服务重启后未完成任务标记 failed。

位置：

```text
src/design_agent/surfaces/a2a/app.py
src/design_agent/surfaces/a2a/store.py
tests/contract/test_a2a_contracts.py
```

### 2.3 HTTP thread API

```http
POST /threads/{thread_id}/messages
GET  /threads/{thread_id}/updates?after=N
POST /threads/{thread_id}/attachments
GET  /threads/{thread_id}/files/{name}
```

语义：

- `POST /messages`：执行一轮对话，返回：
  ```json
  {
    "reply": "<text>",
    "files": ["<file-name>"],
    "working": false
  }
  ```
- `GET /updates`：返回后台 wake-up / helper 回复，带 cursor。
- `POST /attachments`：multipart 上传，最多 10 个文件，单文件最大 200 MiB，落入 thread workspace 的 `/workspace/attachments/`。
- `GET /files/{name}`：下载当前 thread 交付文件，做路径穿越防护和 caller 归属校验。
- 普通 thread API 要求 Bearer caller token。
- A2A 生成文件可通过相同文件路径下载。

位置：

```text
src/design_agent/surfaces/api/app.py
tests/contract/test_api_contracts.py
```

### 2.4 Agent 自定义接口

design-agent 将同一组 customization router 挂在两个前缀下：

```text
/api/customizations
/admin/customizations
```

接口如下：

```http
GET    /api/customizations
PUT    /api/customizations/model
PUT    /api/customizations/prompt
DELETE /api/customizations/prompt
PUT    /api/customizations/skills/{name}
DELETE /api/customizations/skills/{name}
PUT    /api/customizations/mcp
DELETE /api/customizations/mcp
```

`/admin/customizations` 下路径完全相同。

语义：

- `GET` 返回：
  - `restart_required`
  - 当前 Agent 指令 `prompt`
  - MCP TOML 配置 `mcp`
  - skill 列表与描述
  - 当前模型配置
- `PUT /model`：
  - 请求体：`model`、可选 `base_url`、`api_key`
  - 校验模型、base_url 和 key
  - 写入 `.env`，不回显 key
- `PUT /prompt`：
  - 请求体：`text`
  - 写入 `instructions.md`
- `PUT /skills/{name}`：
  - 接收 ZIP
  - 限制 64 MiB、512 个文件
  - 要求 ZIP 根部或 `<name>/` 下存在 `SKILL.md`
  - 校验 YAML frontmatter 的 `name` 与 URL 一致
- `DELETE /skills/{name}`：删除非 vendored skill。
- `PUT /mcp`：
  - 请求体：TOML 文本
  - 解析校验后写入 `config/mcp.toml`
- `DELETE /mcp`：删除 MCP 配置文件。

认证边界：

- customizations 使用独立的 Bearer management token
- 不使用 A2A / thread 的 caller token
- `/api/customizations` 始终要求 management token
- `/admin/customizations` 在配置了 management token 时要求同一 token；未配置时开放
- 生产部署必须配置 management token

位置：

```text
src/design_agent/surfaces/api/customizations.py
src/design_agent/surfaces/api/model_customization.py
src/design_agent/surfaces/api/skill_upload.py
src/design_agent/surfaces/api/app.py
```

### 2.5 Nacos 注册生命周期

design-agent 的 Nacos 接入不是对外业务 API，而是服务生命周期内部模块。

Nacos Server API：

```http
POST   /v3/auth/user/login
GET    /v3/client/ai/agents
POST   /v3/client/ai/agents
POST   /v3/client/ai/agents/endpoints
PUT    /v3/client/ai/agents/endpoints/heartbeat
DELETE /v3/client/ai/agents/endpoints
```

行为：

- 发布 Agent 定义，`callInterfaces` 内嵌完整 AgentCard。
- 注册 `/a2a` endpoint。
- 按 Nacos 返回的 `heartbeatIntervalMillis` 心跳。
- 正常退出注销 endpoint。
- Nacos 异常不杀死 Agent 服务，退避重试。
- 每个进程复用同一个 `X-Nacos-Client-Id`。
- AgentCard 版本不可变；Card 变化必须发布新版本。

位置：

```text
src/design_agent/surfaces/a2a/nacos.py
docs/a2a-nacos.md
tests/unit/test_nacos_registry.py
```

### 2.6 费用与进度元数据

design-agent 在 A2A 状态消息里携带：

```text
urn:design-agent:a2a:usage:v1
urn:design-agent:a2a:progress:v1
```

`usage:v1` 字段：

```json
{
  "estimatedUsd": 0.0,
  "estimatedCny": 0.0,
  "cnyPerUsd": 6.708,
  "modelCalls": 0,
  "unpricedCalls": 0,
  "inputTokens": 0,
  "outputTokens": 0,
  "cacheReadTokens": 0,
  "cacheWriteTokens": 0
}
```

`progress:v1` 字段：

```json
{
  "stepId": "opaque-id",
  "tool": "tool-name",
  "state": "running",
  "elapsedSeconds": 0.0
}
```

语义：

- `usage:v1` 是费用提示的统一数据源。
- `progress:v1` 是工具执行进度的统一数据源。
- 两者都挂在 A2A status message metadata 上。
- 客户端可以直接消费，不需要读取内部日志。

位置：

```text
src/design_agent/surfaces/a2a/progress.py
src/design_agent/surfaces/a2a/app.py
```

## 3. AgentScope 现状对比

| 能力 | design-agent 现状 | AgentScope 现状 | 对齐结论 |
|---|---|---|---|
| A2A server | 生产化 `/a2a`，认证、持久 TaskStore、caller 隔离 | 只有 `examples/a2a/server.py` demo，JSON-RPC 挂在 `/`，无认证，内存 TaskStore | 需要新建兼容面 |
| A2A client | 未作为核心卖点 | `A2AAgent` 已实现 | 可复用 |
| HTTP thread API | `/threads/...` | 主要路由是 `/sessions/...`、`/chat/...` | 需要转发层 |
| 附件 | `/threads/{id}/attachments` | workspace / message block 有能力 | 需要转发层 |
| Agent 指令 | `PUT /api/customizations/prompt` | `/agent` CRUD 中有 `system_prompt` | 需要转发层 |
| Skill | ZIP 上传到本地 `skills/` | `/skill` 库和 `/workspace/skill` | 路径和语义不同，需转发 |
| MCP | TOML 写入 `config/mcp.toml` | `/mcp` 库、`/workspace/mcp` | 路径和语义不同，需转发 |
| 模型配置 | `PUT /api/customizations/model` 写 `.env` | `/credential`、`/model`、session config | 需要映射到 AgentScope credential/session config |
| Nacos | 已实现 Agent 注册、心跳、注销 | 无实现 | 可参考 design-agent，但不能照抄 `/health` 探测 |
| 认证 | A2A/thread 用 caller token；customizations 用 management token | `X-User-ID` 临时 header | 需要兼容两种独立认证 |
| 健康 | `/health` 无认证 | `/health` 依赖 `X-User-ID` | 需要调整或提供兼容健康语义 |
| 费用/进度 | `usage:v1` / `progress:v1` metadata | token 用量已有，metadata 契约未对齐 | 需要新增兼容元数据 |

## 4. 推荐的对齐方案

### 4.1 新增 compatibility surface，不改 AgentScope 内核

建议新增一个独立模块，例如：

```text
src/meerkat/surfaces/design_agent_compat/
```

对外提供与 design-agent 完全一致的路径：

```text
/health
/.well-known/agent-card.json
/a2a
/threads/{thread_id}/messages
/threads/{thread_id}/updates
/threads/{thread_id}/attachments
/threads/{thread_id}/files/{name}
/api/customizations
/admin/customizations
```

内部再转发到 AgentScope 已有服务：

- thread -> AgentScope session / chat service
- attachment -> workspace service
- prompt -> agent `system_prompt`
- skill -> skill / workspace skill service
- MCP -> MCP / workspace MCP service
- model -> credential + session model config
- A2A -> AgentScope agent runtime
- Nacos -> compatibility surface 的生命周期模块

### 4.2 A2A 附件边界（已确认）

design-agent 的 A2A 实现是：

- A2A 只接受 text parts；
- URL、二进制、结构化 parts 会被拒绝；
- 附件通过 HTTP `/threads/{thread_id}/attachments` 上传；
- A2A 输出文件时使用文件 URL artifact。

Meerkat 已确认严格保持这个语义，不把附件塞进 A2A Part。

### 4.3 Nacos 注册粒度

已确认采用方案 1：**一个逻辑 agent 一个对外服务实例**。

含义：

1. 每个垂类智能体独立部署一个实例。
2. 每个实例都暴露同一套 design-agent 兼容路径。
3. 区分不同垂类智能体依靠外部 origin / port / host，不依靠路径里的 agent id。
4. Nacos 中分别注册为不同 `agentName`。
5. 不做同一个进程内的多垂类路由。

### 4.4 附件与 A2A 的衔接

design-agent 的 A2A thread 由：

```text
caller + contextId
```

派生。

源码事实：

- design-agent 不把 `threadId` 写进 task metadata
- 客户端通过文件 artifact URL 获得 `/threads/{thread_id}/files/{name}`
- 这是 design-agent 的既有对接方式

Meerkat 处理：

- 文件交付以 artifact URL 为准
- 可以额外返回 `threadId` metadata 作为可选便利字段
- 该字段不是 design-agent 对齐项
- design-agent 兼容客户端不得依赖它

### 4.5 customization 持久化

对齐 design-agent 语义：

- prompt、skill、MCP、model 都是实例级配置。
- 更新后返回 `restart_required: true`。
- 当前进程继续使用旧配置。
- 重启后，新 session / 新 run 使用新配置。
- 配置必须持久化在实例卷中，容器或进程重启后不丢失。

### 4.6 认证语义

Meerkat 第一期采用 design-agent 的静态 caller token 方案：

```http
Authorization: Bearer <token>
```

要求：

- token 与 caller 一一映射
- caller 作为任务、thread、文件的隔离键
- 缺失或无效 token 返回 401
- 不做匿名 A2A
- 不把 AgentScope 的 `X-User-ID` 直接暴露给 design-agent 客户端

customizations 使用另一套 management token：

```http
Authorization: Bearer <customizations-token>
```

要求：

- 不与 caller token 混用
- `/api/customizations` 始终要求 management token
- `/admin/customizations` 在配置了 management token 时要求同一 token
- 生产部署必须配置 management token

## 5. 已确认决策

R1 的决策统一记录在 `ADR.md`，不在本文件重复展开。

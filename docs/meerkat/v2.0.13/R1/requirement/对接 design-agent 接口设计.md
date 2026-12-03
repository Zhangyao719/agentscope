# Meerkat 对接 design-agent 接口设计（v2.0.13 / R1）

## 1. 背景

Meerkat 基于 AgentScope 2.0 做二次开发，但不按“通用多 Agent 平台”扩展，而是对齐 `design-agent` 的单智能体服务形态。

目标是为每个垂类智能体提供一个独立的、可部署的服务实例，并让这些实例能和 `design-agent` 在同一个 Nacos 中互相发现、互相协作。

## 2. 目标

- 对齐 `design-agent` 的对外接口契约，做到：
  - 路径一致
  - 方法一致
  - 请求/响应结构一致
  - 认证语义一致
  - A2A 方法语义一致
  - 费用与进度元数据一致
- 每个垂类智能体单独一个实例，单独注册 Nacos。
- 在 AgentScope 之上加一层 compatibility surface，不改 AgentScope 内核。
- 保留 AgentScope 作为底座，内部继续复用它的 agent、session、workspace、skill、MCP、credential 能力。

## 3. 已确认的架构决策

R1 的架构决策统一记录在 `ADR.md`，不在本文件重复展开。

| ADR | 结论 |
| --- | --- |
| ADR-001 | 每个垂类智能体单独一个实例，单独注册 Nacos |
| ADR-002 | 对外契约完全对齐 design-agent |
| ADR-003 | A2A 只接受 text parts |
| ADR-004 | `/health` 无认证，`sandbox` 固定为 `agentscope` |
| ADR-005 | 模型配置只影响当前垂类智能体实例，不影响其它实例 |
| ADR-006 | customization 更新返回 `restart_required: true` |
| ADR-007 | A2A 状态消息携带 `usage:v1` 和 `progress:v1` |
| ADR-008 | `threadId` 是 Meerkat 可选扩展，不作为 design-agent 对齐项 |
| ADR-009 | A2A / thread API 使用静态 caller token |
| ADR-010 | customizations 使用独立 management token，不与 caller token 混用 |

## 4. 对外接口范围

### 4.1 健康检查

```http
GET /health
```

要求：

- 无认证
- 返回 design-agent 兼容 JSON
- `sandbox` 固定为 `agentscope`
- 不暴露 AgentScope 内部组件细节

### 4.2 A2A

```http
GET  /.well-known/agent-card.json
POST /a2a
```

支持方法：

```text
SendMessage
SendStreamingMessage
GetTask
ListTasks
SubscribeToTask
CancelTask
```

要求：

- 使用 Bearer caller token
- 请求带 `A2A-Version: 1.0`
- Task 按 caller 隔离
- Task 状态持久化
- streaming 使用 SSE
- push notification 不支持
- `CancelTask` 返回 task-not-cancelable，不虚假取消后台任务
- A2A 输入只接受 text parts
- 附件通过 HTTP API 上传
- A2A 状态消息携带 `usage:v1` 和 `progress:v1` 元数据

### 4.3 HTTP thread API

```http
POST /threads/{thread_id}/messages
GET  /threads/{thread_id}/updates?after=N
POST /threads/{thread_id}/attachments
GET  /threads/{thread_id}/files/{name}
```

要求：

- Bearer caller token
- caller 只能访问自己的 thread
- attachments 落到当前 thread 的 workspace
- 文件下载校验归属和路径安全
- 响应结构与 design-agent 保持一致
- A2A 文件交付以 artifact URL 为准
- Meerkat 可以额外返回 `threadId` metadata 作为可选便利字段，但客户端不得依赖它完成 design-agent 兼容对接

### 4.4 Agent 自定义接口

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

同时提供：

```text
/admin/customizations
```

要求：

- 请求和响应结构与 design-agent 保持一致
- 使用独立的 Bearer management token，不使用 A2A / thread caller token
- `/admin/customizations` 在未配置 management token 时开放，与 design-agent 行为一致
- skill 以 ZIP 上传
- MCP 以 TOML 文本配置
- model 以 `model` / `base_url` / `api_key` 配置
- prompt 写入当前垂类智能体的 Agent 指令
- 内部再映射到 AgentScope 对应能力
- 所有 customization 更新后返回 `restart_required: true`
- 生产部署必须配置 management token

### 4.5 费用与进度元数据

A2A 状态消息必须携带：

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

要求：

- 有模型调用记录的 A2A 状态消息必须带 `usage:v1`
- 首次模型调用前的状态消息可省略 `usage:v1`，也可提供零值快照
- 客户端必须同时接受“省略”和“零值快照”两种形式
- 有工具执行时带 `progress:v1`
- 不公开模型 key、原始异常或内部堆栈
- 该元数据是为飞书费用提示和前端费用展示预留的统一数据源；R1 只交付 A2A metadata 契约，不交付飞书渠道渲染

## 5. Nacos 注册要求

每个垂类智能体实例独立注册：

- 发布 AgentCard
- 注册 `/a2a` endpoint
- 按服务端返回间隔发送心跳
- 正常退出时注销 endpoint
- Nacos 异常不杀死 Agent 服务
- 每个 AgentCard 版本不可变，能力变化时发布新版本

## 6. 非目标

- 不改 AgentScope 内核。
- 不做同一个进程内的多垂类路由。
- 不把附件塞进 A2A Part。
- 不把 AgentScope 原生 API 直接当对外契约。
- 不做和 design-agent 无关的新能力。
- 不把 `threadId` 当作 design-agent 兼容契约的必需字段。

## 7. 验收标准

- `design-agent` 客户端只替换 base URL，即可调用 Meerkat 实例。
- 每个垂类智能体实例都能独立注册到 Nacos。
- A2A 可完成：
  - text `SendMessage`
  - `SendStreamingMessage`
  - `GetTask`
  - `ListTasks`
  - `SubscribeToTask`
- `CancelTask` 返回 task-not-cancelable，后台任务继续运行且结果可查询。
- 附件可通过 `/threads/{thread_id}/attachments` 上传。
- 文件可通过 A2A artifact URL 中的 `/threads/{thread_id}/files/{name}` 路径下载。
- `/health` 无认证并返回 design-agent 兼容结构。
- `PUT /api/customizations/model` 只影响当前垂类智能体实例。
- `PUT /api/customizations/prompt` 只影响当前垂类智能体实例。
- customizations 使用独立 management token，不能被普通 caller token 修改。
- skill、MCP、模型、Agent 指令均可通过 design-agent 兼容接口配置。
- A2A 状态消息包含 `usage:v1` 和 `progress:v1`。
- customization 更新返回 `restart_required: true`。

## 8. 追加需求：MCP / Skills runtime 挂载

本节是对 R1 需求池的追加，不改变既有 design-agent 对外契约。

### 8.1 目标

`/api/customizations/mcp` 与 `/api/customizations/skills/{name}` 不能只做配置持久化。持久化后的 MCP 与 skills 必须在后续 Agent run 中真正生效，供 `ChatService` / Agent runtime 调用。

### 8.2 要求

- MCP TOML 与 skills ZIP 仍按 design-agent 兼容接口接收、校验并持久化。
- 在新 session / 新 run 中，兼容层必须把持久化配置挂载到 AgentScope runtime。
- 挂载必须复用 AgentScope 已有能力，不重新实现一套 runtime：
  - MCP：解析 TOML 为 `MCPClient`，并接入当前实例的 workspace / toolkit。
  - Skills：解压 ZIP 并接入 AgentScope 已有的 skill 加载链路。
- 不要求直接代理到 AgentScope 原生 HTTP 接口；应在兼容层内部调用已有 service / model。
- 配置更新后仍返回 `restart_required: true`。
- 重启或新 session 后，Agent 必须能：
  - 调用 MCP 工具
  - 读取并执行对应 skill instructions

### 8.3 验收标准

- 通过 `/api/customizations/mcp` 写入一个 MCP 配置后，重启或新 session 中，Agent 能实际调用该 MCP 工具。
- 通过 `/api/customizations/skills/{name}` 上传一个 skill 后，重启或新 session 中，Agent 能读取并执行该 skill。
- 不新增一套与 AgentScope 重复的 runtime。
- 不修改 `src/agentscope/` 内核。
- 现有 `tests/meerkat` 继续全部通过。

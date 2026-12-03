# Meerkat R1 架构决策记录（ADR）

## ADR-001：每个垂类智能体单独一个实例

### 背景

Meerkat 需要支撑多个垂类智能体，并让它们在 Nacos 中与 design-agent 互操作。

### 决策

每个垂类智能体独立部署一个实例，并在 Nacos 中注册为独立 `agentName`。

### 被否决方案

- 同一个进程内挂多个垂类智能体，再用路径或请求体区分。
- 做一个总网关，把多个垂类智能体注册成同一个 AgentCard。

### 原因

- design-agent 的对外路径本身没有 `agentId`。
- 单实例单注册能保持路径完全一致。
- 避免把多租户路由耦合进 A2A 契约。

### 后果

- 新增垂类智能体时，需要新增一个部署实例。
- 每个实例只服务一个垂类智能体。

---

## ADR-002：对外契约完全对齐 design-agent

### 背景

Meerkat 需要和不同框架的 agent 在同一个 Nacos 中互相协作。

### 决策

新增 design-agent compatibility surface，对外暴露与 design-agent 完全一致的路径、方法、请求、响应和认证语义。

### 被否决方案

- 直接暴露 AgentScope 原生 API。
- 只做能力等价，不改路径。

### 原因

- 不同框架的 agent 只有在契约一致时才能互换调用。
- 改 AgentScope 内核会增加后续升级成本。

### 后果

- AgentScope 原生 API 继续保留，但不作为对外契约。
- 需要维护一层 compatibility surface。

---

## ADR-003：A2A 只接受 text parts

### 背景

design-agent 的 A2A 实现明确拒绝 URL、二进制和结构化 parts。

### 决策

Meerkat 的 A2A 输入只接受 `ROLE_USER` 的 text parts。

### 被否决方案

- 在 A2A 中直接支持附件 Part。
- 把附件转成内部 message block 后再交给 AgentScope。

### 原因

- 保持和 design-agent 的行为一致。
- 避免客户端依赖 Meerkat 私有扩展。

### 后果

- 附件必须通过 HTTP `/threads/{thread_id}/attachments` 上传。
- A2A 输出文件时使用文件 URL artifact。

---

## ADR-004：`/health` 无认证

### 背景

design-agent 的 `/health` 不要求登录。

### 决策

Meerkat 的 `/health` 也不要求认证，并返回 design-agent 兼容结构：

```json
{
  "ok": true,
  "sandbox": "agentscope",
  "nacos": {
    "registered": true,
    "error": null
  }
}
```

### 被否决方案

- 沿用 AgentScope 的 `X-User-ID` 认证。
- 返回 AgentScope 内部组件健康详情。

### 原因

- 健康检查需要给 Nacos 和运维系统直接探测。
- 对外契约不应暴露内部实现。

### 后果

- Meerkat 不在 `/health` 上做 caller 隔离。
- `sandbox` 固定为 `agentscope`。

---

## ADR-005：模型配置作用于当前垂类智能体实例

### 背景

AgentScope 原生支持会话级模型配置，但 design-agent 的 customization API 是实例级配置。

### 决策

`PUT /api/customizations/model` 只影响当前垂类智能体实例，不影响其它实例。

### 被否决方案

- 全局模型配置，影响所有垂类智能体实例。
- 每个会话单独配置模型，不做实例级默认值。

### 原因

- Meerkat 的部署形态是单垂类智能体单实例。
- 实例级默认值更贴近 design-agent 契约。
- 会话级模型切换可以保留为 AgentScope 内部能力。

### 后果

- 每个实例需要维护自己的默认模型配置。
- 当前正在运行的 run 不做模型热切换。

---

## ADR-006：customization 更新返回 `restart_required: true`

### 背景

design-agent 的 prompt、skill、MCP、model 配置更新后需要重启进程才生效。

### 决策

Meerkat 对外保持同样语义：

- 更新成功后返回 `restart_required: true`
- 当前进程继续使用旧配置
- 重启后，新 session / 新 run 使用新配置

### 被否决方案

- 立即热更新所有配置。
- 只对模型返回 `restart_required`，其它配置立即生效。

### 原因

- 保持接口行为一致。
- 避免同一个进程内出现新旧配置混用。

### 后果

- 运维必须把 customization 持久化在实例卷中。
- 更新配置后需要安排重启。

---

## ADR-007：A2A 状态消息携带 `usage:v1` 和 `progress:v1`

### 背景

费用提示和工具进度需要跨框架互通。

### 决策

A2A 状态消息必须携带：

```text
urn:design-agent:a2a:usage:v1
urn:design-agent:a2a:progress:v1
```

### 被否决方案

- 只在飞书消息里提示费用。
- 用自定义 metadata key。

### 原因

- `usage:v1` 是 design-agent 已验证的费用契约。
- `progress:v1` 是工具进度的现成契约。
- 统一 metadata 可以被飞书、Web console 和 A2A client 复用。

### 后果

- 有模型调用记录的 A2A 状态消息必须填充 usage 元数据。
- 首次模型调用前的状态消息可省略 usage，也可提供零值快照。
- 有工具执行时要填充 progress 元数据。
- 不公开模型 key、原始异常或内部堆栈。

---

## ADR-008：A2A task metadata 可选返回 `threadId`

### 背景

A2A 只接受 text parts，附件必须走 HTTP thread API。design-agent 本身不把 `threadId` 写进 task metadata，客户端通过文件 artifact URL 获得 thread 路径。

### 决策

Meerkat 可以额外在 A2A task metadata 返回 `threadId`，作为可选便利字段。

### 被否决方案

- 把 `threadId` 定义为 design-agent 对齐契约。
- 让客户端自行派生 `caller + contextId` 的哈希。

### 原因

- design-agent 兼容客户端不应依赖 Meerkat 私有扩展。
- 文件 artifact URL 已经是 design-agent 的既有对接方式。
- `threadId` 只作为可选便利字段，不破坏兼容性。

### 后果

- 客户端可以继续只用 artifact URL。
- 若客户端读取 `threadId`，服务端必须保证它与 caller 绑定，防止越权。
- Specs 阶段不得把 `threadId` 写成必需对接字段。

---

## ADR-009：A2A 和 thread API 采用静态 caller token

### 背景

design-agent 使用 Bearer caller token，并把 token 映射为 caller 身份。

### 决策

Meerkat 第一期采用同样的静态 token 方案：

```http
Authorization: Bearer <token>
```

要求：

- token 与 caller 一一映射
- caller 作为任务、thread、文件的隔离键
- 缺失或无效 token 返回 401
- 不做匿名 A2A

### 被否决方案

- 直接沿用 AgentScope 的 `X-User-ID`
- 第一期引入 JWT 或企业 SSO

### 原因

- 保持与 design-agent 兼容。
- 先打通最小可用链路，后续再升级认证。

### 后果

- token 需要由运维配置。
- AgentScope 的临时认证不直接暴露给 design-agent 客户端。

---

## ADR-010：customizations 使用独立 management token

### 背景

design-agent 的 customizations 接口使用独立 management token，不使用 A2A / thread 的 caller token。

### 决策

Meerkat 保持同样的认证边界：

- customizations 使用独立 Bearer management token
- 不与 caller token 混用
- `/api/customizations` 始终要求 management token
- `/admin/customizations` 在配置了 management token 时要求同一 token
- 生产部署必须配置 management token

### 被否决方案

- 允许所有 caller 修改实例级配置。
- 复用 A2A caller token 作为管理凭证。

### 原因

- customization 是实例级配置面，不属于普通 caller 权限。
- 与 design-agent 的认证归属保持一致。

### 后果

- 需要为每个实例配置独立 management token。
- 普通 caller token 不能修改 prompt、skill、MCP、model。

---

## ADR-011：A2A 复用 AgentScope ChatService 与 session event log

### 决策

A2A executor 注入 FastAPI app，复用 thread 层的 session 映射逻辑，调用
`ChatService.run()`，并从 AgentScope message bus 的 replay log 采集模型和
工具事件。

### 原因

- 避免 A2A echo 假实现。
- 不新增模型调用、事件采集或进度子系统。
- `caller + contextId` 到 session 的映射与 thread API 保持一致。

### 后果

- A2A reply 来自持久化的 AgentScope assistant message。
- usage 元数据来自真实 `MODEL_CALL_START` / `MODEL_CALL_END`。
- progress 元数据来自真实 tool call 事件，但 R1 只在 run 后汇总。

---

## ADR-012：customizations 使用实例目录持久化

### 决策

prompt、MCP TOML、model 配置和 skill ZIP 保存在
`price_table_path.parent / "customizations"`。model 配置只保存 credential id；
`api_key` 通过 AgentScope credential storage 保存。

### 原因

- design-agent customization 是实例级配置，必须跨重启生效。
- 现有 AgentScope credential storage 已提供密钥存储能力。
- 文件持久化足够小，直接映射现有 API 数据，不需要新子系统。

### 后果

- 新 app 实例启动时读取实例目录并重建 `/api/customizations` 状态。
- `api_key` 不进入 HTTP 响应、`app.state` 或 model 配置文件。
- prompt/model 在每次 chat run 前写回 AgentScope agent/session 配置。
- MCP/skill 文件仅持久化与展示，运行时挂载留待后续版本。
  - 备注：此边界已被 ADR-011 与 MCP / Skills runtime mounting follow-up
    取代；ADR-012 仅保留原始持久化决策历史。

---

## ADR-013：同 thread 使用跨进程文件锁

### 决策

Meerkat 为每个 `(thread_id, owner)` 在实例目录下创建一个 advisory lock
文件。Windows 使用 `msvcrt.locking`，Unix 使用 `fcntl.flock`，阻塞获取在
`asyncio.to_thread` 中执行。HTTP thread API 与 A2A executor 共用该锁。

### 原因

- 标准库已提供跨平台 OS advisory lock。
- 锁文件随实例目录共享，可支持多个 app 进程服务同一实例。
- 不需要新增依赖或新的锁服务。

### 后果

- 锁文件由操作系统在进程退出或崩溃时释放。
- AgentScope `ChatService` 内部的 message bus session 锁继续保留。

---

## ADR-014：AgentScope 使用统一内部运行用户

### 决策

Meerkat 定义 `AGENTSCOPE_USER_ID = "meerkat"`，所有 AgentScope
agent/session/message/chat/credential 调用都使用该内部用户。外部 caller
只作为 MeerkatStore、A2A task 和 thread workspace 的归属键。

### 原因

- model credential 存储在内部用户下，才能被同一运行用户的
  `ChatService.run()` 解析。
- 外部 caller 是兼容层身份，不应要求 AgentScope 为每个 caller 复制一份
  agent/credential。
- 归属隔离仍在 MeerkatStore 中完成，不依赖 AgentScope user id。

### 后果

- 不同 caller 可以共享同一个内部 AgentScope agent，但彼此的 thread/task/
  文件仍由 MeerkatStore 隔离。
- prompt/model 应用到内部用户下的 agent/session。
- credential 与 session `chat_model_config` 的 user id 保持一致。

---

## ADR-011：MCP / Skills 通过 WorkspaceService 挂载 runtime

### 背景

design-agent 兼容层已能持久化 MCP TOML 与 skills ZIP，但 AgentScope runtime 尚未消费这些配置。

### 决策

通过 AgentScope 已有 `WorkspaceService`、`MCPClient`、workspace skill 加载链路，在 `ensure_thread()` 创建 session 后、`ChatService.run()` 前挂载 MCP 与 skills。

### 被否决方案

- 修改 `LocalWorkspaceManager` 私有默认值
- 直接改 `ChatService` / Agent runtime
- 自研 MCP / skill runtime

### 原因

- 不修改 `src/agentscope/`
- 复用现有 workspace 生命周期与后端隔离
- HTTP thread 与 A2A 共用同一挂载点
- 保持 design-agent 兼容接口不变

### 后果

- 每个 session 创建时执行一次挂载
- 需要避免重复挂载同名 MCP / skill
- Managed Deep Agents 专属 `owner = "user"` / `connection` 语义不在 R1 支持

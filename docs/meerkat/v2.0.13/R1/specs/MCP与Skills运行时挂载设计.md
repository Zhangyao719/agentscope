# MCP 与 Skills 运行时挂载设计

## 1. 意图

Meerkat 的 design-agent 兼容层已经能接收并持久化 MCP TOML 与 skills ZIP，但这些配置目前不会进入 AgentScope runtime。目标是在不改 `src/agentscope/` 的前提下，把持久化配置真正挂到新 session / 新 run 的 workspace 中，使 Agent 可以调用 MCP 工具并读取 skills instructions。

## 2. 目标

- 通过 `/api/customizations/mcp` 写入的 MCP，在新 session / 新 run 中可被 Agent 调用。
- 通过 `/api/customizations/skills/{name}` 上传的 skill，在新 session / 新 run 中可被 Agent 读取并执行。
- 复用 AgentScope 已有的 `WorkspaceService`、`MCPClient`、workspace skill 加载链路。
- 保持 design-agent 兼容接口不变。
- 保持 `restart_required: true` 语义不变。
- 不修改 `src/agentscope/`。

## 3. 非目标

- 不新增一套 MCP runtime。
- 不新增一套 skill runtime。
- 不直接代理到 AgentScope 原生 HTTP 接口。
- 不做跨垂类智能体共享配置。
- 不支持 design-agent 中与 Managed Deep Agents 相关的 `owner = "user"` / `connection` 语义；本层只处理本实例可用的 HTTP / SSE / stdio MCP。

## 4. 方案比较

### 方案 A：改 `LocalWorkspaceManager` 默认值

在 `create_meerkat_app()` 时读取 customizations，并把 MCP / skills 塞进 workspace manager 的 `default_mcps` / `skill_paths`。

- 优点：一次挂载，后续 workspace 自动继承。
- 缺点：
  - 依赖具体 workspace manager 的私有实现。
  - 对 Docker / E2B / sandbox 等后端不通用。
  - 需要改动 wrapper 与 manager 的耦合，容易破坏现有 AgentScope 生命周期。

### 方案 B：每个新 session 时通过 `WorkspaceService` 挂载

在 `ensure_thread()` 创建 AgentScope session 后，立即：

1. 解析 `customizations/mcp.toml` 为 `MCPClient`
2. 调用 `workspace.add_mcp(...)`
3. 读取 `customizations/skills/*.zip`
4. 调用 `WorkspaceService.install_skill(...)` 或 `workspace.add_skill_archive(...)`

- 优点：
  - 复用 AgentScope 通用 workspace 接口。
  - 后端无关，兼容 Local / Docker / E2B / sandbox。
  - 不依赖 workspace manager 私有字段。
  - 每个垂类实例独立生效。
- 缺点：
  - 每个 session 创建时要做一次挂载。
  - 需要避免重复挂载同名 MCP / skill。

### 方案 C：直接改 `ChatService` / Agent runtime

把 MCP / skills 直接注入 `ChatService` 或 Agent 对象。

- 优点：生效最快。
- 缺点：
  - 侵入 AgentScope 核心。
  - 容易绕过 workspace 的权限、容量、生命周期和后端隔离。

## 5. 选型

采用 **方案 B**。

理由：

- AgentScope 已经有完整的 workspace 挂载能力。
- Meerkat 的要求是“实例级配置在新 session 生效”，不是“全局默认 workspace”。
- 不改 AgentScope 内核，符合当前 ADR-002。
- 后端无关，未来从 LocalWorkspace 换到 Docker / sandbox 时不需要重写兼容层。

## 6. 详细设计

### 6.1 MCP 挂载

输入：

```toml
[servers.example]
transport = "http"
url = "https://example.com/mcp"
timeout = 30
```

或：

```toml
[servers.example]
transport = "stdio"
command = ["python", "-m", "example_mcp"]
```

处理：

1. 读取 `customizations/mcp.toml`。
2. 解析 `[servers.<name>]`。
3. 支持：
   - `http`
   - `sse`
   - `stdio`
4. 转换成 AgentScope `MCPClient`：
   - HTTP / SSE -> `HttpMCPConfig`
   - stdio -> `StdioMCPConfig`
5. 对已存在的同名 MCP 跳过，避免重复挂载。
6. 调用 `workspace.add_mcp(...)`。

不做：

- 不解析 `owner`
- 不解析 `connection`
- 不支持 Managed Deep Agents 专属连接语义

### 6.2 Skills 挂载

输入：

```text
customizations/skills/<name>.zip
```

处理：

1. 读取所有 `customizations/skills/*.zip`。
2. 校验 ZIP 已在 customizations API 层完成。
3. 对每个 ZIP：
   - 生成异步字节流
   - 调用 `WorkspaceService.install_skill(..., archive_format="zip", name=<skill>)`
4. 对已存在的同名 skill 跳过，避免重复挂载。
5. 挂载后 Agent 通过 AgentScope 原生 skill loader 读取 `SKILL.md`。

### 6.3 挂载时机

在 `ensure_thread()` 创建 AgentScope session 后、`ChatService.run()` 前执行。

A2A 和 HTTP thread 共用同一个 `ensure_thread()`，因此两条入口共享同一挂载逻辑。

### 6.4 重复挂载策略

- MCP：按 `name` 判断，已存在则跳过。
- Skills：按 skill 名称判断，已存在则跳过。
- 不做版本比对；R1 以“实例级配置 + restart_required”为边界。
- 用户更新配置后仍返回 `restart_required: true`，新进程 / 新 session 生效。

## 7. 安全边界

- ZIP 解压交给 AgentScope `WorkspaceService.install_skill()`，不自行解包。
- MCP 配置只允许 `http` / `sse` / `stdio`。
- 不透传不明字段。
- 不支持 `owner = "user"` / `connection`。
- 不把 secrets 写入响应或日志。
- 不修改 `src/agentscope/`。

## 8. 验收标准

1. 写入一个 HTTP MCP 后，新 session 中 `workspace.list_mcps()` 能看到该 MCP。
2. 上传一个 skill 后，新 session 中 `workspace.list_skills()` 能看到该 skill。
3. `ChatService.run()` 前挂载完成。
4. A2A 与 HTTP thread 共用同一挂载逻辑。
5. 不修改 `src/agentscope/`。
6. 不引入新依赖。
7. `tests/meerkat` 全部通过。

## 9. 后续可选项

如果以后要支持版本化 skill / MCP 热更新，可在 customizations 文件中增加 hash 或版本字段，并在挂载前做 diff。R1 不做。

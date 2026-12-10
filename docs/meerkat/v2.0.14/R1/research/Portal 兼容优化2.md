# Portal 兼容优化 2 调研（v2.0.14 / R1 后续）

> 调研时间：2026-12-10
> 对应需求：`docs/meerkat/v2.0.14/R1/requirement/Portal 兼容优化2.md`

## 1. 现状结论

Portal 的「Agent 定制化」与 Console 的对应能力目前分属三条不同链路：

| 栏 | Portal 现状 | Console 现状 | 定稿目标 |
| --- | --- | --- | --- |
| Agent Instruction | 写 `prompt.txt`，run 前回写 Agent | 直接改 `AgentData.system_prompt` | 同一份 Agent 记录 |
| MCP | 写 `mcp.toml`，run 前挂载缺失项 | 直接管理 session 级 workspace MCP | 保留 `mcp.toml` 作为 A2A / Thread 附加配置 |
| Model | 写 `model.json` + 固定凭证 | session 级模型配置 + 凭证库 | 保留 `model.json` 作为 A2A / Thread 全局配置 |

## 2. Agent Instruction

### 2.1 当前链路

```text
Portal PUT /api/customizations/prompt
→ data/customizations/prompt.txt
→ A2A / Thread run 前 apply_customizations()
→ 读取 prompt.txt，回写 AgentData.system_prompt
```

Console 的 Agent 编辑页走 `PATCH /agent/{agent_id}`，直接更新
`AgentData.system_prompt`。两边最终都会落到 Agent 记录，但中间多了一份
`prompt.txt`，且 Portal 的回写只发生在 A2A / Thread run 前，Console 的修改
不会反向同步到 `prompt.txt`。

### 2.2 统一可行性

- `AgentData.system_prompt` 是普通字符串字段，Console 与 Meerkat 均可直接读写。
- Meerkat 已有单 Agent 约束：`list_agents(AGENTSCOPE_USER_ID)` 必须恰好返回一条。
- 统一后 Portal 的 `GET / PUT / DELETE prompt` 可直接映射到该字段。
- `prompt.txt` 与 `apply_customizations()` 的 prompt 分支可删除。
- Portal 写入时应重新读取最新 Agent，只更新 `system_prompt`，避免用旧整包
  AgentRecord 覆盖 Console 同时修改的其它字段。

## 3. MCP

### 3.1 当前链路

```text
Portal PUT /api/customizations/mcp
→ data/customizations/mcp.toml
→ A2A / Thread run 前 mount_runtime()
→ parse_mcp_config() 解析 TOML
→ 只添加 workspace 中不存在的 MCP，同名跳过，删除不卸载
```

Console 的 workspace MCP 页直接调用：

```text
GET    /workspace/mcp
POST   /workspace/mcp
DELETE /workspace/mcp/{mcp_name}
```

最终操作的是某个 agent/session 的 workspace MCP 列表。

### 3.2 关键架构事实

- AgentScope 的 MCP 声明按 `(agent_id, session_id)` 分区。
- 同一 Agent 的不同 session 可以有不同的 MCP 列表。
- 从未修改过的 session 会继承服务启动时的 `default_mcps`。
- 一旦 session 修改过 MCP，声明会写入该 session 自己的 workspace 状态。
- Console 的 `/workspace/mcp` 必须传 `agent_id` 和 `session_id`。
- `/api/customizations` 没有 `session_id`，因此无法天然对应“某个 Console
  session 的 MCP 列表”。
- 现有 Meerkat TOML 只覆盖 `transport`、`url`、`timeout`、`command` 等字段，
  不能无损表达 Console `MCPClient` 的完整字段，例如 `headers`、`args`、
  `cwd`、`is_stateful`、`enable_tools` 等。

### 3.3 定稿方案

不将 Portal MCP 与 Console workspace MCP 统一。

保留：

```text
mcp.toml = Meerkat A2A / Thread 兼容层的实例级附加 MCP 配置
```

语义：

- Portal GET 返回 `meerkat_customization_status.mcp` 缓存。
- Portal PUT 校验 TOML 后同步更新缓存与 `mcp.toml`。
- Portal DELETE 清空缓存与 `mcp.toml`。
- A2A / Thread run 前直接读取 `mcp.toml`。
- 新 session 先继承 `default_mcps`，再追加 `mcp.toml` 中缺失的 MCP。
- 同名 MCP 跳过，不覆盖。
- 从 `mcp.toml` 删除某项后，已有 session 不卸载。
- Console workspace MCP 与 `mcp.toml` 不互相同步。
- 手工修改 `mcp.toml` 时，Portal GET 可能显示缓存旧值，但后续 A2A /
  Thread run 会按文件内容挂载。

### 3.4 边界

- `/api/customizations` 是公开的可信内网入口。
- `mcp.toml` 可配置 stdio MCP，因此该入口具备影响服务端进程启动的能力。
- 部署方必须保证服务端口只暴露给可信网络。
- 本轮不扩展 TOML schema，也不做 workspace MCP 反向渲染或全量替换。

## 4. Model

### 4.1 当前链路

```text
Portal PUT /api/customizations/model
→ data/customizations/model.json
→ 固定 credential id: meerkat-model
→ A2A / Thread run 前 apply_customizations()
→ 把 chat_model_config 写进当前 session
```

Console 的模型配置在 session 创建时写入 `SessionConfig.chat_model_config`，
凭证本体存于 credential 存储。

### 4.2 架构事实

- `AgentData` 中没有模型字段；模型是 session 级配置。
- `ChatModelConfig` 必须包含：
  - `type`
  - `credential_id`
  - `model`
  - `model_class`
  - `parameters`
- `OpenAICredential` 包含：
  - `api_key`
  - `organization`
  - `base_url`
- `credential_id` 用于指向 credential 存储中的具体凭证。
- `OpenAICredential.name` 只是凭证显示名，不参与模型调用。
- 当前 Meerkat 固定使用：
  - credential `id = meerkat-model`
  - credential `name = Meerkat model`
  - config `type = openai_credential`

### 4.3 定稿方案

保留：

```text
model.json = Meerkat A2A / Thread 的实例级全局模型配置
```

Portal 继续可编辑：

- `model`
- `base_url`
- `api_key`

`model.json` 保存：

```json
{
  "type": "openai_credential",
  "model": "deepseek-flash",
  "base_url": "https://api.deepseek.com",
  "credential_id": "meerkat-model"
}
```

API Key 不写入 `model.json`，只写入 credential 存储。

A2A / Thread 每次 run 前生成：

```python
ChatModelConfig(
    type="openai_credential",
    credential_id="meerkat-model",
    model=<model.json:model>,
    model_class="",
    parameters={},
)
```

`fallback_chat_model_config` 本轮不配置，保持为 `None`。

### 4.4 生效时机

- Model 修改后，所有 A2A / Thread session 在下一次 run 前统一刷新。
- 已有 session 和新建 session 都使用当前 `model.json` 与当前 credential。
- 正在运行中的请求不中途切换模型。
- 不与 Console session 模型配置互相同步。

### 4.5 无配置行为

如果 `model.json` 不存在，或缺少 `model` / `credential_id`：

- Thread 返回明确错误，建议 `503`。
- A2A 任务进入 failed 状态。
- 校验发生在创建 session / thread 之前。
- 校验失败时不创建新 session / thread，也不修改已有 session。
- 不回落隐藏默认模型。

### 4.6 Provider 边界

- 固定 `openai_credential` 支持 OpenAI-compatible endpoint。
- 当前 DeepSeek 通过 OpenAI-compatible `base_url` 接入，满足生产需求。
- 不支持原生 provider 选择。
- 如果未来要接 Gemini、Anthropic、Zhipu 等原生 credential，需要扩展
  provider 选择和凭证字段。

## 5. Portal 契约

Portal 依然通过 OpenAPI operationId 代理 `/api/customizations`。因此：

- 路由路径不变。
- HTTP 方法不变。
- 响应 schema 不变。
- operationId 不变。
- Model 仍返回 `model` 与 `base_url`，不返回 API Key。

## 6. 已确认的设计决策

1. Agent Instruction 直接对齐 `AgentData.system_prompt`。
2. MCP 保留 `mcp.toml`，作为 A2A / Thread 附加配置，不与 Console 统一。
3. MCP 挂载保持追加式，不做全量替换。
4. Model 保留 `model.json`，作为 A2A / Thread 全局配置。
5. Model 继续使用固定 `openai_credential` 与 `meerkat-model` 凭证。
6. Model 修改后，所有 A2A / Thread session 在下一次 run 前统一刷新。
7. `fallback_chat_model_config` 本轮不配置。
8. 无可用 Model 配置时返回明确错误。

## 7. 结论

1. Agent Instruction：直接复用 Agent 记录，删除 `prompt.txt`。
2. MCP：保留 `mcp.toml`，继续为 A2A / Thread 追加挂载，不与 Console 统一。
3. Model：保留 `model.json`，继续由 Portal 配置模型 ID、Base URL、API Key，
   并在每次 A2A / Thread run 前刷新当前 session。

整体改动仍可控制在 Meerkat 兼容层内，不需要修改 `src/agentscope/` 内核。
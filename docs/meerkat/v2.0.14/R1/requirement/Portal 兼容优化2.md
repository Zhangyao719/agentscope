# Portal 兼容优化 2（v2.0.14 / R1 后续）

## 1. 背景

「Portal 兼容优化1」已完成并上线，Skill 与 Console 的 workspace 已统一。
但 Agent Instruction、MCP、Model 三栏仍存在平行配置或语义不一致：

1. Agent Instruction 仍写 `data/customizations/prompt.txt`，再在 A2A / Thread
   run 前回写到 Agent 记录，和 Console 直接编辑 `AgentData.system_prompt`
   不是同一份事实源。
2. MCP 写 `data/customizations/mcp.toml`，A2A / Thread run 前只做“缺失项
   挂载”。该行为需要被明确定义为 A2A / Thread 兼容层的专用附加配置，
   而不是与 Console workspace MCP 统一的事实源。
3. Model 写 `model.json` 和固定 `meerkat-model` 凭证，run 前覆盖当前
   session 的模型配置。该行为需要被明确定义为 Meerkat 实例级全局配置，
   而不是与 Console session 模型配置统一的事实源。

## 2. 目标

- Agent Instruction：Portal 与 Console 直接读写同一份
  `AgentData.system_prompt`，不保留 `prompt.txt`。
- MCP：保留 `mcp.toml` 作为 Meerkat A2A / Thread 兼容层的实例级附加
  MCP 配置；Portal 读写仅作用于该文件，不与 Console workspace MCP 同步。
- Model：保留 `model.json` 与固定 `meerkat-model` 凭证，作为 Meerkat
  A2A / Thread 的实例级全局模型配置；修改后，所有 A2A / Thread session
  在下一次 run 前统一使用当前配置。
- 继续保持 Portal 路由、方法、operationId 与成功响应 schema 不变。

## 3. 需求

### 3.1 Agent Instruction 统一

**要求：**

- `GET /api/customizations` 的 `prompt` 字段读取当前唯一 Agent 的
  `AgentData.system_prompt`。
- `PUT /api/customizations/prompt` 直接更新该 Agent 记录的
  `system_prompt`，不再写 `prompt.txt`。
- `DELETE /api/customizations/prompt` 等价于把 `system_prompt` 清空，
  保持现有 Portal 语义。
- Console 修改系统提示词后，Portal 读取结果立即一致；反向亦然。
- 退役 `prompt.txt` 及 `apply_customizations()` 中的 prompt 分支。
- Portal 保存提示词时必须重新读取最新 Agent 记录，只更新
  `system_prompt`，不得基于 GET 时拿到的旧整包 AgentRecord 回写。
- Portal 与 Console 同时修改 Agent 时，接受 last-write-wins。

### 3.2 MCP 保留 A2A / Thread 专用配置

**要求：**

- `GET /api/customizations` 的 `mcp` 字段读取
  `app.state.meerkat_customization_status.mcp` 缓存。
- 服务启动时通过 `_load_status()` 读取一次 `mcp.toml` 并填充缓存。
- `PUT /api/customizations/mcp` 先用 `parse_mcp_config()` 校验 TOML；
  校验失败时不修改缓存或文件。校验通过后在 `_customization_lock` 内：
  1. 更新 `meerkat_customization_status.mcp`；
  2. 写入 `data/customizations/mcp.toml`。
- `DELETE /api/customizations/mcp` 在 `_customization_lock` 内：
  1. 将 `meerkat_customization_status.mcp` 置空；
  2. 将 `mcp.toml` 写为空文件。
- 每次 A2A / Thread run 前，`mount_runtime()` 直接读取 `mcp.toml` 并解析。
- 挂载语义保持追加式：
  1. 新 A2A / Thread session 先继承服务启动配置的 `default_mcps`；
  2. 再将 `mcp.toml` 中当前 session 缺失的 MCP 追加进去；
  3. 同名 MCP 已存在时跳过，不覆盖；
  4. 从 `mcp.toml` 删除某项后，已有 session 不卸载该项；
  5. 已有 session 的 MCP 声明保持不变。
- Console 的 session 级 workspace MCP 与 `mcp.toml` 不互相同步。
- `mcp.toml` 的正式修改入口是 Portal API；手工修改文件时，Portal GET
  可能继续显示缓存旧值，但后续 A2A / Thread run 会按文件内容挂载。
- `/api/customizations` 是公开的可信内网入口；`mcp.toml` 可配置 stdio
  MCP，部署方必须保证服务端口只暴露给可信网络。

### 3.3 Model 保留 A2A / Thread 全局配置

**要求：**

- `GET /api/customizations` 的 `model.model` 读取
  `meerkat_customization_status.model.model` 缓存；
  `model.base_url` 读取对应缓存字段。
- `PUT /api/customizations/model` 继续接受：
  - `model`：模型 ID；
  - `base_url`：OpenAI-compatible endpoint；
  - `api_key`：凭证密钥。
- `PUT /api/customizations/model` 校验通过后在 `_customization_lock` 内：
  1. 更新固定 `OpenAICredential`：
     - `id = meerkat-model`
     - `name = Meerkat model`
     - `api_key = body.api_key`
     - `base_url = body.base_url`
  2. 更新 `meerkat_customization_status.model`
  3. 写入 `data/customizations/model.json`，字段固定为：
     - `type = openai_credential`
     - `model = body.model`
     - `base_url = body.base_url`
     - `credential_id = meerkat-model`
- `DELETE /api/customizations/model` 不提供；现有 Portal 契约没有该操作。
- `api_key` 不写入 `model.json`，也不通过 `GET /api/customizations` 回显。
- 每次 A2A / Thread run 前，读取当前 `model.json`，并把当前 session 的
  `chat_model_config` 刷新为：
  - `type = openai_credential`
  - `credential_id = model.json 中的 credential_id`
  - `model = model.json 中的 model`
  - `model_class = ""`
  - `parameters = {}`
- 该刷新对新建 session 和已有 session 均生效。
- 正在运行中的请求不中途切换模型；修改在下一次 run 前生效。
- `fallback_chat_model_config` 本轮不配置，保持为 `None`。
- 如果 `model.json` 不存在、字段不完整，或 credential 不存在：
  1. Thread 返回明确错误，建议 `503`；
  2. A2A 任务进入 failed 状态，错误信息明确；
  3. 校验发生在创建 session / thread 之前；
  4. 校验失败时不创建新 session / thread，也不修改已有 session；
  5. 不回落到隐藏默认模型。
- 本轮只支持 OpenAI-compatible endpoint；不新增 provider 选择。
- Model 不与 Console session 模型配置互相同步。
- `model.json` 是展示与配置快照；运行时权威凭证数据在
  `meerkat-model` credential 中。Portal API 是唯一正式写入口，
  `model.json` 与 credential 必须成对更新。

## 4. 非目标

- 不在 Portal 中新增 provider、credential name 或模型选择字段。
- 不把 Console 的凭证管理界面复制到 Portal。
- 不为单个 Agent 引入“实例级强制模型”新概念。
- 不将 Portal MCP 与 Console workspace MCP 统一。
- 不将 Portal Model 与 Console session 模型配置统一。
- 不支持 fallback 模型配置。
- 不修改 `src/agentscope/` 内核。
- 不改变 Portal 前端或后端。
- 不处理与这三栏无关的其它问题。

## 5. 已定稿决策

1. `mcp.toml` 保留，作为 Meerkat A2A / Thread 兼容层的实例级附加 MCP
   配置；不与 Console workspace MCP 统一。
2. MCP GET 使用 `meerkat_customization_status` 缓存，不改为每次读文件。
3. MCP 挂载保持追加式：同名跳过，不覆盖，不卸载已有 session MCP。
4. `model.json` 与固定 `meerkat-model` 凭证保留，作为 Meerkat
   A2A / Thread 的实例级全局模型配置。
5. Model 修改后，所有 A2A / Thread session 在下一次 run 前统一刷新。
6. Model 使用固定 `openai_credential` 和固定 `meerkat-model` 凭证。
7. `fallback_chat_model_config` 本轮不配置。
8. 无可用模型配置时返回明确错误，不回落隐藏默认模型。

## 6. 验收标准

1. Console 修改系统提示词后，Portal 读取结果一致，无需重启。
2. Portal 修改系统提示词后，Console Agent 记录同步更新，无需重启。
3. Portal GET MCP 返回 `meerkat_customization_status.mcp` 缓存值。
4. Portal PUT MCP 校验通过后，缓存与 `mcp.toml` 同步更新；校验失败时
   两者均不变。
5. Portal DELETE MCP 后，缓存为空，`mcp.toml` 为空文件。
6. A2A / Thread run 前读取 `mcp.toml`，并对当前 session 追加缺失 MCP；
   同名跳过，不覆盖，不卸载已有 MCP。
7. Portal GET Model 返回当前模型 ID 与 Base URL，不返回 API Key。
8. Portal PUT Model 后，`model.json` 与固定 `meerkat-model` 凭证同步更新。
9. A2A / Thread 每次 run 前读取当前 `model.json`，并刷新当前 session 的
   `chat_model_config`。
10. 修改 Model 后，已有 A2A / Thread session 在下一次 run 前使用新配置。
11. 无可用 Model 配置时，Thread 与 A2A 返回明确错误，不创建 session / thread，
    不回落隐藏默认模型。
12. `pytest tests/meerkat -q` 全部通过。
13. 本需求的存储边界变更记录到 `v2.0.14/R1/ADR.md`。
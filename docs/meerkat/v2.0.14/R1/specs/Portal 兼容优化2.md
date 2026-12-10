# Portal 兼容优化 2 设计（v2.0.14 / R1 后续）

对应需求：`docs/meerkat/v2.0.14/R1/requirement/Portal 兼容优化2.md`
对应调研：`docs/meerkat/v2.0.14/R1/research/Portal 兼容优化2.md`

## 1. 背景

Portal「Agent 定制化」目前有三条状态链路：

- Agent Instruction 写 `prompt.txt`，A2A / Thread run 前再回写 Agent。
- MCP 写 `mcp.toml`，run 前只做追加挂载。
- Model 写 `model.json`，run 前覆盖当前 session 的模型配置。

本设计把这三条链路按定稿边界重排：

1. Agent Instruction 与 Console 同源。
2. MCP 继续作为 A2A / Thread 兼容层专用附加配置。
3. Model 继续作为 Meerkat A2A / Thread 的实例级全局配置。

## 2. 目标

- Portal 与 Console 直接读写同一份 `AgentData.system_prompt`。
- MCP 保留 `mcp.toml`，继续作为 A2A / Thread 的实例级附加配置。
- Model 保留 `model.json` 与固定 `meerkat-model` 凭证，所有 A2A /
  Thread session 在下一次 run 前统一刷新为当前配置。
- Portal 的路由、方法、operationId、成功响应 schema 全部不变。
- 不修改 `src/agentscope/` 内核。

## 3. 非目标

- 不把 Portal MCP 与 Console workspace MCP 统一。
- 不把 Portal Model 与 Console session 模型配置统一。
- 不支持 fallback 模型。
- 不新增 provider 选择。
- 不改 Portal 前端或后端。
- 不处理与本三栏无关的问题。

## 4. 方案选择

### 4.1 Agent Instruction

**方案 A：继续用 `prompt.txt`，run 前回写 Agent。**
存在双事实源，Console 改动不会回流，Portal 读取也可能滞后。结论：不采用。

**方案 B：Portal 直接读写 `AgentData.system_prompt`。**
同一份存储，双向立即一致。结论：采用。

### 4.2 MCP

**方案 A：把 `mcp.toml` 统一到 workspace MCP。**
会引入 session 选择、反向渲染、全量替换、失败恢复和字段丢失问题。结论：不采用。

**方案 B：保留 `mcp.toml`，作为 A2A / Thread 专用附加配置。**
边界清晰，实现稳定，符合“实例级附加 MCP”的定位。结论：采用。

### 4.3 Model

**方案 A：把 Portal Model 与 Console session 模型配置同源。**
需要选择“最近 session”或引入实例级模型概念，复杂且语义不稳。结论：不采用。

**方案 B：保留 `model.json`，作为 A2A / Thread 全局配置。**
保持现有 run 前刷新行为，所有 session 下一次 run 统一使用当前配置。结论：采用。

## 5. 总体设计

### 5.1 Agent Instruction 直连 Agent 记录

`CustomizationStatus.prompt` 不再来自 `prompt.txt`，也不进运行时缓存：

- `GET /api/customizations`：
  1. 解析当前唯一 Agent；
  2. 读取 `AgentData.system_prompt`；
  3. 直接填入响应 `prompt` 字段。
- `PUT /api/customizations/prompt`：
  1. 在 `_customization_lock` 内重新读取最新 Agent 记录；
  2. 只更新 `system_prompt`；
  3. `upsert_agent()` 写回。
- `DELETE /api/customizations/prompt`：
  1. 在 `_customization_lock` 内重新读取最新 Agent 记录；
  2. 把 `system_prompt` 置为空字符串；
  3. `upsert_agent()` 写回。

写入时禁止用 GET 时拿到的旧 `AgentRecord` 整包回写，避免覆盖 Console
同时修改的其它字段。

Portal 与 Console 同时修改 Agent 时，接受 last-write-wins。

`prompt.txt` 与 `apply_customizations()` 的 prompt 分支退役。

### 5.2 MCP 继续作为 A2A / Thread 附加配置

`mcp.toml` 保留，Portal 只管理这份文件：

- `GET /api/customizations` 读取 `meerkat_customization_status.mcp` 缓存。
- 服务启动时 `_load_status()` 读一次 `mcp.toml` 并填充缓存。
- `PUT /api/customizations/mcp`：
  1. 先 `parse_mcp_config()` 校验；
  2. 校验失败时缓存和文件都不变；
  3. 校验通过后在 `_customization_lock` 内更新缓存并写文件。
- `DELETE /api/customizations/mcp`：
  1. 在锁内置空缓存；
  2. 把 `mcp.toml` 写为空文件。
- A2A / Thread run 前继续由 `mount_runtime()` 读 `mcp.toml` 并追加挂载。

挂载语义不变：

1. 新 session 先继承 `default_mcps`。
2. 再追加 `mcp.toml` 中当前 session 缺失的 MCP。
3. 同名已存在则跳过，不覆盖。
4. 从 `mcp.toml` 删除某项不卸载已有 session。
5. Console workspace MCP 与 `mcp.toml` 不互相同步。

### 5.3 Model 作为 A2A / Thread 全局配置

`model.json` 与固定 `meerkat-model` credential 保留，语义为 Meerkat
A2A / Thread 的实例级全局模型配置。

#### 5.3.1 ChatModelConfig 与 credential 的关系

`ChatModelConfig` 只保存模型调用所需的“配置引用”：

```text
ChatModelConfig
├── type
├── credential_id
├── model
├── model_class
└── parameters
```

真正的凭证数据保存在 credential 存储里：

```text
OpenAICredential
├── api_key
├── base_url
└── organization
```

因此：

- `model` 来自 `model.json`。
- `api_key` 和 `base_url` 来自 `credential_id` 对应的 `OpenAICredential`。
- `ChatModelConfig` 本身不保存 API Key。
- `ChatModelConfig` 本身也不保存 Base URL。
- `model.json` 里的 `base_url` 只用于 Portal 展示和配置一致性校验，
  实际模型调用以 credential 为准。

#### 5.3.2 Portal PUT Model

`PUT /api/customizations/model` 继续接受：

- `model`
- `base_url`
- `api_key`

处理流程：

1. 校验 `model` 和 `api_key` 非空。
2. 在 `_customization_lock` 内：
   1. 更新固定 `OpenAICredential`：
      - `id = meerkat-model`
      - `name = Meerkat model`
      - `api_key = body.api_key`
      - `base_url = body.base_url`
   2. 更新 `meerkat_customization_status.model`
   3. 写入 `model.json`，保存：
      - `type = openai_credential`
      - `model`
      - `base_url`
      - `credential_id = meerkat-model`

#### 5.3.3 A2A / Thread run 前刷新

每次 A2A / Thread run 前：

1. 读取当前 `model.json`；
2. 生成：

```python
ChatModelConfig(
    type="openai_credential",
    credential_id="meerkat-model",
    model=<model.json:model>,
    model_class="",
    parameters={},
)
```

3. 将该配置写入当前 session 的 `SessionConfig.chat_model_config`；
4. 已有 session 和新建 session 都执行该刷新；
5. 正在运行中的请求不中途切换模型，修改在下一次 run 前生效；
6. `fallback_chat_model_config` 保持 `None`。

如果 `model.json` 缺失、字段不完整，或 credential 不存在：

- Thread 返回 `503`；
- A2A 任务进入 failed 状态；
- 校验发生在创建 session / thread 之前；
- 校验失败时不创建新 session / thread，也不修改已有 session；
- 不回落隐藏默认模型。

### 5.4 `apply_customizations()` 保留模型分支

该函数当前负责：

1. 把 `prompt.txt` 回写 Agent；
2. 把 `model.json` 写进当前 session。

本设计后：

- prompt 分支退役；
- model 分支保留；
- 函数继续在 A2A / Thread run 前被调用；
- MCP 仍由 `mount_runtime()` 负责。

为保持最小改动，函数名可以不改。

## 6. 数据与兼容性

1. **Agent Instruction**
   - 旧 `prompt.txt` 退役。
   - 上线时可直接忽略该文件，不需要迁移；Agent 记录已是最终事实源。
2. **MCP**
   - `mcp.toml` 继续使用，现有语义不变。
   - 手工改文件时，Portal GET 可能显示缓存旧值，但 run 会按文件内容挂载。
3. **Model**
   - `model.json` 继续使用。
   - 新 session 和已有 session 在下一次 run 前统一使用当前文件内容。
   - `model.json` 与 `meerkat-model` credential 必须成对更新。
4. **Portal 契约**
   - 路由、方法、operationId、成功响应 schema 不变。
   - `prompt`、`mcp`、`model` 字段仍是原结构。
   - `api_key` 仍不回显。

## 7. 测试与验收

- Agent Instruction：
  - GET 读取 Agent 记录；
  - PUT 只更新 `system_prompt`；
  - DELETE 清空该字段；
  - Console 修改后 Portal 立即可见。
- MCP：
  - GET 返回缓存；
  - PUT 校验失败时缓存与文件都不变；
  - PUT 成功后缓存与文件同步；
  - DELETE 后缓存与文件均为空；
  - run 前仍按文件追加挂载。
- Model：
  - GET 返回当前模型 ID 与 Base URL，不返回 API Key；
  - PUT 后 `model.json` 与固定 credential 同步更新；
  - A2A / Thread 每次 run 前刷新当前 session 的 `chat_model_config`；
  - 修改 Model 后，已有 session 在下一次 run 前使用新配置；
  - 缺失或非法配置返回明确错误，且不创建 session / thread；
  - 不写 `fallback_chat_model_config`。
- 回归：`pytest tests/meerkat -q`。

## 8. 风险与边界

1. MCP / Model 与 Console 不同源，这是本轮明确决策，不是实现缺陷。
2. Model 是实例级全局配置，修改会影响所有 A2A / Thread session 的下一次
   run。
3. `mcp.toml` 可配置 stdio MCP，服务端口必须只暴露给可信内网。
4. `model.json` 只支持 OpenAI-compatible endpoint，不支持原生 provider。
5. `model.json` 是展示与配置快照，运行时权威凭证数据在
   `meerkat-model` credential 中；Portal API 是唯一正式写入口。

## 9. 结论

本设计把 Agent Instruction 拉回 Agent 原生记录，同时把 MCP 和 Model
明确固定为 A2A / Thread 兼容层专用配置。改动集中在 Meerkat 兼容层，
不触碰 AgentScope 内核。
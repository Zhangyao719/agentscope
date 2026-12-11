# Portal A2A 匿名免鉴权调试（v2.0.14 / R1 后续）

## 1. 背景

Portal「运行实例 A2A 调试台」调用 `product-definition-moat` 时返回：

```text
目标实例拒绝了认证，请检查 A2A Token 及其权限。
```

排查结论：

1. Meerkat 实例的 A2A 要求 Bearer caller token，直接调用不带 token 会返回 401。
2. Portal 判断是否需要认证的依据是 AgentCard 的 `securityRequirements`。
3. Meerkat 当前 AgentCard 没有声明 `securityRequirements`，Portal 因此认为不需要认证，调试台不会提示输入临时 Token。
4. Portal 裸调实例后被 401，统一显示成“目标实例拒绝了认证”。
5. Portal 的 target 配置中也没有 `product-definition-moat` 的 `a2a_token`。

线上调试需要一种可控的免鉴权模式，参考 `E:\projects\design-agent` 的
`A2A_ALLOW_ANONYMOUS` 实现。

## 2. 目标

- 新增 `MEERKAT_A2A_ALLOW_ANONYMOUS` 开关，默认 `false`。
- 默认关闭时保持现有 Bearer 鉴权，不改变生产安全边界。
- 开启后允许 Portal A2A 调试台在不填 Token 的情况下调用实例。
- 匿名模式语义与 design-agent 对齐：
  - 所有 A2A 客户端统一使用 `a2a-anonymous` 身份；
  - AgentCard 不声明 `securitySchemes` / `securityRequirements`；
  - 匿名客户端可 `SendMessage`、`SendStreamingMessage`、`GetTask`、`ListTasks`；
  - A2A 结果文件可匿名下载；
  - 普通 Thread API 仍要求 caller token；
  - `a2a-` 线程前缀保留给适配器，普通 Thread API 不能创建；
  - 旧的 authenticated A2A task / 文件不会暴露给匿名身份。
- 保持 Portal 路由、方法、operationId 和成功响应 schema 不变。
- 不修改 `src/agentscope/` 内核。

## 3. 需求

### 3.1 配置开关

- 新增环境变量：`MEERKAT_A2A_ALLOW_ANONYMOUS`。
- 默认值：`false`。
- 只接受大小写不敏感的 `true` / `false`；其它值启动时报错。
- `MeerkatConfig` 新增 `a2a_allow_anonymous: bool = False`。

### 3.2 A2A 鉴权行为

默认模式（`false`）：

- A2A 继续要求 `Authorization: Bearer <caller-token>`。
- AgentCard 声明 bearer `securitySchemes` 和 `securityRequirements`。
- 未带 token 或 token 错误返回 401。

匿名模式（`true`）：

- 所有 A2A 请求统一使用 `a2a-anonymous` 身份，包括携带 token 的请求。
- AgentCard 不输出 `securitySchemes` / `securityRequirements`。
- Portal 调试台不再要求 Token。
- 匿名身份可查询、订阅彼此的匿名任务并下载结果文件。
- 之前由 authenticated caller 创建的任务仍按 owner 隔离，匿名身份不可见。

### 3.3 普通 Thread API 边界

- `/threads/{thread_id}/messages`、`attachments`、`updates` 仍要求 caller token。
- 普通 Thread API 不允许创建 `a2a-` 前缀线程，返回 404。
- 文件下载仅在匿名模式且线程以 `a2a-` 开头时允许匿名访问；其它线程仍要求 token。

### 3.4 Portal 调试

- 生产环境设置 `MEERKAT_A2A_ALLOW_ANONYMOUS=true` 并重启后端。
- Portal 的 A2A 调试台应能直接发送消息，不再提示 Token。
- 若 Nacos 已发布旧版本 Card，需要递增 `MEERKAT_A2A_VERSION` 后重启，让 Portal 获取新 Card。

## 4. 非目标

- 不修改 Portal 前端或后端。
- 不为 Portal 配置静态 `a2a_token`。
- 不把匿名模式扩展到普通 Thread API。
- 不新增 A2A 文件 artifact 枚举能力。
- 不修改 AgentScope 内核。

## 5. 验收标准

1. 默认配置下 A2A 未带 token 返回 401，AgentCard 声明 bearer security。
2. 匿名模式下 A2A 未带 token 可完成 `SendMessage`。
3. 匿名模式下 `GetTask` / `ListTasks` 可用。
4. 匿名模式 AgentCard 不包含 `securitySchemes` / `securityRequirements`。
5. 匿名模式可下载 A2A 结果文件；普通 Thread 文件仍要求 token。
6. 普通 Thread API 不能创建 `a2a-` 前缀线程。
7. 旧的 authenticated A2A task / 文件不会被匿名身份读取。
8. `pytest tests/meerkat -q` 全部通过。
9. 生产环境开启匿名模式后，Portal A2A 调试台发送消息成功。

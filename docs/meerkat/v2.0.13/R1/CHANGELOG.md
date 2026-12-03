# Meerkat R1 CHANGELOG

## Added

- A2A 接入 AgentScope `ChatService.run()`，返回持久化的 AgentScope reply。
- A2A 维护 `caller + contextId` 到 thread / AgentScope session 的持久映射。
- A2A usage 从真实 `MODEL_CALL_START` / `MODEL_CALL_END` 事件计算。
- A2A progress 复用 AgentScope tool call 事件。
- customizations 在实例目录中持久化 prompt、MCP TOML、model 配置和 skill ZIP。
- MCP runtime 在每次 chat run 前挂载持久化的 MCP TOML。
- Skills runtime 在每次 chat run 前挂载持久化的 skill ZIP。
- prompt 在每次 chat run 前写回 AgentScope agent 的 `system_prompt`。
- model/credential id 在每次 chat run 前写回 session 的 `chat_model_config`。
- AgentScope storage/session/chat/credential 统一使用内部 `AGENTSCOPE_USER_ID = "meerkat"`；外部 caller 仅用于 MeerkatStore/task/thread 隔离。
- 同 thread 使用 Windows `msvcrt` / Unix `fcntl` advisory file lock，HTTP 和 A2A 共用。
- model `api_key` 存入 AgentScope credential storage；实例配置只保存 credential id。
- 附件重名返回 409，避免静默覆盖。
- 超长 thread id 的磁盘目录使用短 hash，避免 legacy Windows 路径限制。
- 新增 `examples/agent_service/meerkat_main.py`，把 `create_app()` 和 `create_meerkat_app()` 串成可部署服务。
- 新增 `meerkat_config_from_env()`，从环境变量读取 A2A、token、Nacos、价格表和汇率配置。

## Changed

- `/api/customizations` 启动时加载实例目录中的持久化配置。
- 坏价格表条目按未定价调用处理，不再抛出异常。
- 非有限数字和布尔价格条目也按未定价调用处理。
- model customization 的 credential、状态和文件写入在同一个串行边界内执行。

## Fixed

- A2A 不再把用户输入直接 echo 为回复。
- Nacos 生命周期改为包装 AgentScope 自定义 lifespan，注册任务不再被 FastAPI 忽略。
- A2A usage 在 replay log 被裁剪时回退到 AgentScope reply 的 usage，保留 token 与费用统计。
- customization 不再因进程重启丢失。
- model `api_key` 不再被静默丢弃，也不会出现在响应或实例配置文件中。
- A2A task store 不再把 thread id 误映射为 session id。

## Known Issues

- A2A tool progress 在 run 完成后汇总，不是实时流式进度。
- live Nacos 3.3 已在 RTX4090 验证注册、心跳和 `/health` 状态；公网 A2A 入口仍依赖 frp 服务端放行端口。
- model customization 当前以 OpenAI-compatible credential 保存密钥；非 OpenAI-compatible provider 需要后续映射。
- Managed Deep Agents 专属 `owner = "user"` / `connection` 语义在 R1 不支持。

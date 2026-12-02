# Meerkat R1 CHANGELOG

## Added

- A2A 接入 AgentScope `ChatService.run()`，返回持久化的 AgentScope reply。
- A2A 维护 `caller + contextId` 到 thread / AgentScope session 的持久映射。
- A2A usage 从真实 `MODEL_CALL_START` / `MODEL_CALL_END` 事件计算。
- A2A progress 复用 AgentScope tool call 事件。
- customizations 在实例目录中持久化 prompt、MCP TOML、model 配置和 skill ZIP。
- model `api_key` 存入 AgentScope credential storage；实例配置只保存 credential id。
- 附件重名返回 409，避免静默覆盖。
- 超长 thread id 的磁盘目录使用短 hash，避免 legacy Windows 路径限制。

## Changed

- `/api/customizations` 启动时加载实例目录中的持久化配置。
- 坏价格表条目按未定价调用处理，不再抛出异常。

## Fixed

- A2A 不再把用户输入直接 echo 为回复。
- customization 不再因进程重启丢失。
- model `api_key` 不再被静默丢弃，也不会出现在响应或实例配置文件中。

## Known Issues

- Meerkat 外层同 thread 锁是进程内 `asyncio.Lock`；多进程部署前必须换成共享锁。AgentScope `ChatService` 内部仍有 message bus session 锁。
- A2A tool progress 在 run 完成后汇总，不是实时流式进度。
- live Nacos 3.3 互操作尚未验证；现有测试覆盖注册、心跳、注销和错误路径。
- model customization 当前以 OpenAI-compatible credential 保存密钥；非 OpenAI-compatible provider 需要后续映射。

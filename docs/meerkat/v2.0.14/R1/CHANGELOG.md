# Meerkat v2.0.14 R1 CHANGELOG

## Added

- 跟随上游升级到 AgentScope `2.0.14dev`，合并 upstream 更新，包含 model、formatter、workspace、MCP、tool 等修复。
- Portal Skill 管理与 Console workspace 统一：customizations skills 直接投影到 workspace，Portal 与 Console 读取同一份数据。
- Portal Agent Instruction 与 Console `AgentData.system_prompt` 同源。
- Model 作为 A2A / Thread 实例级全局配置：`model.json` + 固定 `meerkat-model` credential，run 前刷新当前 session。
- A2A 匿名免鉴权开关 `MEERKAT_A2A_ALLOW_ANONYMOUS`，支持 Portal A2A 调试台免 Token 调试；默认关闭。
- 多 Agent 部署支持：三个 Agent 共用 Redis 容器，按 logical DB `0/1/2` 隔离。
- Web Console `crypto.randomUUID` polyfill，支持内网 HTTP 非 secure context。
- 新增线上更新 runbook、多 Agent 部署说明、Portal 兼容优化文档和 ADR-001 至 ADR-004。

## Changed

- Portal MCP 保留 `mcp.toml`，作为 A2A / Thread 实例级附加配置；挂载保持追加式，不与 Console workspace MCP 同步。
- Portal Model 不与 Console session 模型配置同步；修改会影响所有 A2A / Thread session 的下一次 run。
- Portal Skill PUT 改为 add-if-absent：同名返回 409，不再覆盖，避免产生 `name (1)`。
- `RedisStorage` 连接参数从环境变量读取；`AGENTSCOPE_REDIS_DB` 必填，缺失或非法时启动失败。
- RTX 部署从单 Agent 扩展为三 Agent：后端 `8766/8767/8768`，Console `5173/5174/5175`，Redis DB `0/1/2`。

## Fixed

- A2A `ReplyFinishedReason.LENGTH` 不再被当作失败，作为可交付结果处理。
- Console 在内网 HTTP 下发送消息因 `crypto.randomUUID` 缺失而静默失败；已覆盖前端源码和依赖内部调用。
- Portal A2A 调试台因 AgentCard 未声明 security 导致裸调 401；默认模式补充 bearer security，匿名模式可选。
- Portal prompt 双事实源问题；改为直接读写 Agent 记录，避免旧整包覆盖。
- Model 配置缺失或 credential 不存在时不再静默回落，返回明确错误且不创建 session / thread。
- 多 Agent 共用 Redis DB 导致数据互见；按 logical DB 隔离。
- 部署文档中 `caller_tokens` 格式写反、缺少线上更新章节的问题。

## Known Issues

- A2A 匿名模式所有客户端共享 `a2a-anonymous` task/file 空间，仅建议在可信内网启用。
- Model 仅支持 OpenAI-compatible endpoint，不支持 fallback 模型和原生 provider 选择。
- MCP / Model 与 Console session 级配置不同步，这是本轮明确决策。
- Redis logical DB 共享实例级故障域和备份；`FLUSHALL` 会清空三个 Agent 的数据。
- 工具审批仍取决于 session 的 `permission_mode`；已有 channel session 不会自动继承 Channel 新模式，需要单独 PATCH 或重建会话。
- 完整 `pytest tests` 未作为本轮验收项，本轮回归范围为 `tests/meerkat`。

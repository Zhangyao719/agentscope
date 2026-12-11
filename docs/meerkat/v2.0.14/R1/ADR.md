# v2.0.14 / R1 ADR

## ADR-001: 将 customizations skills 迁移到 workspace 作为唯一来源

**状态：** 已接受

**日期：** 2026-12-09

### 背景上下文

Console 将 skills 保存为解包后的 workspace 目录。Portal 在
`data/customizations/skills/` 下保存了另一份 ZIP 压缩包副本，并在每次运行
前挂载它们。这两个存储之间不共享读取、写入或删除语义。

`LocalWorkspace.add_skill()` 没有覆盖操作。上传同名但内容不同的 skill 时会
生成 `name (1)`，而只使用 slug 的 customizations 路由无法管理该条目。如果在
customizations 层面采用先 remove 再 install 的顺序，还可能在 remove 成功但
install 失败时造成数据丢失窗口。

兼容面会被挂载两次：`/api/customizations` 是公开的 Portal/design-agent 契约，
而 `/admin/customizations` 则由 management token 保护。

### 决策

1. Workspace 是 Portal 和 Console 唯一的 skill 持久化层。
2. `/api/customizations` 通过 `workspace.list_skills()` 读取 skills，并通过
   `workspace_service.install_skill()` 或 `workspace.remove_skill()` 写入；它
   不再扫描或写入 `data/customizations/skills/` 下的 ZIP 文件。
3. Portal PUT 采用 add-if-absent。如果名称已存在，返回 409；不要移除并重新
   安装该 skill。
4. DELETE 先检查 skill 是否存在；如果不存在，返回 404。
5. 保持 route paths、HTTP methods、operationId 和成功响应 schema 不变。继续
   对 Portal 保持 `/api/customizations` 公开，并继续让
   `/admin/customizations` 由 management token 保护。
6. 移除 `mount_skills()`；`mount_runtime()` 只继续负责 MCP 挂载。

对于当前的 `LocalWorkspaceManager`，管理写入可以直接通过带空 session id 的
`(user_id, agent_id)` 解析 workspace。如果部署以后切换到 Docker、E2B 或其他
remote workspace manager，管理写入必须在 `lease_workspace()` 内执行，并且
必须在发布前重新评审。

### 影响与后果

- Portal 和 Console 展示相同的 skills，因为二者读取同一个 workspace。
- Portal 不再按名称覆盖已有的 customizations ZIP。重复名称会被 409 拒绝，
  避免产生 Portal 路由无法删除的 `name (1)` 条目。
- 公开的 `/api/customizations` 契约在部署层面保持不变，但其写入效果变成了
  直接修改 workspace。部署方必须继续将服务端口视为 trusted-network
  interface。
- `data/customizations/skills/` 不做迁移即退役，因为当前生产目录为空。如果
  其他实例中已有 ZIP 文件，必须先使用 `install_skill()` 导入一次，再退役该
  目录。
## ADR-002: Portal customizations 存储边界

**状态：** 已接受

**日期：** 2026-12-10

### 背景上下文

Portal 兼容优化1 已把 skills 统一到 workspace。剩余三项配置需要明确边界：

- Agent Instruction 曾通过 `prompt.txt` 间接回写 Agent。
- MCP 通过 `mcp.toml` 追加挂载到 A2A / Thread。
- Model 通过 `model.json` 与固定 credential 初始化 A2A / Thread session。

### 决策

1. Agent Instruction 的唯一事实源是 `AgentData.system_prompt`。
2. Portal prompt API 直接读写该字段；`prompt.txt` 退役。
3. `mcp.toml` 保留为 Meerkat A2A / Thread 的实例级附加 MCP 配置。
4. MCP 挂载保持追加式：同名跳过、不覆盖、不卸载已有 session。
5. `model.json` 与固定 `meerkat-model` credential 保留，作为 Meerkat
   A2A / Thread 的实例级全局模型配置。
6. Model 配置在每次 A2A / Thread run 前刷新当前 session。
7. MCP 与 Model 均不与 Console 的 session 级配置同步。
8. `fallback_chat_model_config` 本轮不配置。

### 影响与后果

- Portal 与 Console 的系统提示词保持同源。
- Portal 的 MCP 和 Model 是兼容层专用配置，不改变 Console 的会话级状态。
- Model 修改会影响所有 A2A / Thread session 的下一次 run。
- 无可用模型配置时，请求在创建 session / thread 前失败。

## ADR-003: A2A 匿名免鉴权调试开关

**状态：** 已接受

**日期：** 2026-12-11

### 背景上下文

Portal A2A 调试台通过 AgentCard 的 `securityRequirements` 判断是否需要认证。
Meerkat 的 A2A 实际要求 Bearer caller token，但 AgentCard 未声明 security，
导致 Portal 不提示 Token、裸调实例后被 401。

### 决策

1. 新增 `MEERKAT_A2A_ALLOW_ANONYMOUS`，默认 `false`。
2. 默认模式保持 Bearer 鉴权，AgentCard 声明 bearer security。
3. 匿名模式所有 A2A 客户端统一使用 `a2a-anonymous` 身份。
4. 匿名模式 AgentCard 不声明 `securitySchemes` / `securityRequirements`。
5. 匿名文件访问仅限 `a2a-` 前缀线程。
6. 普通 Thread API 仍要求 caller token，且不能创建 `a2a-` 前缀线程。
7. 旧 authenticated A2A task / 文件按 owner 隔离，匿名身份不可见。

### 影响与后果

- Portal 调试台可以在匿名模式下免 Token 调用 A2A。
- 匿名模式所有 A2A 客户端共享 task/file 空间，必须只在可信网络启用。
- 普通 Thread API 的安全边界不变。

## ADR-004: 多 Agent 共用一个 Redis 实例，按 logical DB 隔离

**状态：** 已接受

**日期：** 2026-12-11

### 背景上下文

同一台 RTX 上要再部署两个独立的 Meerkat / AgentScope Agent。三个 Agent 都是
宿主机进程，各自有独立的后端、Web Console、A2A endpoint 和 Nacos `agentName`。

`examples/agent_service/main.py` 把 `RedisStorage` 硬编码为 `localhost:6379`，
默认使用 logical DB `0`。Meerkat 固定 `AGENTSCOPE_USER_ID = "meerkat"`，并要求数据库
中当前用户恰好一个 Agent。多个 Agent 共用同一个 logical DB，会互相看到 agent、
session、credential 和 MCP 数据，直接破坏 Meerkat 的单 Agent 约束。

### 决策

1. 三个 Agent 共用现有的 `meerkat-agentscope-redis` 容器，每个 Agent 独占一个
   logical DB：`product-definition-moat` 用 `db 0`，`technical-concept-agent` 用
   `db 1`，`triz-agent` 用 `db 2`。
2. `RedisStorage` 的连接参数从环境变量读取。`AGENTSCOPE_REDIS_DB` 必填，缺失、
   非整数或不在 `0 <= db <= 15` 时服务启动失败，不回落到 `db=0`。解析逻辑放在
   `examples/agent_service/redis_config.py`，不修改 `src/agentscope/` 内核。
3. Redis 容器由唯一一个 `start-redis.sh` 启动，各 Agent 的 `start.sh` 只检查
   Redis 是否在运行。开机自启只保留一条 crontab 入口，由 `start-all.sh` 串行编排。
4. Web Console 以 `--strictPort` 启动，端口被占用时直接失败。
5. 以后如果启用 `RedisMessageBus`，必须传入同一个 Agent 对应的 `db`。

### 被否决的方案

- **每个 Agent 一个 Redis 容器**：故障域和备份完全独立，但多两个容器、端口、
  数据卷和内存占用，当前单机三 Agent 的规模不值得。需要独立备份、独立故障域
  或独立权限时再升级到这个方案。
- **同一个 logical DB，靠 namespace 隔离**：例如每个 Agent 使用不同的
  `AGENTSCOPE_USER_ID` 或 key prefix。Meerkat 的用户空间是写死的常量，单 Agent
  约束也依赖它，改动面大且容易引入跨 Agent 可见性。
- **Redis Cluster**：基本不支持 `SELECT db`，与 logical DB 方案不兼容；当前 RTX
  是单机 Redis 7，不属于本次目标。

### 影响与后果

- 部署改动小：只有一个 Redis 容器，三个 Agent 只差 `AGENTSCOPE_REDIS_DB` 和端口。
- logical DB 只是 keyspace 隔离，不隔离内存、CPU、连接数和故障域。Redis 故障会
  同时影响三个 Agent，一个 Agent 的 Redis 负载也可能影响其它两个。
- 备份是实例级：`BGSAVE` / AOF 包含三个 Agent 的数据，无法按 Agent 独立备份或
  恢复，备份校验必须分别检查 `db 0`、`db 1`、`db 2`。
- `FLUSHALL` 会清空三个 Agent 的数据，属于高危操作。
- `AGENTSCOPE_REDIS_DB` 必填意味着升级现有实例之前必须先补
  `AGENTSCOPE_REDIS_DB=0`，否则现有 Agent 会启动失败。
- 以后如果要按 Agent 独立备份或扩到多机，需要迁移到独立 Redis 实例，logical DB
  编号不能直接沿用。

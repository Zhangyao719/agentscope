# 多 Agent 部署与 Redis 隔离需求（v2.0.14 / R1 后续）

## 1. 背景

当前 RTX4090 上已经部署了一个 Meerkat / AgentScope 垂类 Agent：

- AgentScope 后端运行在宿主机进程，端口 `8766`；
- Web Console 运行在宿主机进程，端口 `5173`；
- Redis 使用独立容器 `meerkat-agentscope-redis`，绑定 `127.0.0.1:6379`；
- Redis 同时承载该 Agent 的持久化数据，key 前缀为 `agentscope:user:meerkat:*`。

现在需要在同一台 RTX 上额外部署两个独立的垂类 Agent。三个 Agent 均沿用当前形态：宿主机进程，不放进容器。每个 Agent 仍然是独立 Meerkat 实例，拥有独立的：

- Agent 身份；
- 后端端口；
- Web Console 端口；
- `data/`、`logs/`、`workspaces/`；
- `meerkat.env`；
- caller token / management token；
- Nacos `agentName`；
- 飞书应用凭证。

本次三个 Agent 固定为：

| 展示名 | Nacos agentName | 后端端口 | Web Console 端口 | Redis DB |
| --- | --- | --- | --- | --- |
| 产品定义护城河 | `product-definition-moat` | 8766 | 5173 | 0 |
| 技术概念专家 | `technical-concept-agent` | 8767 | 5174 | 1 |
| TRIZ 技术攻关专家 | `triz-agent` | 8768 | 5175 | 2 |

Nacos 前端页面里的 `agentName` / `displayName` 是 Nacos 侧字段。当前 `product-definition-moat` 展示正常，新增 Agent 按同一方式配置：

- 在 Nacos 控制台把 `technical-concept-agent` 的 `displayName` 配成 `技术概念专家`；
- 在 Nacos 控制台把 `triz-agent` 的 `displayName` 配成 `TRIZ 技术攻关专家`；
- Meerkat 注册代码只发送 `agentName`，不发送 `displayName`，也不新增 `MEERKAT_A2A_DISPLAY_NAME` 之类的字段。

当前代码里 `RedisStorage` 硬编码为 `localhost:6379`，默认使用 logical DB `0`。如果三个 Agent 直接共用同一个 Redis logical DB，会因为 Meerkat 固定 `AGENTSCOPE_USER_ID = "meerkat"` 而互相看到 agent / session / credential / MCP 数据，破坏 Meerkat 的单 Agent 约束。

## 2. 目标

- 三个独立 Agent 可以在同一台 RTX 上同时运行。
- 三个 Agent 共享一个物理 Redis 容器，减少 Redis 实例数量。
- 三个 Agent 的 Redis 数据在 keyspace 层面互相隔离。
- 不修改 `src/agentscope/` 内核。
- 不改变现有单 Agent 部署的对外行为。
- 部署、启动、备份、排障方式保持可操作。

## 3. 现状

### 3.1 当前项目 Redis 用法

当前生产入口 `examples/agent_service/main.py` 使用：

```python
storage = RedisStorage(
    host="localhost",
    port=6379,
)
```

消息总线使用：

```python
message_bus=InMemoryMessageBus()
```

也就是：

- `RedisStorage` 使用 Redis 做持久化；
- 当前没有启用 `RedisMessageBus`；
- `RedisStorage` 支持 `db` 参数；
- `RedisMessageBus` 也支持 `db` 参数，但当前未启用。

### 3.2 当前 RTX 部署

当前 RTX 上与 AgentScope 相关的 Redis 是：

```text
容器：meerkat-agentscope-redis
镜像：redis:7
端口：127.0.0.1:6379 -> 6379
持久化：redis-server --appendonly yes
数据卷：meerkat-agentscope-redis:/data
```

当前后端是宿主机进程，连接 `127.0.0.1:6379`。

RTX 上还存在其它业务容器，但它们没有连接这个 Redis，也不属于本次改造范围。

### 3.3 关键约束

- Meerkat 固定 `AGENTSCOPE_USER_ID = "meerkat"`。
- Meerkat 的 `_agent_id()` 要求数据库中当前用户恰好只有一个 Agent。
- 因此多个 Meerkat Agent 不能共用同一个 Redis logical DB。
- Redis logical DB 是 keyspace 隔离，不是资源、故障域、备份或权限隔离。
- Redis Cluster 基本不支持 `SELECT db`，logical DB 方案不适用于 Cluster。

## 4. 方案

### 4.1 方案 A：一个 Redis 容器，每个 Agent 一个 logical DB

```text
meerkat-agentscope-redis
├── product-definition-moat → db 0
├── technical-concept-agent → db 1
└── triz-agent → db 2
```

优点：

- 只需要一个 Redis 容器；
- 资源开销小；
- 代码改动小；
- 当前 RTX 单机部署最合适。

缺点：

- 共享内存、CPU、连接数、AOF/RDB、故障域；
- `FLUSHALL` 会清空所有 logical DB；
- 备份是实例级，不是每个 Agent 独立一份。

### 4.2 方案 B：每个 Agent 一个独立 Redis 容器

```text
agent-a-redis
agent-b-redis
agent-c-redis
```

优点：

- 独立故障域；
- 独立备份；
- 独立恢复；
- 独立权限。

缺点：

- 多两个 Redis 容器；
- 多端口、多数据卷、多份内存；
- 运维成本更高。

### 4.3 方案 C：一个 Redis，同一个 logical DB，靠 namespace 隔离

例如每个 Agent 使用不同的 `AGENTSCOPE_USER_ID` 或 key prefix。

不推荐：

- 当前 Meerkat 的 `AGENTSCOPE_USER_ID` 是写死的常量；
- Meerkat 的单 Agent 约束依赖这个用户空间；
- 需要修改多处代码，且容易引入跨 Agent 可见性问题。

### 4.4 方案 D：Redis Cluster / 云 Redis

- Redis Cluster 基本不支持 `SELECT db`；
- 需要改用独立实例或 key prefix；
- 当前 RTX 是单机 Redis 7 容器，不属于本次目标。

## 5. 需求

### 5.1 部署形态

三个 Agent 均使用宿主机进程，不使用容器：

```text
RTX4090
├── meerkat-agentscope-redis（唯一 Redis 容器）
├── product-definition-moat 后端 / Console
├── technical-concept-agent 后端 / Console
└── triz-agent 后端 / Console
```

### 5.2 Redis 隔离

采用方案 A：

- 继续使用现有 `meerkat-agentscope-redis` 容器；
- 不再新增 Redis 容器；
- `product-definition-moat` 使用 `db = 0`；
- `technical-concept-agent` 使用 `db = 1`；
- `triz-agent` 使用 `db = 2`；
- 每个 Agent 的 `RedisStorage` 必须显式传入自己的 `db`；
- 如果以后启用 `RedisMessageBus`，也必须传入同一个 Agent 对应的 `db`。

### 5.3 配置要求

`examples/agent_service/main.py` 不得继续硬编码 Redis 连接参数，改为从环境变量读取：

```text
AGENTSCOPE_REDIS_HOST
AGENTSCOPE_REDIS_PORT
AGENTSCOPE_REDIS_DB（必填）
AGENTSCOPE_REDIS_PASSWORD（可选）
```

默认值：

```text
AGENTSCOPE_REDIS_HOST=localhost
AGENTSCOPE_REDIS_PORT=6379
AGENTSCOPE_REDIS_DB=<必填，无默认值>
AGENTSCOPE_REDIS_PASSWORD=
```

`AGENTSCOPE_REDIS_DB` 缺失或不是整数时，服务必须启动失败，不能回落到 `db=0`。取值必须满足 `0 <= db <= 15`；超出范围时启动失败。

升级现有 `product-definition-moat` 时，必须先在现有 `~/agentscope-meerkat/meerkat.env` 中增加：

```dotenv
AGENTSCOPE_REDIS_DB=0
```

然后再替换代码并重启。否则现有 Agent 会因为缺少必填环境变量而启动失败。

### 5.4 端口要求

三个 Agent 必须使用不同端口。建议：

| Agent | 后端端口 | Web Console 端口 | Redis DB |
| --- | --- | --- | --- |
| `product-definition-moat` | 8766 | 5173 | 0 |
| `technical-concept-agent` | 8767 | 5174 | 1 |
| `triz-agent` | 8768 | 5175 | 2 |

每个 Agent 的 `MEERKAT_A2A_URL` 必须使用自己的后端端口。

`MEERKAT_WEB_CONSOLE_URL` 只影响 Meerkat 的 `/web_console` 跳转页，不配置前端实际连接的后端地址。前端实际后端地址保存在浏览器 `localStorage` 的 `server_url` 中。部署时每个 Console 首次打开都要手动配置 Server URL：

- `http://192.168.60.110:5173` → `http://192.168.60.110:8766`
- `http://192.168.60.110:5174` → `http://192.168.60.110:8767`
- `http://192.168.60.110:5175` → `http://192.168.60.110:8768`

不能只验证 Console 端口在监听，必须验证它实际连到对应后端。

### 5.5 目录与进程隔离

每个 Agent 必须有独立的：

- 部署目录；
- `.venv`；
- `data/`；
- `logs/`；
- `workspaces/`；
- `examples/web_ui/frontend/node_modules/`；
- `meerkat.env`；
- `caller_tokens.json`；
- `start.sh`；
- `backend.pid`；
- `web-ui.pid`；
- `backend.log`；
- `web-ui.log`。

不允许三个 Agent 共用同一个 `data/`、`logs/`、`workspaces/` 或 PID 文件。

### 5.6 启动脚本

`start.sh` 需要支持三个 Agent：

- 每个 Agent 有自己的 `start.sh`，或一个脚本通过参数区分 Agent；
- 每个 `start.sh` 只管理自己的后端和 Web Console；
- Redis 容器由唯一一个 `start-redis.sh`（或指定的主 Agent 脚本）负责启动；
- `start-redis.sh` 先用 `docker container inspect` 检查容器是否存在；不存在时明确报错并提示先创建容器，不自动创建；
- 容器存在但未运行时，执行 `docker start`；
- 其余 Agent 的 `start.sh` 只检查 Redis 容器是否运行，不执行 `docker start`；
- 启动脚本不能因为另一个 Agent 已启动而跳过自己的进程。
- 开机自启只有一个入口：先启动 Redis，Redis 就绪后再依次启动三个 Agent；不能依赖多条 `@reboot` 的先后。

### 5.7 备份与恢复

- Redis 备份仍然是实例级；
- `BGSAVE` / AOF 备份会包含三个 Agent 的数据；
- 如果需要按 Agent 独立备份，必须改用方案 B；
- 当前需求接受实例级备份；
- 备份验证必须分别检查 `db 0`、`db 1`、`db 2`，不能只看默认 `db 0`。

### 5.8 安全边界

- `meerkat-agentscope-redis` 当前只绑定 `127.0.0.1`，只能被宿主机进程访问；
- 三个 Agent 都是宿主机进程，因此可以继续使用该绑定；
- 不得把 Redis 暴露到公网；
- 如果后续给 Redis 增加密码，三个 Agent 都必须配置 `AGENTSCOPE_REDIS_PASSWORD`。

## 6. 非目标

- 不把多个 Agent 合并进一个 AgentScope 进程；
- 不修改 Meerkat 的 `AGENTSCOPE_USER_ID`；
- 不修改 `src/agentscope/` 内核；
- 不引入 Redis Cluster；
- 不把 Agent 放进 Docker 容器；
- 不做按 Agent 独立 Redis 备份。

## 7. 验收标准

1. 三个 Agent 的后端进程同时运行，分别监听 `8766`、`8767`、`8768`。
2. 三个 Web Console 同时运行，分别监听 `5173`、`5174`、`5175`，并分别连接到 `8766`、`8767`、`8768`。
3. 三个 Agent 的 Redis 连接分别使用 `db=0`、`db=1`、`db=2`；缺失 `AGENTSCOPE_REDIS_DB` 时启动失败。
4. 三个 Agent 的 Redis key 互不可见：
   - `redis-cli -n 0 --scan --pattern 'agentscope:*'` 只看到 `product-definition-moat` 的数据；
   - `redis-cli -n 1 --scan --pattern 'agentscope:*'` 只看到 `technical-concept-agent` 的数据；
   - `redis-cli -n 2 --scan --pattern 'agentscope:*'` 只看到 `triz-agent` 的数据。
5. 三个 Agent 的 `/health` 均返回正常。
6. 三个 Agent 的 A2A 均能独立完成一次调用。
7. 三个 Agent 的 `data/`、`logs/`、`workspaces/`、PID 文件互不冲突。
8. 重启任一 Agent 不影响其它两个 Agent。
9. 重启 Redis 后，三个 Agent 的持久化数据仍然存在。
10. 当前部署文档补充多 Agent 部署说明。
11. 服务器重启后，Redis 和三个 Agent 自动恢复，三个 Console 仍各自连到对应后端。

## 8. 风险

1. **共享故障域**：一个 Redis 故障会影响三个 Agent。
2. **共享资源**：一个 Agent 的 Redis 负载可能影响其它 Agent。
3. **实例级备份**：无法按 Agent 独立备份。
4. **误操作风险**：`FLUSHALL` 会清空三个 Agent 的数据。
5. **未来 RedisMessageBus**：如果启用，必须继续按 Agent 分配不同 `db`，否则全局 key 会冲突。

# 多 Agent 部署与 Redis 隔离调研（v2.0.14 / R1 后续）

> 调研时间：2026-12-11
> 对应需求：`docs/meerkat/v2.0.14/R1/requirement/多 Agent 部署与 Redis 隔离.md`

## 1. 调研结论

当前 RTX 生产实例是一个宿主机 AgentScope 进程 + 一个专用 Redis 容器。新增两个宿主机 Agent 时，不需要再部署两个 Redis 容器。

推荐方案：

```text
1 个 Redis 容器
├── product-definition-moat → db 0
├── technical-concept-agent → db 1
└── triz-agent → db 2
```

每个 Agent 使用独立的：

- 后端端口；
- Web Console 端口；
- 部署目录；
- `.venv`；
- `data/`；
- `logs/`；
- `workspaces/`；
- `meerkat.env`；
- caller token / management token；
- Nacos `agentName`；
- 飞书应用凭证。

Nacos 前端页面里的 `agentName` / `displayName` 是 Nacos 侧字段。当前 `product-definition-moat` 展示正常，新增 Agent 按同一方式配置：

- 在 Nacos 控制台把 `technical-concept-agent` 的 `displayName` 配成 `技术概念专家`；
- 在 Nacos 控制台把 `triz-agent` 的 `displayName` 配成 `TRIZ 技术攻关专家`；
- Meerkat 注册代码只发送 `agentName`，不发送 `displayName`，也不新增 `MEERKAT_A2A_DISPLAY_NAME` 之类的字段。

代码只需要把 `RedisStorage` 的连接参数从硬编码改为环境变量，不需要修改 `src/agentscope/` 内核。

## 2. 当前项目 Redis 用法

### 2.1 生产入口

`examples/agent_service/main.py` 当前使用：

```python
storage = RedisStorage(
    host="localhost",
    port=6379,
)
```

消息总线当前使用：

```python
message_bus=InMemoryMessageBus()
```

也就是：

- Redis 只用于 `RedisStorage` 持久化；
- 当前没有启用 `RedisMessageBus`；
- `RedisStorage` 默认 `db=0`；
- `RedisStorage` 支持 `db` 参数；
- `RedisMessageBus` 也支持 `db` 参数，但当前未启用。

### 2.2 Redis key 结构

`RedisStorage` 默认 key 模板包括：

```text
agentscope:user:{user_id}:agent:{agent_id}
agentscope:user:{user_id}:session:{session_id}
agentscope:user:{user_id}:credential:{credential_id}
agentscope:user:{user_id}:mcp:{mcp_id}
agentscope:user:{user_id}:skill:{skill_id}
agentscope:user:{user_id}:agents
agentscope:user:{user_id}:agent:{agent_id}:sessions
```

此外还有 `agentscope:channels`、`agentscope:channel_record:*` 这类全局 key，不都在 `agentscope:user:meerkat:*` 下；本方案靠不同 logical DB 做隔离。

当前 Meerkat 固定：

```python
AGENTSCOPE_USER_ID = "meerkat"
```

因此如果多个 Agent 共用同一个 logical DB，它们都会使用：

```text
agentscope:user:meerkat:*
```

这会导致：

- `list_agents("meerkat")` 看到多个 Agent；
- Meerkat 的 `_agent_id()` 失败；
- session / credential / MCP 数据互相可见；
- 可能出现跨 Agent 数据污染。

所以多个 Meerkat Agent 不能共用同一个 logical DB。

### 2.3 `RedisMessageBus` 的额外风险

`RedisMessageBus` 的 key 主要是全局的：

```text
agentscope:*
```

不带 user / agent 前缀。若未来启用 `RedisMessageBus`，多个 Agent 如果共用同一个 logical DB，消息总线 key 会冲突。

因此未来启用 RedisMessageBus 时，仍然必须每个 Agent 使用不同 logical DB。

## 3. RTX 部署现状

### 3.1 当前容器

RTX 上当前与 AgentScope 相关的 Redis 容器：

```text
容器：meerkat-agentscope-redis
镜像：redis:7
端口：127.0.0.1:6379 -> 6379
参数：redis-server --appendonly yes
数据卷：meerkat-agentscope-redis:/data
```

当前 AgentScope 后端是宿主机进程：

```text
/home/meerkat/agentscope-meerkat/.venv/bin/python meerkat_main.py
```

它通过多条 TCP 连接访问 `127.0.0.1:6379`。

### 3.2 当前 Redis 数据

当前 Redis `DBSIZE=28`。

key 示例：

```text
agentscope:user:meerkat:agent:...
agentscope:user:meerkat:session:...
agentscope:user:meerkat:credential:...
agentscope:user:meerkat:mcp:...
agentscope:user:meerkat:agents
agentscope:user:meerkat:channels
```

这说明当前 Redis 中只有一个 Meerkat Agent 的数据。

### 3.3 RTX 上的其它容器

RTX 上还存在其它业务容器，例如：

```text
content-factory-agent
gtm-planning-agent
opportunity-insight-agent
WeKnora-redis
```

这些容器：

- 没有连接 `meerkat-agentscope-redis`；
- 没有使用 AgentScope 的 Redis key；
- 有各自独立的 Docker 网络和数据卷；
- 不属于本次多 AgentScope 部署改造范围。

## 4. Redis logical DB 的隔离边界

### 4.1 隔离的部分

- 每个 logical DB 有独立 keyspace。
- `db0` 和 `db1` 中可以存在同名 key，互不冲突。
- 连接到 `db0` 的客户端默认看不到 `db1` 的 key。
- `DBSIZE`、`KEYS`、`SCAN` 只作用于当前 logical DB。

### 4.2 不隔离的部分

- 共享同一个 Redis 进程的内存。
- 共享 CPU、网络、连接数、持久化 I/O。
- 共享同一个配置和 ACL 用户体系。
- `FLUSHALL` 会清空整个 Redis 实例的所有 logical DB。
- `BGSAVE` / AOF / RDB 是实例级备份。
- 一个 Agent 的 Redis 负载会影响其它 Agent。
- Redis 实例故障会导致所有 Agent 不可用。

### 4.3 Redis Cluster

Redis Cluster 基本不支持 `SELECT db`，logical DB 方案不可用。

如果以后迁移到 Redis Cluster，需要改为：

- 每个 Agent 独立 Redis 实例；
- 或使用 key prefix / namespace；
- 或引入额外的隔离层。

## 5. 方案对比

| 方案 | 隔离级别 | 资源成本 | 运维复杂度 | 适用场景 |
| --- | --- | --- | --- | --- |
| A：一个 Redis + logical DB | keyspace 隔离 | 低 | 低 | 单机、可信内网、可接受共享故障域 |
| B：每个 Agent 独立 Redis | 故障域隔离 | 高 | 中高 | 需要独立备份、恢复、权限、故障域 |
| C：同 DB + namespace | 依赖代码 | 低 | 高 | 需要改 Meerkat 用户空间，不推荐 |
| D：Redis Cluster | 不支持 logical DB | 高 | 高 | 未来集群化场景 |

## 6. 推荐方案

### 6.1 推荐 A 的理由

- 当前 RTX 是单机部署；
- 新增 Agent 也是宿主机进程，不是容器；
- 现有 Redis 容器只绑定 `127.0.0.1`，宿主机进程可以访问；
- `RedisStorage` 已支持 `db` 参数；
- 不需要修改 AgentScope 内核；
- 不需要修改 Meerkat 的 `AGENTSCOPE_USER_ID`；
- 不需要新增 Redis 容器。

### 6.2 不推荐 C 的理由

- Meerkat 的 `AGENTSCOPE_USER_ID` 是写死的常量；
- `_agent_id()` 要求当前用户恰好一个 Agent；
- 修改用户空间会影响 A2A、Thread、customizations、runtime mounting 等多处代码；
- 容易引入跨 Agent 数据可见性。

### 6.3 什么时候选 B

如果出现以下任一要求，应该选 B：

- 每个 Agent 独立备份；
- 每个 Agent 独立恢复；
- 一个 Agent 的 Redis 故障不能影响其它 Agent；
- 不同 Agent 使用不同 Redis 密码 / ACL；
- 合规要求独立数据域。

## 7. 代码改动

### 7.1 必须改

`examples/agent_service/main.py`：

当前：

```python
storage = RedisStorage(
    host="localhost",
    port=6379,
)
```

改为：

```python
storage = RedisStorage(
    host=os.getenv("AGENTSCOPE_REDIS_HOST", "localhost"),
    port=int(os.getenv("AGENTSCOPE_REDIS_PORT", "6379")),
    db=int(os.environ["AGENTSCOPE_REDIS_DB"]),
    password=os.getenv("AGENTSCOPE_REDIS_PASSWORD") or None,
)
```

`AGENTSCOPE_REDIS_DB` 必填；缺失或不是整数时服务启动失败，不能回落到 `db=0`。取值必须满足 `0 <= db <= 15`；超出范围时启动失败。

升级现有 `product-definition-moat` 时，必须先在现有 `~/agentscope-meerkat/meerkat.env` 中增加：

```dotenv
AGENTSCOPE_REDIS_DB=0
```

然后再替换代码并重启。否则现有 Agent 会因为缺少必填环境变量而启动失败。

如果未来启用 `RedisMessageBus`，也同样传：

```python
message_bus = RedisMessageBus(
    host=os.getenv("AGENTSCOPE_REDIS_HOST", "localhost"),
    port=int(os.getenv("AGENTSCOPE_REDIS_PORT", "6379")),
    db=int(os.environ["AGENTSCOPE_REDIS_DB"]),
    password=os.getenv("AGENTSCOPE_REDIS_PASSWORD") or None,
)
```

### 7.2 不需要改

- `src/agentscope/app/storage/_redis_storage.py`
- `src/agentscope/app/message_bus/_redis_message_bus.py`
- Meerkat 的 `AGENTSCOPE_USER_ID`
- 数据库结构或迁移

## 8. 部署改动

### 8.1 Redis 容器

保留现有 Redis 容器，不新增：

```bash
docker run -d \
  --restart unless-stopped \
  --name meerkat-agentscope-redis \
  -p 127.0.0.1:6379:6379 \
  -v meerkat-agentscope-redis:/data \
  redis:7 redis-server --appendonly yes
```

### 8.2 端口规划

| Agent | 后端端口 | Web Console 端口 | Redis DB |
| --- | --- | --- | --- |
| `product-definition-moat` | 8766 | 5173 | 0 |
| `technical-concept-agent` | 8767 | 5174 | 1 |
| `triz-agent` | 8768 | 5175 | 2 |

`MEERKAT_WEB_CONSOLE_URL` 只影响 Meerkat 的 `/web_console` 跳转页，不配置前端实际连接的后端地址。前端实际后端地址保存在浏览器 `localStorage` 的 `server_url` 中。部署时每个 Console 首次打开都要手动配置 Server URL：

- `http://192.168.60.110:5173` → `http://192.168.60.110:8766`
- `http://192.168.60.110:5174` → `http://192.168.60.110:8767`
- `http://192.168.60.110:5175` → `http://192.168.60.110:8768`

### 8.3 环境变量

每个 Agent 的 `meerkat.env` 增加：

```dotenv
AGENTSCOPE_REDIS_HOST=127.0.0.1
AGENTSCOPE_REDIS_PORT=6379
AGENTSCOPE_REDIS_DB=0
```

`technical-concept-agent`：

```dotenv
AGENTSCOPE_REDIS_DB=1
MEERKAT_PORT=8767
MEERKAT_A2A_URL=http://192.168.60.110:8767
MEERKAT_WEB_CONSOLE_URL=http://192.168.60.110:5174/
```

`triz-agent`：

```dotenv
AGENTSCOPE_REDIS_DB=2
MEERKAT_PORT=8768
MEERKAT_A2A_URL=http://192.168.60.110:8768
MEERKAT_WEB_CONSOLE_URL=http://192.168.60.110:5175/
```

### 8.4 目录隔离

每个 Agent 独立：

```text
~/agentscope-meerkat-a
~/agentscope-meerkat-b
~/agentscope-meerkat-c
```

每个目录都有：

```text
.venv/
data/
logs/
examples/agent_service/workspaces/
examples/web_ui/frontend/node_modules/
meerkat.env
start.sh
```

### 8.5 启动脚本

每个 Agent 独立 `start.sh`：

- 只启动自己的后端；
- 只启动自己的 Web Console；
- 写自己的 `backend.pid` / `web-ui.pid`；
- 写自己的 `backend.log` / `web-ui.log`；
- Redis 容器由唯一一个 `start-redis.sh`（或指定的主 Agent 脚本）负责启动；
- `start-redis.sh` 先用 `docker container inspect` 检查容器是否存在；不存在时明确报错并提示先创建容器，不自动创建；
- 容器存在但未运行时，执行 `docker start`；
- 其余 Agent 的 `start.sh` 只检查 Redis 容器是否运行，不执行 `docker start`。
- 开机自启用唯一的 `start-all.sh` 串行编排：`start-redis.sh` 成功后，再依次执行各 Agent 的 `start.sh`；多条 `@reboot` 互不等待，无法保证顺序。

## 9. 验证方式

部署后执行：

```bash
docker exec meerkat-agentscope-redis redis-cli -n 0 dbsize
docker exec meerkat-agentscope-redis redis-cli -n 1 dbsize
docker exec meerkat-agentscope-redis redis-cli -n 2 dbsize
```

预期：

```text
db 0 有 product-definition-moat 的数据
db 1 有 `technical-concept-agent` 的数据
db 2 有 `triz-agent` 的数据
```

再检查 key 隔离：

```bash
docker exec meerkat-agentscope-redis redis-cli -n 0 --scan --pattern 'agentscope:*'
docker exec meerkat-agentscope-redis redis-cli -n 1 --scan --pattern 'agentscope:*'
docker exec meerkat-agentscope-redis redis-cli -n 2 --scan --pattern 'agentscope:*'
```

每个 DB 只应看到自己 Agent 的 key。

## 10. 风险与边界

1. **共享故障域**：一个 Redis 故障会影响三个 Agent。
2. **共享资源**：一个 Agent 的 Redis 负载可能影响其它 Agent。
3. **实例级备份**：无法按 Agent 独立备份。
4. **误操作风险**：`FLUSHALL` 会清空三个 Agent 的数据。
5. **未来 RedisMessageBus**：如果启用，必须继续按 Agent 分配不同 `db`，否则全局 key 会冲突。
6. **Redis Cluster**：logical DB 不可用，需要改为独立实例或 key namespace。

## 11. 结论

当前 RTX 单机、三个宿主机 Agent 的场景，推荐：

```text
1 个 Redis 容器
3 个 logical DB
db 0 / 1 / 2
```

代码只需把 `RedisStorage` 的连接参数环境变量化；部署时给每个 Agent 独立端口、目录、环境变量和启动脚本。

如果未来要求独立备份、独立故障域或独立权限，再升级为每个 Agent 一个 Redis 实例。

# 多 Agent 部署与 Redis 隔离设计（v2.0.14 / R1 后续）

对应需求：`docs/meerkat/v2.0.14/R1/requirement/多 Agent 部署与 Redis 隔离.md`
对应调研：`docs/meerkat/v2.0.14/R1/research/多 Agent 部署与 Redis 隔离.md`

## 1. 背景

当前 RTX4090 上运行一个 Meerkat / AgentScope 垂类 Agent：

- 后端：宿主机进程，端口 `8766`；
- Web Console：宿主机进程，端口 `5173`；
- Redis：独立容器 `meerkat-agentscope-redis`，绑定 `127.0.0.1:6379`；
- Redis 中只有当前 Agent 的数据，key 前缀为 `agentscope:user:meerkat:*`。

现在需要在同一台 RTX 上新增两个独立垂类 Agent。三个 Agent 都沿用当前形态：宿主机进程，不放进容器。每个 Agent 都是独立的 Meerkat 实例，拥有独立后端、独立 Web Console、独立 A2A endpoint、独立 Nacos `agentName`。

当前 `RedisStorage` 在 `examples/agent_service/main.py` 中硬编码为 `localhost:6379`，默认 `db=0`。Meerkat 固定 `AGENTSCOPE_USER_ID = "meerkat"`，并要求当前用户恰好一个 Agent。多个 Agent 如果共用同一个 logical DB，会互相看到 agent / session / credential / MCP 数据。

## 2. 目标

- 三个独立 Agent 在同一台 RTX 上同时运行。
- 三个 Agent 共用一个物理 Redis 容器。
- 三个 Agent 的 Redis 数据在 keyspace 层面互相隔离。
- 不修改 `src/agentscope/` 内核。
- 不改变当前单 Agent 部署的对外行为。
- 部署、启动、备份、排障方式保持可操作。

## 3. 非目标

- 不把多个 Agent 合并进一个 AgentScope 进程。
- 不修改 Meerkat 的 `AGENTSCOPE_USER_ID`。
- 不引入 Redis Cluster。
- 不把 Agent 放进 Docker 容器。
- 不做按 Agent 独立 Redis 备份。
- 不为 Nacos `displayName` 新增 Meerkat 配置字段。

## 4. 约束

- Meerkat 固定 `AGENTSCOPE_USER_ID = "meerkat"`。
- Meerkat 的 `_agent_id()` 要求数据库中当前用户恰好一个 Agent。
- 多个 Meerkat Agent 不能共用同一个 Redis logical DB。
- Redis logical DB 是 keyspace 隔离，不是资源、故障域、备份或权限隔离。
- Redis Cluster 基本不支持 `SELECT db`，logical DB 方案不适用于 Cluster。
- 当前 RTX 是单机 Redis 7 容器，不是 Redis Cluster。

## 5. 方案选择

### 5.1 方案 A：一个 Redis 容器，每个 Agent 一个 logical DB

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

结论：采用。

### 5.2 方案 B：每个 Agent 一个独立 Redis 容器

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

结论：不采用。只有需要独立备份、独立故障域或独立权限时才升级。

### 5.3 方案 C：一个 Redis，同一个 logical DB，靠 namespace 隔离

例如每个 Agent 使用不同的 `AGENTSCOPE_USER_ID` 或 key prefix。

不推荐：

- 当前 Meerkat 的 `AGENTSCOPE_USER_ID` 是写死的常量；
- Meerkat 的单 Agent 约束依赖这个用户空间；
- 需要修改多处代码，且容易引入跨 Agent 可见性问题。

结论：不采用。

### 5.4 方案 D：Redis Cluster / 云 Redis

- Redis Cluster 基本不支持 `SELECT db`；
- 需要改用独立实例或 key prefix；
- 当前 RTX 是单机 Redis 7 容器，不属于本次目标。

结论：不采用。

## 6. 总体设计

### 6.1 部署拓扑

```text
RTX4090
├── meerkat-agentscope-redis（唯一 Redis 容器）
├── product-definition-moat 后端 / Console
├── technical-concept-agent 后端 / Console
└── triz-agent 后端 / Console
```

三个 Agent 都是宿主机进程，不放进容器。

### 6.2 Agent、端口与 Redis DB

| 展示名 | Nacos agentName | 后端端口 | Web Console 端口 | Redis DB |
| --- | --- | --- | --- | --- |
| 产品定义护城河 | `product-definition-moat` | 8766 | 5173 | 0 |
| 技术概念专家 | `technical-concept-agent` | 8767 | 5174 | 1 |
| TRIZ 技术攻关专家 | `triz-agent` | 8768 | 5175 | 2 |

每个 Agent 的 `MEERKAT_A2A_URL` 必须使用自己的后端端口。

### 6.3 Redis 隔离

继续使用现有 `meerkat-agentscope-redis` 容器：

```text
容器：meerkat-agentscope-redis
镜像：redis:7
端口：127.0.0.1:6379 -> 6379
参数：redis-server --appendonly yes
数据卷：meerkat-agentscope-redis:/data
```

每个 Agent 的 `RedisStorage` 显式传入自己的 `db`：

```text
product-definition-moat → db 0
technical-concept-agent → db 1
triz-agent → db 2
```

如果以后启用 `RedisMessageBus`，也必须传入同一个 Agent 对应的 `db`。`RedisMessageBus` 的 key 主要是全局 `agentscope:*`，共用同一个 logical DB 会冲突。

### 6.4 Redis 启动归属

Redis 容器由唯一一个 `start-redis.sh` 负责：

- 先用 `docker container inspect meerkat-agentscope-redis` 检查容器是否存在；
- 容器不存在时明确报错，提示先创建 Redis 容器，不自动创建；
- 容器存在但未运行时，执行 `docker start meerkat-agentscope-redis`；
- 等待 `redis-cli ping` 返回 `PONG`；
- 只启动 Redis，不启动任何 Agent。

每个 Agent 的 `start.sh` 只做：

- 检查 `meerkat-agentscope-redis` 是否运行；
- 如果未运行，直接失败并提示先执行 `start-redis.sh`；
- 不执行 `docker start`；
- 启动自己的后端和 Web Console；
- 写自己的 PID 和日志文件。
- 本轮启动过的进程必须真正就绪：后端 60 秒内 `/health` 可访问，Web Console 30 秒内首页可访问；超时则失败，并在 stderr 指出对应的日志文件。

这样避免三个 Agent 的 `start.sh` 在开机时抢着启动同一个容器。

`start-redis.sh` 和开机入口 `start-all.sh` 放在 `~/agentscope-meerkat/` 下。

Web Console 直接用 `node node_modules/.bin/vite` 启动，不经过 `npm run dev`，并加 `--strictPort`：

- PID 文件记录的是 Vite 进程本身。原先是 `npm run dev`，PID 文件记录的是 npm；杀掉 npm 后 Vite 成为孤儿并继续占用端口，下一次启动就会失败；
- 端口被占用时直接失败，不自动换端口。Vite 默认会自动递增端口，三个 Console 并存时，一个 Console 可能被静默挪到别的端口。

`start.sh` 读取 `meerkat.env` 只为拿到 `MEERKAT_PORT`，不导出其中的变量，因此 Web Console 进程不会继承 management token、Nacos 密码等密钥。

### 6.5 代码改动

改两处，不碰 `src/agentscope/`：

- 新增 `examples/agent_service/redis_config.py`，只导出一个纯函数：

  ```python
  def redis_options_from_env(
      env: Mapping[str, str] | None = None,
  ) -> dict[str, Any]
  ```

  返回 `{"host", "port", "db", "password"}`；`env` 为 `None` 时读 `os.environ`，与 `meerkat_config_from_env` 的约定一致。

- `examples/agent_service/main.py` 改为：

  ```python
  from redis_config import redis_options_from_env

  storage = RedisStorage(**redis_options_from_env())
  ```

解析规则：

| 变量 | 必填 | 默认值 | 非法输入 |
| --- | --- | --- | --- |
| `AGENTSCOPE_REDIS_HOST` | 否 | `localhost` | 去掉首尾空白后原样使用 |
| `AGENTSCOPE_REDIS_PORT` | 否 | `6379` | `RuntimeError`：`AGENTSCOPE_REDIS_PORT must be an integer, got '<raw>'` |
| `AGENTSCOPE_REDIS_DB` | 是 | 无 | 缺失或空白：`RuntimeError`：`AGENTSCOPE_REDIS_DB is required`；非整数或不在 `0 <= db <= 15`：`RuntimeError`：`AGENTSCOPE_REDIS_DB must be an integer between 0 and 15, got '<raw>'` |
| `AGENTSCOPE_REDIS_PASSWORD` | 否 | 无，不发送 `AUTH` | 空字符串等于未设置；非空时原样使用，不去掉首尾空白 |

约束：

- `AGENTSCOPE_REDIS_DB` 必填；
- 缺失或不是整数时启动失败；
- 取值必须满足 `0 <= db <= 15`；
- 不能回落到 `db=0`；
- 错误在 `import main` 时抛出，早于 `create_app`，服务不会带着错误的 DB 启动。

解析逻辑单独成模块的原因：`main.py` 在 import 时就会构造 `create_app(...)`、`QdrantStore` 等重对象，独立模块可以按文件路径加载做单元测试，不需要启动整个服务。`main.py` 自身的接线由子进程集成测试覆盖（`tests/meerkat/test_redis_config.py`）。

如果未来启用 `RedisMessageBus`，复用同一份参数：

```python
message_bus = RedisMessageBus(**redis_options_from_env())
```

不需要改：

- `src/agentscope/app/storage/_redis_storage.py`
- `src/agentscope/app/message_bus/_redis_message_bus.py`
- Meerkat 的 `AGENTSCOPE_USER_ID`
- 数据库结构或迁移

### 6.6 部署目录与环境变量

每个 Agent 独立部署目录：

```text
~/agentscope-meerkat
~/agentscope-meerkat-technical-concept
~/agentscope-meerkat-triz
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

每个 Agent 的 `meerkat.env` 至少包含：

```dotenv
AGENTSCOPE_REDIS_HOST=127.0.0.1
AGENTSCOPE_REDIS_PORT=6379
AGENTSCOPE_REDIS_DB=<0/1/2>
MEERKAT_PORT=<8766/8767/8768>
MEERKAT_A2A_URL=http://192.168.60.110:<port>
MEERKAT_WEB_CONSOLE_URL=http://192.168.60.110:<console-port>/
```

还需要独立配置：

- `MEERKAT_PRICE_TABLE_PATH`
- `MEERKAT_MANAGEMENT_TOKEN`
- `MEERKAT_CALLER_TOKENS`
- Nacos `agentName` / `agentVersion`
- 飞书 `App ID` / `App Secret`
- `data/caller_tokens.json`
- `data/prices.toml`

### 6.7 Web Console 后端地址

`MEERKAT_WEB_CONSOLE_URL` 只影响 Meerkat 的 `/web_console` 跳转页，不配置前端实际连接的后端地址。

前端实际后端地址保存在浏览器 `localStorage` 的 `server_url` 中。部署时每个 Console 首次打开都要手动配置 Server URL：

```text
http://192.168.60.110:5173 → http://192.168.60.110:8766
http://192.168.60.110:5174 → http://192.168.60.110:8767
http://192.168.60.110:5175 → http://192.168.60.110:8768
```

不能只验证 Console 端口在监听，必须验证它实际连到对应后端。

### 6.8 Nacos displayName

Nacos 前端页面里的 `agentName` / `displayName` 是 Nacos 侧字段。当前 `product-definition-moat` 展示正常，新增 Agent 按同一方式配置：

- 在 Nacos 控制台把 `technical-concept-agent` 的 `displayName` 配成 `技术概念专家`；
- 在 Nacos 控制台把 `triz-agent` 的 `displayName` 配成 `TRIZ 技术攻关专家`；
- Meerkat 注册代码只发送 `agentName`，不发送 `displayName`；
- 不新增 `MEERKAT_A2A_DISPLAY_NAME` 之类的字段。

### 6.9 备份与恢复

Redis 备份仍然是实例级：

- `BGSAVE` / AOF 备份会包含三个 Agent 的数据；
- 如果需要按 Agent 独立备份，必须改用方案 B；
- 当前设计接受实例级备份。

备份校验必须分别检查三个 DB：

```bash
for db in 0 1 2; do
  printf 'db%s=' "$db"
  docker exec meerkat-agentscope-redis redis-cli -n "$db" dbsize
done
docker exec meerkat-agentscope-redis redis-cli info keyspace
```

不能只检查默认 `db 0`。

### 6.10 安全边界

- `meerkat-agentscope-redis` 只绑定 `127.0.0.1`，只能被宿主机进程访问；
- 三个 Agent 都是宿主机进程，因此可以继续使用该绑定；
- 不得把 Redis 暴露到公网；
- 如果后续给 Redis 增加密码，三个 Agent 都必须配置 `AGENTSCOPE_REDIS_PASSWORD`。

## 7. 现有 Agent 升级迁移

升级现有 `product-definition-moat` 时，必须先在现有 `~/agentscope-meerkat/meerkat.env` 中增加：

```dotenv
AGENTSCOPE_REDIS_DB=0
```

然后再替换代码并重启。否则现有 Agent 会因为缺少必填环境变量而启动失败。

## 8. 启动与验收

### 8.1 启动顺序

```text
1. ~/agentscope-meerkat/start-redis.sh
2. ~/agentscope-meerkat/start.sh
3. ~/agentscope-meerkat-technical-concept/start.sh
4. ~/agentscope-meerkat-triz/start.sh
```

每个 Agent 的启动脚本只管理自己的后端和 Web Console。

开机自启只保留一条 crontab 入口，由 `~/agentscope-meerkat/start-all.sh` 串行执行上面的顺序：

```text
@reboot /home/meerkat/agentscope-meerkat/start-all.sh >> /home/meerkat/agentscope-meerkat/logs/reboot.log 2>&1
```

- `start-redis.sh` 失败时 `start-all.sh` 直接退出，不启动任何 Agent；
- Redis 就绪后依次执行三个 `start.sh`，某个 Agent 启动失败不影响其余两个；
- 不使用多条 `@reboot`：cron 不会等前一条执行完再执行下一条，无法保证 Redis 先于 Agent 就绪。

### 8.2 验收标准

1. 三个后端进程同时运行，分别监听 `8766`、`8767`、`8768`。
2. 三个 Web Console 同时运行，分别监听 `5173`、`5174`、`5175`。
3. 三个 Console 分别连接到 `8766`、`8767`、`8768`。
4. 三个 Agent 的 Redis 连接分别使用 `db=0`、`db=1`、`db=2`。
5. 缺失 `AGENTSCOPE_REDIS_DB` 时，服务启动失败。
6. 三个 Agent 的 Redis key 互不可见：
   - `redis-cli -n 0 --scan --pattern 'agentscope:*'` 只看到 `product-definition-moat` 的数据；
   - `redis-cli -n 1 --scan --pattern 'agentscope:*'` 只看到 `technical-concept-agent` 的数据；
   - `redis-cli -n 2 --scan --pattern 'agentscope:*'` 只看到 `triz-agent` 的数据。
7. 三个 Agent 的 `/health` 均返回正常。
8. 三个 Agent 的 A2A 均能独立完成一次调用。
9. 三个 Agent 的 `data/`、`logs/`、`workspaces/`、PID 文件互不冲突。
10. 重启任一 Agent 不影响其它两个 Agent。
11. 重启 Redis 后，三个 Agent 的持久化数据仍然存在。
12. 备份校验覆盖 `db 0`、`db 1`、`db 2`。
13. 服务器重启后，Redis 和三个 Agent 由 `start-all.sh` 自动拉起，三个 Console 仍各自连到对应后端。

## 9. 风险与边界

1. **共享故障域**：一个 Redis 故障会影响三个 Agent。
2. **共享资源**：一个 Agent 的 Redis 负载可能影响其它 Agent。
3. **实例级备份**：无法按 Agent 独立备份。
4. **误操作风险**：`FLUSHALL` 会清空三个 Agent 的数据。
5. **未来 RedisMessageBus**：如果启用，必须继续按 Agent 分配不同 `db`，否则全局 key 会冲突。
6. **Redis Cluster**：logical DB 不可用，需要改为独立实例或 key namespace。
7. **端口冲突**：`8767`、`8768`、`5174`、`5175` 必须在部署前确认未被占用。
8. **Console 手动配置**：每个 Console 首次打开都需要手动配置 Server URL，否则可能连到错误后端。

## 10. 结论

当前 RTX 单机、三个宿主机 Agent 的场景，采用：

```text
1 个 Redis 容器
3 个 logical DB
db 0 / 1 / 2
```

代码只需把 `RedisStorage` 的连接参数环境变量化，并让 `AGENTSCOPE_REDIS_DB` 必填。部署时给每个 Agent 独立端口、目录、环境变量和启动脚本；Redis 容器由唯一 `start-redis.sh` 启动。

如果未来要求独立备份、独立故障域或独立权限，再升级为每个 Agent 一个 Redis 实例。

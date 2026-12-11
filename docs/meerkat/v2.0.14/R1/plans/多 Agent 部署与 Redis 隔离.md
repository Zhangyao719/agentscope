# 多 Agent 部署与 Redis 隔离 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在同一台 RTX 上运行三个独立的宿主机 AgentScope Agent，共用一个 Redis 容器并按 logical DB `0/1/2` 隔离。

**Architecture:** 代码只把 `examples/agent_service/main.py` 里硬编码的 `RedisStorage` 连接参数改为环境变量；解析逻辑放在同目录的纯函数模块 `redis_config.py`，不改 `src/agentscope/` 内核。部署侧每个 Agent 有独立目录、端口、`meerkat.env` 和 `start.sh`；Redis 容器由唯一的 `start-redis.sh` 启动，开机由唯一的 `start-all.sh` 串行编排。

**Tech Stack:** Python 3.11+、pytest、`RedisStorage`（redis-py）、bash、Docker、crontab。

**Spec:** `docs/meerkat/v2.0.14/R1/specs/多 Agent 部署与 Redis 隔离.md`

**Issue:** https://github.com/Zhangyao719/agentscope/issues/2

## Global Constraints

- 不修改 `src/agentscope/` 内核，不修改 Meerkat 的 `AGENTSCOPE_USER_ID`。
- `AGENTSCOPE_REDIS_DB` 必填：缺失、空白、非整数、不在 `0 <= db <= 15` 时以 `RuntimeError` 启动失败，不得回落到 `db=0`。
- `AGENTSCOPE_REDIS_HOST` 默认 `localhost`，`AGENTSCOPE_REDIS_PORT` 默认 `6379`，`AGENTSCOPE_REDIS_PASSWORD` 可选，空值等于未设置。
- 升级现有 `product-definition-moat` 之前，必须先在 `~/agentscope-meerkat/meerkat.env` 增加 `AGENTSCOPE_REDIS_DB=0`。
- 现有实例的端口 `8766` / `5173`、Nacos `agentName`、Redis `db 0` 保持不变。
- 全程 TDD：先写失败测试，再实现。
- 部署脚本不进 Git，沿用现有 `start.sh` 的服务器本地约定；定稿内容回写到部署文档。

## Review Focus

- `AGENTSCOPE_REDIS_DB=""`（env 文件里留空）必须按缺失处理并启动失败，不能当成 `0`。
- `AGENTSCOPE_REDIS_PASSWORD=""` 不能被当成空密码去 `AUTH`。
- `AGENTSCOPE_REDIS_PORT` 写错（如 `63o0`）时启动失败，错误信息必须点名变量。
- `main.py` 漏改时单元测试仍然全绿，线上却继续硬编码 `db=0`，由子进程集成测试兜住。
- 开机时 Redis 未就绪不能启动任何 Agent；某个 Agent 起不来不影响其余两个。
- Web Console 进程不应继承 `meerkat.env` 里的密钥。

---

### Task 1: Redis 连接参数读取（TDD）

**Files:**
- Create: `examples/agent_service/redis_config.py`
- Modify: `examples/agent_service/main.py`（`storage = RedisStorage(...)` 与 `RedisMessageBus` 注释块）
- Test: `tests/meerkat/test_redis_config.py`

**Interfaces:**
- Produces: `redis_options_from_env(env: Mapping[str, str] | None = None) -> dict[str, Any]`
  - 返回 `{"host": str, "port": int, "db": int, "password": str | None}`，可直接 `RedisStorage(**options)` 或 `RedisMessageBus(**options)`。
  - `env` 为 `None` 时读 `os.environ`，与 `meerkat_config_from_env` 的约定一致。
- Consumes: `AGENTSCOPE_REDIS_HOST`、`AGENTSCOPE_REDIS_PORT`、`AGENTSCOPE_REDIS_DB`、`AGENTSCOPE_REDIS_PASSWORD`。
- Raises `RuntimeError`:
  - 缺失或空白：`AGENTSCOPE_REDIS_DB is required`
  - 非整数或越界：`AGENTSCOPE_REDIS_DB must be an integer between 0 and 15, got '<raw>'`
  - 端口非整数：`AGENTSCOPE_REDIS_PORT must be an integer, got '<raw>'`

**Steps:**

- [x] **Step 1: 写失败的单元测试**

  `tests/meerkat/test_redis_config.py` 按 `tests/meerkat/test_launcher.py` 的方式，用 `importlib.util.spec_from_file_location` 加载 `examples/agent_service/redis_config.py`。

  | 测试 | 输入 | 断言 |
  | --- | --- | --- |
  | `test_defaults_when_only_db_is_set` | `{"AGENTSCOPE_REDIS_DB": "0"}` | `== {"host": "localhost", "port": 6379, "db": 0, "password": None}` |
  | `test_reads_every_setting` | `HOST=redis.internal`、`PORT=6380`、`DB=15`、`PASSWORD=secret` | `== {"host": "redis.internal", "port": 6380, "db": 15, "password": "secret"}` |
  | `test_blank_password_means_no_password` | `DB=2`、`PASSWORD=""` | `result["password"] is None` |
  | `test_missing_db_fails` | 参数化：键不存在、`""`、`"   "` | `pytest.raises(RuntimeError, match="AGENTSCOPE_REDIS_DB is required")` |
  | `test_invalid_db_fails` | 参数化：`"abc"`、`"-1"`、`"16"` | `pytest.raises(RuntimeError, match="AGENTSCOPE_REDIS_DB must be an integer between 0 and 15")` |
  | `test_invalid_port_fails` | `DB=0`、`PORT=63o0` | `pytest.raises(RuntimeError, match="AGENTSCOPE_REDIS_PORT must be an integer")` |
  | `test_reads_os_environ_by_default` | `monkeypatch.setenv("AGENTSCOPE_REDIS_DB", "4")` | `redis_options_from_env()["db"] == 4` |

- [x] **Step 2: 运行，确认失败**

  `pytest tests/meerkat/test_redis_config.py -q`
  预期 FAIL：`redis_config.py` 不存在。

- [x] **Step 3: 实现 `redis_config.py`**

  模块只导出 `redis_options_from_env`，只依赖标准库。

- [x] **Step 4: 运行，确认通过**

  `pytest tests/meerkat/test_redis_config.py -q`
  预期 PASS。

- [x] **Step 5: 写失败的集成测试**

  追加 `test_main_builds_storage_from_environment`，覆盖 Review Focus 第 4 条。用 `subprocess.run([sys.executable, "-c", code], cwd=<examples/agent_service>, ...)` 启动子进程；子进程先把 `agentscope.app.storage.RedisStorage` 换成“记录 kwargs 后返回真实对象”的工厂，然后：

  1. 在没有任何 `AGENTSCOPE_REDIS_*` 的环境下 `import main`，捕获 `RuntimeError` 的消息；
  2. 设置 `AGENTSCOPE_REDIS_DB=3`、`AGENTSCOPE_REDIS_HOST=redis.internal`、`AGENTSCOPE_REDIS_PORT=6380`，再次 `import main`；
  3. 最后一行 stdout 输出 `{"missing": ..., "options": ...}` 的 JSON。

  断言：

  ```python
  assert result.returncode == 0, result.stderr
  payload = json.loads(result.stdout.strip().splitlines()[-1])
  assert "AGENTSCOPE_REDIS_DB is required" in payload["missing"]
  assert payload["options"] == {
      "host": "redis.internal",
      "port": 6380,
      "db": 3,
      "password": None,
  }
  ```

  子进程环境从 `os.environ` 复制并剔除所有 `AGENTSCOPE_REDIS_*`；`timeout=180`。

- [x] **Step 6: 运行，确认失败**

  `pytest tests/meerkat/test_redis_config.py -q -k main_builds`
  预期 FAIL：`main.py` 仍然硬编码，第一次 import 不报错。

- [x] **Step 7: 接入 `main.py`**

  - 导入 `redis_options_from_env`。
  - `storage = RedisStorage(**redis_options_from_env())`。
  - `RedisMessageBus` 注释块改为 `message_bus=RedisMessageBus(**redis_options_from_env()),`，去掉硬编码的 host / port。

- [x] **Step 8: 运行，确认通过**

  `pytest tests/meerkat/test_redis_config.py -q` 与 `pytest tests/meerkat -q`
  预期 PASS。

- [x] **Step 9: 静态检查**

  `pre-commit run --files examples/agent_service/redis_config.py examples/agent_service/main.py tests/meerkat/test_redis_config.py`
  预期无报错、无自动改动（mypy 要求完整类型注解，Black 行长 79）。

  评审发现并修正：`password` 不应 `.strip()`（Redis 密码允许首尾空白），补充 `test_password_is_passed_through_verbatim`。

- [x] **Step 10: 提交**

  ```bash
  git add examples/agent_service/redis_config.py examples/agent_service/main.py tests/meerkat/test_redis_config.py
  git commit -m "feat(meerkat): read redis storage settings from environment (#2)"
  ```

  实际提交：`3b2e44ba`。测试结果：`tests/meerkat/test_redis_config.py` 13 passed，`pytest tests/meerkat -q` 143 passed。

---

### Task 2: 部署脚本（服务器本地）

**Files:**
- Create: `~/agentscope-meerkat/start-redis.sh`
- Create: `~/agentscope-meerkat/start-all.sh`
- Modify: `~/agentscope-meerkat/start.sh`
- Create: `~/agentscope-meerkat-technical-concept/start.sh`
- Create: `~/agentscope-meerkat-triz/start.sh`
- Create: 本地暂存目录的 `verify-scripts.sh`（13 项检查，不进 Git）

脚本先写到本地暂存目录，评审后上传，不进 Git。

实施中发现的线上问题（已在本任务修正）：原 `start.sh` 用 `npm run dev` 启动并记录 npm 的 PID。杀掉 npm 后 Vite 子进程成为孤儿并继续占用端口，下一次启动的新 Vite 因“同项目已有另一个 Vite 进程”报错退出，`web-ui.pid` 随即变成死 PID。2026-12-11 线上的 Console 就是由这样一个孤儿进程在提供服务。

**Interfaces:**

- `start-redis.sh`，无参数：
  - `docker container inspect meerkat-agentscope-redis` 失败时，向 stderr 提示先按部署文档创建容器，exit 1，不自动创建；
  - 容器存在但未运行时执行 `docker start`；
  - 最多等待 30 秒，直到 `docker exec meerkat-agentscope-redis redis-cli ping` 输出 `PONG`，成功 exit 0，超时 exit 1；
  - 不启动任何 Agent。
- `start.sh`，无参数，三个目录各一份：
  - `ROOT` 取脚本自身所在目录；
  - 文件顶部 `CONSOLE_PORT=5173`（另两份为 `5174`、`5175`）；
  - Redis 未运行时向 stderr 提示先执行 `start-redis.sh`，exit 1，不执行 `docker start`；
  - 以不导出的方式 `source meerkat.env` 读取 `MEERKAT_PORT`，为空则报错退出；`meerkat.env` 里的密钥不传给 Web Console 进程；
  - 后端启动命令与现状一致；
  - Web Console 直接用 `node node_modules/.bin/vite --host 0.0.0.0 --port "$CONSOLE_PORT" --strictPort` 启动，PID 文件记录 Vite 进程本身；
  - PID 文件指向已退出的进程时先删除再启动；
  - 本轮重启过后端时最多等 60 秒 `/health`，重启过 Web Console 时最多等 30 秒首页；超时向 stderr 报错并指向对应日志，exit 1。
- `start-all.sh`，无参数：
  - 先执行 `~/agentscope-meerkat/start-redis.sh`，失败则 exit 1，不启动任何 Agent；
  - 再依次执行 `~/agentscope-meerkat/start.sh`、`~/agentscope-meerkat-technical-concept/start.sh`、`~/agentscope-meerkat-triz/start.sh`；
  - 单个 Agent 失败不中断，任一失败则最终 exit 1。

**Steps:**

- [x] **Step 1: 写 `verify-scripts.sh` 并确认失败**

  用 stub 的 `docker`、`sleep`、`node`、`curl` 和假目录验证失败分支。先运行一次，确认因为脚本不存在而失败。

- [x] **Step 2: 编写脚本**

  `start.sh` 用同一份模板，只有 `CONSOLE_PORT` 不同。

- [x] **Step 3: 评审**

  对照 Interfaces 逐条核对。评审发现并修正两项：`set -a` 把密钥导出给 Vite 进程；缺 `MEERKAT_PORT` 时报错误导。

- [x] **Step 4: 本地验证**

  `"C:\Program Files\Git\bin\bash.exe" verify-scripts.sh` 13 项全部 PASS，逐个 `bash -n` 通过。

- [x] **Step 5: 上传并做语法检查**

  见 Task 4 Step 7。

---

### Task 3: 文档回写

**Files:**
- Modify: `docs/meerkat/v2.0.14/R1/specs/多 Agent 部署与 Redis 隔离.md`（6.5 文件清单）
- Modify: `docs/meerkat/v2.0.14/R1/ADR.md`（ADR-004）
- Modify: `docs/meerkat/README.md`（版本索引）
- Modify: `docs/meerkat/RTX4090 本地部署文档.md`（多 Agent 一节的状态、脚本内容、新实例初始化）

**Steps:**

- [x] **Step 1: 设计 6.5 对齐实现**

  文件清单从“只改 `main.py`”改为“新增 `examples/agent_service/redis_config.py` 并在 `main.py` 调用”，补上 `AGENTSCOPE_REDIS_PORT` 非整数时的报错。

- [x] **Step 2: ADR-004**

  记录“共用 Redis 实例、按 logical DB 隔离”的取舍和被否决的方案 B / C / D。

- [x] **Step 3: 部署文档**

  把“本节尚未在线上执行”改为实际执行日期，补 `start-redis.sh`、`start-all.sh`、`start.sh` 的定稿内容和新实例初始化步骤。

- [x] **Step 4: 提交**

  ```bash
  git add docs/meerkat
  git commit -m "docs(meerkat): record multi-agent redis isolation (#2)"
  ```

  设计 6.4 也一并回写：Web Console 改为直接启动 Vite、就绪检查、不导出密钥。

---

### Task 4: 线上部署与验收

在 RTX4090 上执行，标准步骤沿用 `docs/meerkat/RTX4090 本地部署文档.md` 的“线上更新”。先部署两个新实例并验证通过，最后才更新现有实例。

**Steps:**

- [x] **Step 1: 发布前确认**

  本地 `git status` 干净且已推送；服务器上 `8767`、`8768`、`5174`、`5175` 未被占用。

- [x] **Step 2: 备份**

  按部署文档“线上更新”第 3 步执行，`dbsize` 覆盖 `db 0/1/2`。

  实际：`~/backups/multi-agent-20261211-130430`，`db0=47`、`db1=0`、`db2=0`，另存了旧的 `start.sh` 和 crontab。

- [x] **Step 3: 现有实例补环境变量**

  在 `~/agentscope-meerkat/meerkat.env` 追加 `AGENTSCOPE_REDIS_HOST=127.0.0.1`、`AGENTSCOPE_REDIS_PORT=6379`、`AGENTSCOPE_REDIS_DB=0`。旧代码不读取这些变量，可以提前加。

- [x] **Step 4: 生成并上传发布包**

  `git archive --format=tar.gz HEAD` 后 scp 到服务器 `/tmp`。

  实际：这台开发机 `core.autocrlf=true`，默认打包会把文本文件转成 CRLF，所以改用 `git -c core.autocrlf=false archive`。产物 `agentscope-meerkat-3b2e44ba.tar.gz`，sha256 `02d0a8d41662d2c34be30b0da7824cb9b558250cda287f55f4b360226f573ace`，包内无 `\r`。

- [x] **Step 5: 新建两个部署目录**

  解压到 `~/agentscope-meerkat-technical-concept` 和 `~/agentscope-meerkat-triz`，各自执行 `uv sync --extra full --no-dev` 与 `npm install --no-audit --no-fund`。

- [x] **Step 6: 新实例运行配置**

  各自写入 `meerkat.env`、`data/caller_tokens.json`（新生成随机 token）、`data/prices.toml`（复制现有文件），权限与现有实例一致。Nacos 配置沿用现有值；`MEERKAT_A2A_NAME`、端口、`MEERKAT_WEB_CONSOLE_URL`、`AGENTSCOPE_REDIS_DB` 按设计 6.2 取值。

- [x] **Step 7: 部署脚本**

  上传 Task 2 的脚本，逐个 `bash -n`。

- [x] **Step 8: 确认脚本版本**

  失败分支已由 Task 2 的 `verify-scripts.sh` 在本地覆盖，服务器上不重复做 stub 验证。只核对服务器上的脚本与评审版本一致（`sha256sum`）。

- [x] **Step 9: 启动新实例**

  先去掉 `AGENTSCOPE_REDIS_DB` 启动一次，确认后端立即退出且日志含 `AGENTSCOPE_REDIS_DB is required`；恢复后用各自的 `start.sh` 启动，检查 `/health` 和 `db 1`、`db 2`。

- [x] **Step 10: 新实例初始化**

  复制现有实例的 `data/customizations/model.json`，把 `meerkat-model` 凭证记录从 `db 0` 复制到 `db 1`、`db 2`，再通过 `POST /agent/` 为每个新实例创建唯一 Agent（名称等于各自的 Nacos `agentName`，system prompt 用默认值）。凭证内容只在服务器内流转，不输出到终端。

- [x] **Step 11: 更新现有实例**

  停服、覆盖源码、`uv sync`、执行新的 `start.sh`。确认 `8766`、`5173` 恢复，`db 0` 的 `dbsize` 不减少。

- [x] **Step 12: 开机自启**

  crontab 只保留一条 `@reboot /home/meerkat/agentscope-meerkat/start-all.sh >> /home/meerkat/agentscope-meerkat/logs/reboot.log 2>&1`。先停掉两个新实例，再用 cron 的最小环境（`env -i HOME=/home/meerkat PATH=/usr/bin:/bin`）执行 `start-all.sh`，确认它们被重新拉起且脚本退出后进程仍在。

- [x] **Step 13: 验收**

  按设计 8.2 逐条执行并记录结果。第 11 条（重启 Redis）不在工作时间执行，改查 `info persistence` 的 AOF 状态。

- [x] **Step 14: 人工步骤交接**

  以下三项无法在服务器上完成，交付时明确列出：每个 Console 首次打开时手动配置 Server URL（设计 6.7）；在 Nacos 控制台配置两个新 Agent 的 `displayName`（设计 6.8）；在 Portal 侧登记两个新实例的 caller token。

---

## 执行记录（2026-12-11）

| 项目 | 结果 |
| --- | --- |
| 代码提交 | `3b2e44ba` `feat(meerkat): read redis storage settings from environment (#2)` |
| 测试 | `tests/meerkat/test_redis_config.py` 13 passed；`pytest tests/meerkat -q` 143 passed；`verify-scripts.sh` 13 项 PASS |
| 线上验收 | 设计 8.2 共 13 条，44 项检查 0 失败，明细见部署文档「验收记录」 |

与计划的偏离：

- 发布包改用 `git -c core.autocrlf=false archive` 打包，原因见 Task 4 Step 4。
- `start.sh` 不再通过 `npm run dev` 启动 Console，并增加就绪检查，原因见 Task 2。
- 新实例在初始化之后多重启了一次，让 `GET /api/customizations` 读到 `model.json`。
- 第 11 条（重启 Redis）没有在线上执行，只确认 AOF 已开启；第 13 条用 cron 最小环境模拟，没有重启服务器。

仍需人工完成：三个 Console 的 Server URL（设计 6.7）；Nacos 控制台配置两个新 Agent 的 `displayName`（设计 6.8）；在 Portal 侧登记两个新实例。新实例的 caller token 和 management token 在各自的 `meerkat.env` 与 `data/caller_tokens.json` 中。

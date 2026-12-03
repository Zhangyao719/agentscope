# MCP 与 Skills 运行时挂载实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让持久化的 MCP TOML 与 skills ZIP 在新 session / 新 run 中真正挂载到 AgentScope runtime，而不是只停留在文件存储。

**Architecture:** 新增 `runtime_mounting.py`，在 `ensure_thread()` 创建 AgentScope session 后、`ChatService.run()` 前执行挂载。MCP TOML 解析为 `MCPClient` 并调用 `workspace.add_mcp()`；skills ZIP 通过 `WorkspaceService.install_skill()` 注入 workspace。HTTP thread 与 A2A 共用同一挂载路径。

**Tech Stack:** Python 3.11、FastAPI、AgentScope `WorkspaceService` / `MCPClient`、pytest。

**Spec:** `docs/meerkat/v2.0.13/R1/specs/MCP与Skills运行时挂载设计.md`

## Global Constraints

- 不修改 `src/agentscope/`。
- 不新增依赖。
- 保持 design-agent 兼容接口不变。
- 配置更新仍返回 `restart_required: true`。
- 只支持 `http` / `sse` / `stdio`。
- 不支持 `owner = "user"` / `connection`。
- 挂载必须发生在 `ChatService.run()` 前。
- A2A 与 HTTP thread 必须共用同一挂载逻辑。
- 不得重复挂载同名 MCP 或 skill。

## Review Focus

- MCP TOML 中未知 transport 必须被拒绝，不能变成静默空挂载。
- stdio MCP 必须映射到 `StdioMCPConfig`，不能误走 HTTP。
- skills ZIP 必须走 `WorkspaceService.install_skill()`，不能自行解包。
- 已存在的 MCP / skill 必须跳过，不能重复注册。
- A2A 与 HTTP thread 的挂载路径必须一致。
- 配置文件损坏时不能阻塞整个请求路径。

---

### Task 1: MCP 配置解析与挂载

**Files:**
- Create: `src/meerkat/surfaces/design_agent_compat/runtime_mounting.py`
- Test: `tests/meerkat/test_runtime_mounting.py`

**Interfaces:**
- Produces: `parse_mcp_config(text: str) -> list[MCPClient]`
- Produces: `mount_mcps(workspace: WorkspaceBase, clients: list[MCPClient], *, agent_id: str, session_id: str) -> None`

**Steps:**

- [ ] **Step 1: 写失败测试**

```python
def test_parse_mcp_config_maps_http_sse_and_stdio():
    clients = parse_mcp_config(
        """
        [servers.http]
        transport = "http"
        url = "https://example.com/mcp"
        timeout = 30

        [servers.sse]
        transport = "sse"
        url = "https://example.com/sse"

        [servers.local]
        transport = "stdio"
        command = ["python", "-m", "example_mcp"]
        """
    )

    assert [client.name for client in clients] == ["http", "sse", "local"]
```

- [ ] **Step 2: 运行测试确认失败**

```bash
pytest tests/meerkat/test_runtime_mounting.py -v
```

Expected: FAIL，`parse_mcp_config` 未定义。

- [ ] **Step 3: 实现 `parse_mcp_config()`**

要求：

- 解析 `[servers.<name>]`
- 只支持 `http` / `sse` / `stdio`
- `http` / `sse` -> `HttpMCPConfig`
- `stdio` -> `StdioMCPConfig`
- 未知 transport 抛 `ValueError`
- 透传 `timeout`
- 不解析 `owner` / `connection`

- [ ] **Step 4: 实现 `mount_mcps()`**

要求：

- 调用 `workspace.list_mcps(agent_id=..., session_id=...)`
- 已存在同名 MCP 则跳过
- 新 MCP 调用 `workspace.add_mcp(...)`
- 不吞异常，不重复挂载

- [ ] **Step 5: 运行测试确认通过**

```bash
pytest tests/meerkat/test_runtime_mounting.py -v
```

Expected: PASS。

- [ ] **Step 6: Commit**

```bash
git add src/meerkat/surfaces/design_agent_compat/runtime_mounting.py tests/meerkat/test_runtime_mounting.py
git commit -m "feat(meerkat): mount persisted mcp config"
```

---

### Task 2: Skills ZIP 挂载

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/runtime_mounting.py`
- Test: `tests/meerkat/test_runtime_mounting.py`

**Interfaces:**
- Consumes: `parse_mcp_config(...)`
- Produces: `mount_skills(workspace_service: WorkspaceService, workspace: WorkspaceBase, config: MeerkatConfig, *, agent_id: str) -> None`

**Steps:**

- [ ] **Step 1: 写失败测试**

```python
def test_mount_skills_installs_all_customization_zips():
    ...
```

测试要求：

- 在 `customizations/skills/` 下准备至少两个合法 skill ZIP
- 断言 `workspace_service.install_skill()` 被调用两次
- 断传 `archive_format="zip"`
- 断传对应 skill 名称

- [ ] **Step 2: 运行测试确认失败**

```bash
pytest tests/meerkat/test_runtime_mounting.py -v
```

Expected: FAIL，`mount_skills()` 未定义。

- [ ] **Step 3: 实现 `mount_skills()`**

要求：

- 读取 `customizations/skills/*.zip`
- 通过 `workspace.list_skills(agent_id=...)` 检查已存在名称
- 已存在同名 skill 则跳过
- 新 skill 调用 `workspace_service.install_skill(...)`
- 使用异步字节流，不自行解包 ZIP

- [ ] **Step 4: 运行测试确认通过**

```bash
pytest tests/meerkat/test_runtime_mounting.py -v
```

Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add src/meerkat/surfaces/design_agent_compat/runtime_mounting.py tests/meerkat/test_runtime_mounting.py
git commit -m "feat(meerkat): mount persisted skills"
```

---

### Task 3: 接入 HTTP thread 与 A2A runtime

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/threads.py`
- Modify: `src/meerkat/surfaces/design_agent_compat/a2a.py`
- Test: `tests/meerkat/test_runtime_mounting.py`

**Interfaces:**
- Consumes: `mount_mcps(...)`
- Consumes: `mount_skills(...)`
- Produces: `mount_runtime(app: FastAPI, config: MeerkatConfig, *, agent_id: str, session_id: str) -> None`

**Steps:**

- [ ] **Step 1: 写失败测试**

```python
def test_http_thread_mounts_runtime_before_chat_service_run():
    ...

def test_a2a_mounts_runtime_before_chat_service_run():
    ...
```

测试要求：

- 断言 `ChatService.run()` 前调用了 `mount_runtime()`
- 断言 HTTP thread 与 A2A 共用同一挂载函数
- 断言挂载时传入正确的 `agent_id` 和 `session_id`

- [ ] **Step 2: 运行测试确认失败**

```bash
pytest tests/meerkat/test_runtime_mounting.py -v
```

Expected: FAIL，`mount_runtime()` 未接入。

- [ ] **Step 3: 实现 `mount_runtime()`**

要求：

- 通过 `app.state.workspace_service.resolve(...)` 获取 workspace
- 调用 `mount_mcps(...)`
- 调用 `mount_skills(...)`
- 不修改 `src/agentscope/`

- [ ] **Step 4: 在 `ensure_thread()` 后、`ChatService.run()` 前调用**

要求：

- HTTP thread 路径调用 `mount_runtime(...)`
- A2A 路径调用同一个 `mount_runtime(...)`
- 两条路径不得各自实现一套挂载逻辑

- [ ] **Step 5: 运行测试确认通过**

```bash
pytest tests/meerkat/test_runtime_mounting.py -v
```

Expected: PASS。

- [ ] **Step 6: 运行 Meerkat 全量测试**

```bash
pytest tests/meerkat -v
```

Expected: PASS。

- [ ] **Step 7: Commit**

```bash
git add src/meerkat/surfaces/design_agent_compat/threads.py src/meerkat/surfaces/design_agent_compat/a2a.py tests/meerkat/test_runtime_mounting.py
git commit -m "feat(meerkat): mount runtime for mcp and skills"
```

---

### Task 4: 契约验收与文档同步

**Files:**
- Modify: `tests/meerkat/test_design_agent_contract.py`
- Modify: `docs/meerkat/v2.0.13/R1/CHANGELOG.md`
- Modify: `docs/meerkat/v2.0.13/R1/plans/MCP与Skills运行时挂载执行计划.md`

**Interfaces:**
- Consumes: 所有前序任务

**Steps:**

- [ ] **Step 1: 写契约验收测试**

覆盖：

- 写入 MCP 后，新 session 能看到该 MCP
- 上传 skill 后，新 session 能看到该 skill
- A2A 与 HTTP thread 使用同一挂载路径
- 重复挂载不会产生重复 MCP / skill

- [ ] **Step 2: 运行契约测试**

```bash
pytest tests/meerkat/test_design_agent_contract.py -v
```

Expected: PASS。

- [ ] **Step 3: 更新 CHANGELOG**

记录：

- Added: MCP runtime mounting
- Added: Skills runtime mounting
- Known Issues: Managed Deep Agents 专属 `owner = "user"` / `connection` 不支持

- [ ] **Step 4: 运行全量 Meerkat 测试**

```bash
pytest tests/meerkat -v
```

Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add tests/meerkat/test_design_agent_contract.py docs/meerkat/v2.0.13/R1/CHANGELOG.md docs/meerkat/v2.0.13/R1/plans/MCP与Skills运行时挂载执行计划.md
git commit -m "test(meerkat): verify mcp and skill runtime mounting"
```

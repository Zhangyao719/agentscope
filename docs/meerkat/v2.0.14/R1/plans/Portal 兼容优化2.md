# Portal 兼容优化 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align Portal Agent Instruction with the Agent record, keep MCP as A2A / Thread append-only config, and make Model a validated global A2A / Thread config refreshed before every run.

**Architecture:** Meerkat customizations remain a compatibility surface over AgentScope storage. Agent Instruction reads and writes the single Agent record directly. MCP continues to use `mcp.toml` with append-only mounting. Model uses `model.json` plus the fixed `meerkat-model` credential, and is validated before thread/session creation and refreshed on every run.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic, pytest, AgentScope storage.

**Spec:** `docs/meerkat/v2.0.14/R1/specs/Portal 兼容优化2.md`

## Global Constraints

- 不修改 `src/agentscope/` 内核。
- 保持 Portal 路由、方法、operationId、成功响应 schema 不变。
- Agent Instruction 的唯一事实源是 `AgentData.system_prompt`。
- MCP 保留 `mcp.toml`，追加挂载，不与 Console workspace MCP 同步。
- Model 保留 `model.json` 和固定 `meerkat-model` credential，作为 A2A / Thread 全局配置。
- 每次 A2A / Thread run 前刷新当前 session 的 `chat_model_config`。
- `fallback_chat_model_config` 本轮不配置。
- 无可用 Model 配置时返回明确错误，不回落隐藏默认模型。
- 全程 TDD：先写失败测试，再实现。
- `/api/customizations` 保持公开；`/admin/customizations` 继续要求 management token。

## Review Focus

- Portal GET 的 `prompt` 必须来自当前 Agent 记录，而不是缓存或 `prompt.txt`。
- Portal PUT / DELETE prompt 必须重新读取 Agent，并只更新 `system_prompt`。
- Model 配置缺失或 credential 不存在时，必须在创建 session / thread 之前失败。
- 已有 session 的 `chat_model_config` 必须在每次 run 前刷新为当前 `model.json`。
- MCP 的追加式挂载语义不能被本需求改变。

---

### Task 1: Agent Instruction direct storage

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/customizations.py`
- Modify: `src/meerkat/surfaces/design_agent_compat/threads.py`
- Test: `tests/meerkat/test_customizations.py`
- Test: `tests/meerkat/test_threads.py`

**Interfaces:**
- Produces: `async def _current_agent(app: FastAPI) -> AgentRecord`
- Consumes: existing `_agent_id(app: FastAPI) -> str`
- Consumes: `app.state.storage.get_agent` and `app.state.storage.upsert_agent`

**Steps:**

- [x] **Step 1: Write failing tests**

Add to `tests/meerkat/test_customizations.py`:

```python
def test_prompt_reads_and_writes_agent_system_prompt(tmp_path: Path):
    storage = _CredentialStorage()
    storage.agents[(AGENTSCOPE_USER_ID, "agent-1")] = AgentRecord(
        user_id=AGENTSCOPE_USER_ID,
        data=AgentData(name="agent", system_prompt="Console prompt"),
    )

    client = _client(_config(tmp_path), storage)

    get = client.get("/api/customizations", headers=MANAGEMENT)
    put = client.put(
        "/api/customizations/prompt",
        json={"text": "Portal prompt"},
        headers=MANAGEMENT,
    )
    delete = client.delete("/api/customizations/prompt", headers=MANAGEMENT)

    assert get.status_code == 200
    assert get.json()["prompt"] == "Console prompt"
    assert put.status_code == 200
    assert delete.status_code == 200
    agent = storage.agents[(AGENTSCOPE_USER_ID, "agent-1")]
    assert agent.data.system_prompt == ""
    assert not (tmp_path / "customizations" / "prompt.txt").exists()
```

Add a test proving `apply_customizations()` no longer reads `prompt.txt`:

```python
def test_apply_customizations_ignores_prompt_file(tmp_path: Path):
    ...
```

- [x] **Step 2: Run tests to verify they fail**

Run:
`pytest tests/meerkat/test_customizations.py -q`
Expected: FAIL because prompt still comes from `prompt.txt`.

- [x] **Step 3: Implement `_current_agent()` and direct prompt IO**

In `customizations.py`:

```python
async def _current_agent(app: FastAPI) -> AgentRecord:
    ...
```

Update:

- GET prompt to read `_current_agent(request.app).data.system_prompt`.
- PUT prompt to re-read the latest Agent and only update `system_prompt`.
- DELETE prompt to re-read the latest Agent and clear `system_prompt`.
- `_load_status()` to stop reading `prompt.txt`.

In `threads.py`:

- Remove the prompt branch from `apply_customizations()`.
- Keep the model branch.

- [x] **Step 4: Run tests to verify they pass**

Run:
`pytest tests/meerkat/test_customizations.py tests/meerkat/test_threads.py -q`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add src/meerkat/surfaces/design_agent_compat/customizations.py src/meerkat/surfaces/design_agent_compat/threads.py tests/meerkat/test_customizations.py tests/meerkat/test_threads.py
git commit -m "fix(meerkat): align portal prompt with agent record"
```

---

### Task 2: Model global config validation and refresh

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/threads.py`
- Modify: `src/meerkat/surfaces/design_agent_compat/customizations.py`
- Test: `tests/meerkat/test_threads.py`
- Test: `tests/meerkat/test_a2a.py`

**Interfaces:**
- Produces: `MEERKAT_MODEL_CREDENTIAL_ID = "meerkat-model"`
- Produces: `async def _chat_model_config(app: FastAPI) -> ChatModelConfig`
- Consumes: `model.json`
- Consumes: `app.state.storage.get_credential`

**Steps:**

- [x] **Step 1: Write failing tests**

Add to `tests/meerkat/test_threads.py`:

```python
def test_thread_without_model_config_returns_503_and_creates_no_session():
    ...
```

```python
def test_thread_creates_session_with_current_model_config():
    ...
```

```python
def test_thread_refreshes_existing_session_model_config_each_run():
    ...
```

Add to `tests/meerkat/test_a2a.py`:

```python
def test_a2a_without_model_config_fails_task_and_creates_no_session():
    ...
```

- [x] **Step 2: Run tests to verify they fail**

Run:
`pytest tests/meerkat/test_threads.py tests/meerkat/test_a2a.py -q`
Expected: FAIL because model config is not validated before thread creation and existing sessions are not refreshed with a shared helper.

- [x] **Step 3: Implement model config helper and refresh**

In `threads.py`:

```python
MEERKAT_MODEL_CREDENTIAL_ID = "meerkat-model"

async def _chat_model_config(app: FastAPI) -> ChatModelConfig:
    ...
```

Behavior:

1. Read `model.json`.
2. Require `model`, `credential_id`, and the credential record.
3. Return `ChatModelConfig`.
4. Raise `HTTPException(503, "Meerkat model configuration is unavailable")` on missing or invalid config.
5. Do not create or mutate a session on validation failure.

Update:

- `ensure_thread()` to validate model config before creating session/thread.
- `apply_customizations()` to refresh the current session's `chat_model_config`.
- A2A and Thread paths to use the same helper.
- `customizations.py` to import and use `MEERKAT_MODEL_CREDENTIAL_ID`.

- [x] **Step 4: Run tests to verify they pass**

Run:
`pytest tests/meerkat/test_threads.py tests/meerkat/test_a2a.py -q`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add src/meerkat/surfaces/design_agent_compat/threads.py src/meerkat/surfaces/design_agent_compat/customizations.py tests/meerkat/test_threads.py tests/meerkat/test_a2a.py
git commit -m "fix(meerkat): apply global model config to a2a threads"
```

---

### Task 3: Contract fixture update and full regression

**Files:**
- Test: `tests/meerkat/test_design_agent_contract.py`

**Interfaces:**
- Consumes: Task 1 and Task 2 implementations.

**Steps:**

- [x] **Step 1: Update legacy contract fixtures**

Update the shared test fixture to prepare the now-required global model config:

- write a valid `customizations/model.json`;
- create the fixed `meerkat-model` credential;
- provide the storage methods now consumed by prompt and model behavior.

Do not change production code in this task.

- [x] **Step 2: Run full Meerkat regression**

Run:
`pytest tests/meerkat -q`
Expected: PASS.

- [x] **Step 3: Verify ADR-002 is already recorded**

Confirm `docs/meerkat/v2.0.14/R1/ADR.md` contains the four boundary decisions:
Agent Instruction direct, MCP append-only, Model global refresh, no Console sync.



## 执行结果

- Task 1 完成：`71e2eb24` + `d10da1d3`；聚焦测试 38 passed。
- Task 2 完成：`fe9f6159` + `ec753d63`；聚焦测试 38 passed。
- Task 3 完成：`94973670`；`tests/meerkat` 118 passed。
- Final review fix wave 完成：`cdbd78e8`；`tests/meerkat` 123 passed。
- ADR-002 已记录在 `docs/meerkat/v2.0.14/R1/ADR.md`。

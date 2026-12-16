# Portal 兼容优化 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Fix non-secure-context message sending and unify Portal and Console skills in one workspace while preserving the Portal route contract.

**Architecture:** Add one frontend id helper and replace every direct `crypto.randomUUID()` call. Change Meerkat customizations from a second ZIP store to a live projection over workspace skills; Portal PUT is add-if-absent and returns 409 for an existing name. Remove skill mounting from runtime setup.

**Tech Stack:** TypeScript, React, FastAPI, pytest, Node 24 type stripping.

**Spec:** `docs/meerkat/v2.0.14/R1/specs/Portal 兼容优化1.md`

## Global Constraints

- Do not modify `src/agentscope/`.
- Do not modify the Portal frontend or backend.
- Keep `/api/customizations` routes, HTTP methods, operationId, and success response schema unchanged.
- Keep `/api/customizations` public for Portal; keep `/admin/customizations` protected by management token.
- Keep skill `description` at 1 to 1024 characters.
- Do not introduce a frontend test framework or a third skill persistence format.
- Reference the GitHub issue created for the two online defects in each fix commit as `(#1)`.

## Review Focus

- Non-secure browser: `newId()` must not throw and must return a non-empty string.
- Existing workspace skill: second Portal PUT must return 409 and must not create `name (1)`.
- Missing workspace skill: DELETE must return 404.
- Invalid ZIP or empty `description`: PUT must return 422 and must not install.
- Concurrent Portal writes: `_customization_lock` must serialize the name check and install.

---

### Task 1: Frontend Id Helper

**Files:**
- Create: `examples/web_ui/frontend/src/lib/id.ts`
- Modify: `examples/web_ui/frontend/src/context/UploadContext.tsx`
- Modify: `examples/web_ui/frontend/src/hooks/useChatQueue.ts`
- Modify: `examples/web_ui/frontend/src/hooks/useMessages.ts`
- Modify: `examples/web_ui/frontend/src/lib/pipelineVoiceSession.ts`
- Modify: `examples/web_ui/frontend/src/pages/chat/ChatViewport.tsx`
- Modify: `examples/web_ui/frontend/src/components/chat/ExternalExecutionCard.tsx`
- Modify: `examples/web_ui/frontend/src/components/chat/ChatContent.tsx`
- Modify: `examples/web_ui/frontend/src/components/chat/TextInput.tsx`

**Interfaces:**
- Produces: `export function newId(): string`.
- Consumes: `UploadContext.newTaskId()` becomes `upload-${newId()}`.

- [x] **Step 1: Run the failing helper self-check**

From `examples/web_ui/frontend`, run:

```powershell
node --experimental-strip-types --input-type=module -e "Object.defineProperty(globalThis, 'crypto', { value: {}, configurable: true }); const { newId } = await import('./src/lib/id.ts'); const id = newId(); if (!id || typeof id !== 'string') throw new Error('newId fallback failed'); console.log(id)"
```

Expected: FAIL with `ERR_MODULE_NOT_FOUND` for `./src/lib/id.ts`.

- [x] **Step 2: Add `newId()` and replace all direct callers**

Create `src/lib/id.ts` with the helper from the design. Replace all 16 unprotected `crypto.randomUUID()` calls with `newId()` and collapse `UploadContext.newTaskId()` to `upload-${newId()}`. Do not change any caller's business logic.

- [x] **Step 3: Run the TypeScript build**

From `examples/web_ui/frontend`, run:

```powershell
npm run build
```

Expected: exit code 0.

- [x] **Step 4: Run the fallback self-check**

Repeat the command from Step 1.

Expected: exit code 0 and a non-empty id. The command intentionally replaces global `crypto` with `{}` so the fallback branch runs.

### Task 2: Customizations Workspace Projection

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/customizations.py`
- Test: `tests/meerkat/test_customizations.py`

**Interfaces:**
- Consumes: `app.state.workspace_manager.get_workspace(AGENTSCOPE_USER_ID, agent_id, session_id="")`.
- Consumes: `app.state.workspace_service.install_skill(workspace, stream, "zip", name, agent_id=agent_id)`.
- Consumes: `workspace.list_skills(agent_id=agent_id)` and `workspace.remove_skill(name, agent_id=agent_id)`.
- Produces: live GET skills mapping, PUT add-if-absent with 409, DELETE with 404.

- [x] **Step 1: Write failing customizations tests**

In `tests/meerkat/test_customizations.py`, install a fake workspace manager and workspace service on the test app. Add focused assertions for:

1. GET maps a workspace `Skill` to `CustomizationSkillStatus`.
2. First PUT calls `install_skill` and returns 200.
3. Second PUT for the same name returns 409 and does not call `install_skill` or `remove_skill`.
4. DELETE an existing skill calls `remove_skill` and returns 200.
5. DELETE a missing skill returns 404.
6. Empty `description` ZIP returns 422.

- [x] **Step 2: Run the customizations tests**

Run:

```powershell
.venv\Scripts\pytest.exe tests/meerkat/test_customizations.py -q
```

Expected: the new tests FAIL because customizations still use the ZIP-store status cache.

- [x] **Step 3: Implement the workspace projection**

In `customizations.py`:

1. Stop loading skills from `data/customizations/skills`.
2. Resolve the single agent and workspace through `app.state.workspace_manager`.
3. On GET, replace `status.skills` with the mapped result of `workspace.list_skills()`.
4. On PUT, validate the ZIP first, then under `_customization_lock` check the name and install only if absent.
5. On DELETE, under `_customization_lock` check the name, return 404 if absent, then remove.
6. Do not rename routes or change response models.

- [x] **Step 4: Run the customizations tests**

Repeat:

```powershell
.venv\Scripts\pytest.exe tests/meerkat/test_customizations.py -q
```

Expected: PASS.

### Task 3: Remove Skill Mounting

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/runtime_mounting.py`
- Test: `tests/meerkat/test_runtime_mounting.py`

**Interfaces:**
- Produces: `mount_runtime()` handles MCP mounting only.

- [x] **Step 1: Update runtime tests**

Delete assertions and fixtures that expect `mount_skills()` or skill ZIP installation. Keep all MCP mount and error-propagation tests.

- [x] **Step 2: Run the focused runtime tests**

Run:

```powershell
.venv\Scripts\pytest.exe tests/meerkat/test_runtime_mounting.py -q
```

Expected: FAIL while `mount_skills()` still exists.

- [x] **Step 3: Remove the obsolete mounting path**

Delete `mount_skills()`, `_skill_stream()`, the `mount_runtime()` skill call, and now-unused imports. Keep MCP mounting and A2A / Thread call sites unchanged.

- [x] **Step 4: Run the focused runtime tests**

Repeat:

```powershell
.venv\Scripts\pytest.exe tests/meerkat/test_runtime_mounting.py -q
```

Expected: PASS.

### Task 4: Regression And Online Acceptance

**Files:**
- No new implementation files.
- Verify: `tests/meerkat`
- Verify: `examples/web_ui/frontend`

**Interfaces:**
- Consumes: all changes from Tasks 1-3.

- [x] **Step 1: Run the Meerkat regression suite**

Run:

```powershell
.venv\Scripts\pytest.exe tests/meerkat -q
```

Expected: exit code 0.

- [x] **Step 2: Run frontend build and fallback check**

Run `npm run build` and the Node fallback command from Task 1.

Expected: both commands exit 0.

- [x] **Step 3: Deploy and validate online**

Validate:

1. `http://<内网IP>:5173` can send a message with no `crypto.randomUUID` error.
2. Portal `api_customizations_get` proxy URL returns the same skills as Console.
3. First Portal skill upload succeeds.
4. Second upload with the same name returns 409 and does not create `name (1)`.
5. DELETE an existing skill removes it from both views.

- [x] **Step 4: Commit the fixes**

Commit with the GitHub issue reference:

```text
fix(meerkat): restore console input and unify portal skills (#1)
```

## 执行结果

- 设计定稿：`fc4f4a1d`
- Console 输入修复：`5b37d7ab fix(web-ui): add secure-context-safe id helper (#1)`
- Skill workspace 投影：`26b4ae73 fix(meerkat): project customizations skills into workspace (#1)`
- 移除旧 skill 挂载：`ce4b4667 refactor(meerkat): remove obsolete skill mounting (#1)`
- 契约测试对齐：`308559be test(meerkat): align contract suite with workspace skills (#1)`
- 后续全量回归：`pytest tests/meerkat -q` → `143 passed, 1 warning`
- 前端 build：通过；仅既有 chunk 体积警告。
- 线上验收：Console 内网 HTTP 发送恢复；Portal Skill 与 Console 同源；A2A 匿名调试已另行交付。

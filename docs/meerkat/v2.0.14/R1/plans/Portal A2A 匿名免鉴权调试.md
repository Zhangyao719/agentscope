# Portal A2A 匿名免鉴权调试计划（v2.0.14 / R1 后续）

> **执行方式：** subagent 按 TDD 实现，主线程 review 与回归。

**Goal:** 增加 `MEERKAT_A2A_ALLOW_ANONYMOUS` 开关，让 Portal A2A 调试台可以免鉴权调用 Meerkat 实例，同时保持普通 Thread API 和旧 authenticated task 的安全边界。

**Spec:** `docs/meerkat/v2.0.14/R1/requirement/Portal A2A 匿名免鉴权调试.md`

## Global Constraints

- 不修改 `src/agentscope/` 内核。
- 默认 `false`，不改变现有生产行为。
- 匿名模式所有 A2A 客户端统一使用 `a2a-anonymous`。
- 普通 Thread API 仍要求 caller token。
- `a2a-` 前缀保留给适配器，普通 Thread API 不能创建。
- 旧 authenticated A2A task / 文件不能被匿名身份读取。
- Portal 路由、方法、operationId、成功响应 schema 不变。

## Task 1: 配置与 AgentCard

**Files:**
- Modify: `src/meerkat/config.py`
- Modify: `src/meerkat/surfaces/design_agent_compat/a2a.py`
- Test: `tests/meerkat/test_launcher_config.py`
- Test: `tests/meerkat/test_a2a.py`

**Steps:**

- [x] 增加 `MeerkatConfig.a2a_allow_anonymous: bool = False`。
- [x] 解析 `MEERKAT_A2A_ALLOW_ANONYMOUS`，严格 bool。
- [x] 默认模式 AgentCard 声明 bearer security。
- [x] 匿名模式 AgentCard 去掉 security 声明。
- [x] 补配置和 AgentCard 测试。

## Task 2: A2A 匿名身份

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/a2a.py`
- Test: `tests/meerkat/test_a2a.py`

**Steps:**

- [x] 新增 `ANONYMOUS_A2A_CALLER = "a2a-anonymous"`。
- [x] 匿名模式 `_CallerContextBuilder` 使用共享身份。
- [x] 匿名模式支持 `SendMessage` / `SendStreamingMessage` / `GetTask` / `ListTasks`。
- [x] 匿名模式携带 token 时仍使用共享身份。
- [x] 旧 authenticated task 对匿名身份不可见。

## Task 3: 文件下载与线程前缀

**Files:**
- Modify: `src/meerkat/surfaces/design_agent_compat/threads.py`
- Test: `tests/meerkat/test_threads.py`
- Test: `tests/meerkat/test_a2a.py`

**Steps:**

- [x] 匿名模式允许下载 `a2a-` 线程文件。
- [x] 普通线程文件仍要求 token。
- [x] 普通 Thread API 不能创建 `a2a-` 前缀线程。
- [x] 旧 authenticated `a2a-` 文件匿名访问返回 404。

## Task 4: 回归与文档

**Files:**
- Modify: `docs/meerkat/本地开发文档.md`
- Modify: `docs/meerkat/RTX4090 本地部署文档.md`
- Modify: `docs/meerkat/README.md`
- Modify: `docs/meerkat/v2.0.14/R1/ADR.md`

**Steps:**

- [x] `pytest tests/meerkat -q` 全部通过。
- [x] 部署文档补充 `MEERKAT_A2A_ALLOW_ANONYMOUS=false` 和安全警告。
- [x] 本地开发文档补充匿名调试说明。
- [x] ADR 记录匿名 A2A 安全边界。
- [x] 提交并推送 `feature/dev`。

## 执行结果

- 实现提交：`c4d667da feat(meerkat): add anonymous a2a access switch`
- 安全测试补充：`06466d87 test(meerkat): cover anonymous a2a file isolation`
- 聚焦测试：`48 passed, 1 warning`
- 全量测试：`130 passed, 1 warning`
- Review：两次 review 均 Approved，无 Critical / Important。
- 生产开启方式：`MEERKAT_A2A_ALLOW_ANONYMOUS=true` 并重启后端。

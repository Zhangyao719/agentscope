# Console 输入框发送失败修复计划（v2.0.14 / R1 后续）

> **执行方式：** subagent 按 TDD 实现，主线程 review 与回归。

**Goal:** 在非 secure context 下恢复 Web Console 聊天发送能力，覆盖 `@agentscope-ai/agentscope/message` 内部对 `crypto.randomUUID()` 的调用。

**Spec:** `docs/meerkat/v2.0.14/R1/requirement/Console 输入框发送失败.md`

## Global Constraints

- 不修改后端 API 和消息结构。
- 不升级依赖。
- 不改 HTTPS。
- polyfill 必须在 `App` 渲染前执行。
- 不覆盖浏览器原生 `crypto.randomUUID`。
- 修复 commit 引用 issue `(#3)`。

## Task 1: 全局 crypto.randomUUID polyfill

**Files:**
- Modify: `examples/web_ui/frontend/src/main.tsx`
- Test: `examples/web_ui/frontend/src/lib/cryptoPolyfill.test.ts` 或等价最小自检

**Steps:**

- [x] 写一个最小失败测试：模拟 `crypto.randomUUID` 缺失，断言 `UserMsg` 或等价路径可构造。
- [x] 运行测试，确认失败原因是 `crypto.randomUUID is not a function`。
- [x] 在 `main.tsx` 顶部添加 polyfill。
- [x] 运行测试，确认通过。
- [x] 运行 `npm run build`。

## Task 2: 回归与提交

**Files:**
- Modify: `examples/web_ui/frontend/src/main.tsx`

**Steps:**

- [x] `npm run build`
- [x] `pytest tests/meerkat -q`
- [x] `git diff --check`
- [x] 提交：`69db2288` + `668d91ec`

## 执行结果

- 记录提交：`a5cbff69`
- 修复提交：`69db2288 fix(web-ui): polyfill crypto.randomUUID for insecure origins (#3)`
- Review 修复：`668d91ec fix(web-ui): guard missing crypto object in polyfill (#3)`
- 自检：`node examples/web_ui/frontend/scripts/verify-crypto-random-uuid-polyfill.mjs` 通过
- 前端 build：`npm run build` 通过，仅既有 chunk 体积警告
- 回归：`pytest tests/meerkat -q` → `143 passed, 1 warning`
- `git diff --check`：通过

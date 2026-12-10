# Portal 兼容优化调研（v2.0.14 / R1 后续）

> 调研时间：2026-12-09，方式为线上服务器实测（RTX4090 生产实例）+ 本地源码核对。
> 对应需求：`docs/meerkat/v2.0.14/R1/requirement/Portal 兼容优化1.md`

## 1. 问题一：Console 输入框 secure context 报错

### 1.1 现象

通过 `http://192.168.60.110:5173` 打开 Web Console，输入框无法发送消息，浏览器
控制台报：

```text
Uncaught (in promise) TypeError: crypto.randomUUID is not a function
    at handleSend (TextInput.tsx:405:17)
```

### 1.2 根因

`crypto.randomUUID` 只在 secure context（HTTPS 或 `localhost`）暴露；内网
IP + HTTP 的访问方式不属于 secure context，该函数为 `undefined`。
`handleSend` 生成消息 id 时直接抛 `TypeError`，请求未发出。

### 1.3 调用点清单

全前端共 17 处 `crypto.randomUUID()`，仅 `UploadContext.tsx` 一处带 fallback：

```text
已保护（1 处）：
  context/UploadContext.tsx:163

未保护（16 处）：
  pages/chat/ChatViewport.tsx            3 处
  lib/pipelineVoiceSession.ts            1 处
  hooks/useChatQueue.ts                  2 处
  hooks/useMessages.ts                   6 处
  components/chat/TextInput.tsx          1 处
  components/chat/ExternalExecutionCard.tsx 1 处
  components/chat/ChatContent.tsx        1 处
```

发送链路会经过 `TextInput` → `useChatQueue` → `useMessages`，因此只修
`TextInput` 一处不完整。

### 1.4 现有 fallback 模式（UploadContext.tsx）

```ts
function newTaskId(): string {
    if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
        return crypto.randomUUID();
    }
    return `upload-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}
```

该模式只服务上传任务 id（`upload-` 前缀），其它模块不会调用它。上传类功能在
HTTP 环境可用、聊天发送不可用，与线上现象一致。

### 1.5 引入来源与绕过方式

- 引入来源：上游提交 `22ac303f`（`refactor(workspace): add e2b and docker
  workspace, and the web ui & example (#1650)`），早于 R1 合并。
- 临时绕过（不改代码）：SSH 隧道访问 `http://localhost:15173`，
  `localhost` 属于 secure context。

## 2. 问题二：Skill 双存储现状

### 2.1 Console 侧链路

```text
Web Console「添加技能」（上传文件夹）
→ POST /workspace/skill/upload（manifest 分片，内核路由现场转 tar）
→ WorkspaceService.install_skill(format="tar")
→ examples/agent_service/workspaces/<agent_id>/skills/<agent_id>/<name>/
   （解包目录，含 SKILL.md）
```

同名行为来自 `LocalWorkspace.add_skill()`：同名且 `SKILL.md` hash 相同会
跳过；同名但 hash 不同会把 agent-facing name 追加成 `name (1)`。它没有
覆盖语义。

线上实证：`GET /workspace/skill?agent_id=989d...&session_id=237fb...`
返回 `product-definition-moat` 完整 skill（description + SKILL.md），
落盘目录为
`workspaces/989d.../skills/989d.../product-definition-moat`。

### 2.2 Portal 侧链路

```text
Portal「Skill 管理」上传 ZIP
→ PUT /api/customizations/skills/{name}
→ data/customizations/skills/{name}.zip
→ A2A / Thread run 前 mount_runtime() → mount_skills()
→ 同名跳过；未同名才 install_skill(format="zip")
```

Portal 列表读取链路（三层透传）：

```text
浏览器（Portal :8102）
→ Portal 后端 web-api 通用代理：
   /api/environments/production/agents/<agent>/versions/<ver>/
   web-api/operations/get_customizations_api_customizations_get
   ?web_api_url=http://192.168.60.110:8766
→ Meerkat 实例 GET /api/customizations
→ 扫 data/customizations/skills/*.zip，解析 SKILL.md frontmatter
```

线上实证：Portal 返回体与服务器本地 `curl /api/customizations` 结果逐字节一致：

```json
{"restart_required":false,"prompt":"","mcp":"","skills":[],
 "model":{"model":"deepseek-flash","base_url":"https://api.deepseek.com"}}
```

`skills: []` 为实例源头返回（`data/customizations/` 下无 ZIP），非 Portal
展示问题。operationId `api_customizations_get` 由 FastAPI 按路由路径生成，
路径 / 方法不变即稳定。

鉴权边界：Meerkat 把同一个 customizations router 挂载两次。
`/api/customizations` 不挂 management token，供 Portal 免鉴权访问；
`/admin/customizations` 挂 `verify_management_token`。management token
不保护 `/api/customizations`。

### 2.3 展示字段来源

`_skill_description()`（customizations.py）逐 ZIP 校验并解析：

- `name`：ZIP 文件名去掉 `.zip`；且要求 frontmatter `name` 与之相等。
- `description`：ZIP 内 `SKILL.md` frontmatter 的 `description`（1-1024 字符）。
- `editable`：硬编码 `true`。
- 校验：`SKILL.md` 在根目录或 `<name>/` 下，ZIP ≤64 MiB、≤512 文件。

### 2.4 双存储互不相通的实证

- Console 上传 → Portal 列表不显示（`GET /api/customizations` 不读 workspace）。
- Portal 上传 → workspace 同名跳过（`mount_skills` 先查
  `workspace.list_skills`，同名 `continue`），不会覆盖已有版本。

## 3. 统一方案可行性验证

### 3.1 无 session 的 workspace resolve

- `app.state.workspace_manager` 为公开依赖（`deps.py get_workspace_manager`）。
- `LocalWorkspaceManager.get_workspace()` 不传 `workspace_id` 时按
  `(user_id, agent_id)` 确定性分配并从 `basedir/agent_id` 重建，
  `session_id` 可传空，正好满足实例级 customizations API 无 chat session
  的场景。
- 工作目录确定性意味着与 Console 侧是同一个 workspace。

### 3.2 读写接口

```text
读：workspace.list_skills(agent_id=...) → Skill(name, description, ...)
写：workspace_service.install_skill(workspace, stream,
     Literal["zip","tar","tar.gz"], name, agent_id=...)
删：workspace.remove_skill(name, agent_id=...)
```

均为公开接口，不触碰 `src/agentscope/` 内核；Portal 继续收 ZIP、Console 继续
收文件夹，最终在 workspace 中是同一种解包目录形态，ZIP 不落盘。

### 3.3 Portal 契约稳定性

Portal 按 OpenAPI operationId 代理，只要不重命名 `/api/customizations` 的路由
路径与方法，operationId 不变，Portal 侧零改动。

## 4. 线上已闭环事项（仅追溯，不属于本需求）

以下问题在 R1 上线过程中已处理并记录，无需新开发：

1. `data/customizations/model.json` 引用已删除的 `meerkat-model` 凭证导致
   A2A 新任务失败：已于线上改为现存 `deepseek_credential`，并补充到部署文档
   排障章节。
2. `caller_tokens` 文档格式写反（代码要求 `caller: token`）及缺线上更新章节：
   已随 `docs(meerkat): add online update runbook`（`6558c165`）修正。

## 5. 边界与风险

1. **远端 workspace**：当前生产为 `LocalWorkspaceManager`，管理写入按 agent
   直连安全；后续切 Docker / E2B 时，管理写入应包进 `lease_workspace()`
   生命周期（与 R1 的 lease 结论同一条规则）。
2. **operationId 约束**：实现时不得重命名路由函数或路径，否则 Portal 代理
   URL 404。
3. **Portal 前端渲染**：`skills` 从空列表变为非空后的前端展示未实测，
   统一后需用真实 Portal 请求核对一次。
4. **同名冲突**：设计评审后确定 Portal PUT 采用 add-if-absent，同名返回
   409，不做覆盖，避免 `name (1)` 追加条目无法通过 slug 路由删除。
5. **Console 上传的同名新版本不会自动回流**：Console 仍沿用 workspace 原生
   add 语义；Portal 列表随 workspace 即时更新，但来源不做区分。

## 6. 结论

两项均可实施：

1. 输入框问题：提取共享 id helper 并替换 16 处裸调，小改动、不碰内核。
2. Skill 统一：customizations skills API 改为 workspace 薄封装，删除
   `mount_skills`；PUT 采用 add-if-absent，同名返回 409。路由、方法、
   operationId、成功响应 schema 不变，Portal 代理 URL 不变；属兼容层存储
   边界变更，须记入 `v2.0.14/R1/ADR.md`。

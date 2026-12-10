# Portal 兼容优化 1（v2.0.14 / R1 后续）

## 1. 背景

R1「上游升级兼容」已于 2026-12-09 完成上线（`2.0.14dev`），部署验证清单全部通过。
线上真实使用测试中发现两类兼容问题，属于 R1 的后续 bug 修复与优化，不另开 R2：

1. Web Console 通过 `http://<内网IP>:5173` 访问时，输入框无法发送消息，浏览器报
   `TypeError: crypto.randomUUID is not a function`。
2. Portal「Skill 管理」与 Web Console 的 Skill 分属两套互不相通的存储，同一 Agent
   出现两份互不相同的 Skill 清单，管理语义不合理。

## 2. 目标

- 内网 HTTP 直连访问 Web Console 时，聊天发送链路完整可用。
- Portal「Skill 管理」与 Web Console 的 Skill 统一到同一份 workspace 存储，
  单一事实源；Portal 上传遇到同名 Skill 时返回 409，不做覆盖。
- 保持 Portal 现有对接方式零改动：路由、方法、operationId、响应 schema 全部不变。

## 3. 需求

### 3.1 Console 输入框 secure context 兼容

**事实：**

- `crypto.randomUUID()` 仅在 secure context（HTTPS / `localhost`）可用；
  生产部署文档支持的内网 HTTP 直连访问不属于 secure context。
- 前端共 17 处调用，仅 `UploadContext.tsx` 一处有 fallback；其余 16 处裸调。
- 发送链路除 `TextInput.tsx` 外还会经过 `useChatQueue`、`useMessages` 的
  optimistic id 生成，单点修复不完整。
- 该用法由上游提交 `22ac303f`（PR #1650）引入，非 R1 合并引入。

**要求：**

- 提取共享 id helper：`randomUUID` 可用则用之，否则按 `UploadContext.newTaskId`
  同款模式降级（`Date.now()` + 随机串）。
- 替换全部 16 处未保护的调用点，`UploadContext` 收编为同一实现。
- 补最小自检：stub 掉 `crypto.randomUUID` 后 `newId()` 不抛错且返回非空
  id；线上再以内网 HTTP 直连发送做端到端验收。
- 按仓库守则第 5 条，先建 GitHub issue 记录现象与定位结论，修复 commit 带 `(#N)`。

### 3.2 Portal 与 Console 的 Skill 统一存储

**事实：**

- Console：`POST /workspace/skill/upload`（文件夹分片，内核路由现场转 tar）
  → `install_skill(format="tar")` → workspace 解包目录。
- Portal：`PUT /api/customizations/skills/{name}`（ZIP）
  → `data/customizations/skills/*.zip` → run 前 `mount_skills()` 挂载，同名跳过。
- Portal 列表：`GET /api/customizations` 扫 ZIP 目录并解析 `SKILL.md`；
  Portal 前端经其通用 web-api 代理（operationId `api_customizations_get`）转发，
  响应结构透传，无二次加工。
- 可行性已验证：`app.state.workspace_manager` 可不依赖 chat session 按 agent
  确定性 resolve workspace（`LocalWorkspaceManager`）；`list_skills` /
  `install_skill` / `remove_skill` 均为公开接口，无需修改内核。
- Console 侧 `LocalWorkspace.add_skill()` 无覆盖语义：同名且 `SKILL.md`
  hash 相同会跳过，同名但内容不同会追加 `name (1)`；因此 Portal 管理入口
  不能复用“先删后装”来模拟覆盖。

**要求：**

- `GET /api/customizations` 的 skills 数据源改为 `workspace.list_skills()`，
  字段映射 `name / description / editable`，响应 schema 不变。
- `PUT /api/customizations/skills/{name}`：保留现有 ZIP 校验（`SKILL.md` 位置、
  frontmatter、64 MiB / 512 文件、description 1-1024 字符）；解析单 Agent 并
  resolve workspace 后，若同名已存在返回 409，否则调用 `install_skill()`；
  ZIP 用完即弃，不落盘。
- `DELETE /api/customizations/skills/{name}` 改为 `workspace.remove_skill()`；
  删除不存在的 Skill 时返回 404。
- 删除 `mount_skills()` 及其调用：不再存在第二份需要挂载的存储。
- `data/customizations/skills/` 目录退役（线上当前为空，零迁移成本）。

**设计约束：**

- `/api/customizations` 的路由路径、HTTP 方法、operationId、响应 schema 是对外
  契约，统一改造只换数据源、不换契约，Portal 的代理 URL 必须保持可用。
- `/api/customizations` 维持 Portal 兼容入口的公开访问；
  `/admin/customizations` 维持 management token 保护。management token 不保护
  `/api/customizations`。
- Portal 以 ZIP 为入口格式，Console 以文件夹为入口格式，二者经 `install_skill`
  收敛到同一 workspace 存储；统一层禁止引入第三种持久化格式。

## 4. 非目标

- 不做跨存储的"谁后改谁赢"时间戳竞速（统一后无意义）。
- 不修改 `src/agentscope/` 内核。
- 不改 Portal 前端 / 后端。
- 不处理与本两项无关的其它线上问题。

## 5. 验收标准

1. 内网 HTTP 直连 `http://<内网IP>:5173` 能正常发送消息，浏览器无
   `crypto.randomUUID` 报错。
2. Portal「Skill 管理」与 Web Console 显示同一批 Skill，数据一致。
3. Portal 首次上传某个 Skill 成功；再次上传同名 ZIP 返回 409，workspace 中
   只保留一个同名 Skill，不产生 `name (1)`。
4. Portal 的 web-api 代理 URL（依赖 operationId `api_customizations_get`）
   保持可用，响应 schema 不变。
5. `pytest tests/meerkat -q` 全部通过。
6. Skill 存储边界变更记录到 `v2.0.14/R1/ADR.md`。

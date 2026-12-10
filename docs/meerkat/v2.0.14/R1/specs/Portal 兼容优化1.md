# Portal 兼容优化1（v2.0.14 / R1 后续）

对应需求：`docs/meerkat/v2.0.14/R1/requirement/Portal 兼容优化1.md`
对应调研：`docs/meerkat/v2.0.14/R1/research/Portal 兼容优化1.md`

## 1. 背景

R1 上线后线上测试发现两类兼容问题：Console 在内网 HTTP 下无法发送消息；
Portal「Skill 管理」与 Console 的 Skill 分属两套互不相通的存储。本设计给出
两项修复的方案选择与实现边界，不改变 R1 已交付的对外契约。

## 2. 目标

- 内网 HTTP 直连访问 Console 时，聊天发送链路完整可用。
- Portal 与 Console 的 Skill 统一到 workspace 单一事实源；Portal 上传同名
  Skill 返回 409，不做覆盖。
- Portal 的 web-api 代理 URL、路由、方法、operationId、响应 schema 零变化。
- 不修改 `src/agentscope/` 内核。

## 3. 非目标

- 不实现同名覆盖，也不改变 Console 上传的原生添加语义。
- 不为前端 id helper 单独引入测试框架。
- 不改 Portal 前端 / 后端。
- 不引入第三种 Skill 持久化格式。

## 4. 方案选择

### 4.1 Console 输入框

**方案 A：只修 `TextInput.tsx` 一处。**
发送链路随后在 `useChatQueue`、`useMessages` 再次裸调 `randomUUID`，
修完仍会炸。结论：不采用。

**方案 B：每处复制 `UploadContext` 的 fallback。**
16 份重复实现，后续维护各自漂移。结论：不采用。

**方案 C：提取共享 id helper，全部收编（采用）。**
一个实现、17 处调用同源；`randomUUID` 可用走标准路径，不可用走降级路径。

### 4.2 Skill 统一

**方案 A：保留双存储，加 merge / 覆盖规则。**
两份事实源仍在，同名、删除、可见性都要各自定义，复杂度最高。结论：不采用。

**方案 B：双向同步 + last-write-wins。**
workspace 侧 `updated_at` 当前恒为 `0.0`，没有可比时间戳；Console 上传路由
在上游内核，写回 customizations 需要改内核或引入后台同步任务。结论：不采用。

**方案 C：workspace 单一事实源，customizations 改为薄封装（采用）。**
Portal 的三个 Skill 操作全部改走 workspace 公开接口；第二份 ZIP 存储与
`mount_skills` 整体删除。PUT 采用 add-if-absent 语义：同名已存在返回 409，
不存在才安装。这个选择避免模拟覆盖所需的“先删后装”复合写，也不会产生
Portal 无法按 slug 路由删除的 `name (1)` 条目。

## 5. 总体设计

### 5.1 前端 id helper

新增 `examples/web_ui/frontend/src/lib/id.ts`：

```ts
export function newId(): string {
	if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
		return crypto.randomUUID();
	}
	return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}
```

改动范围：

- 16 处裸调 `crypto.randomUUID()` 全部替换为 `newId()`。
- `UploadContext.newTaskId()` 收编为 `upload-${newId()}`，删除本地重复实现。
- 不改任何调用点的业务逻辑，只换 id 生成来源。

验证方式：

1. `npm run build`（含 `tsc -b`）。
2. 最小降级自检：在 Node 中把 `globalThis.crypto` 替换为 `{}`，导入
   `newId()`，断言不抛错且返回非空字符串。
3. 部署后内网 HTTP 直连实测发送。

前端当前没有测试框架，不为一个纯函数引入整套 vitest；以上自检只覆盖
helper 降级分支，完整浏览器行为仍以线上 HTTP 验收为准。

### 5.2 Skill 统一架构

统一后：

```text
Console「添加技能」（文件夹）
→ /workspace/skill/upload → tar → install_skill
                                          \
                                           → workspace 解包目录（唯一存储）
                                          /
Portal「Skill 管理」（ZIP）
→ PUT /api/customizations/skills/{name}
→ ZIP 校验 → 同名检查 → 已存在: 409 / 不存在: install_skill

读：GET /api/customizations ← workspace.list_skills()
删：DELETE /api/customizations/skills/{name} → workspace.remove_skill()
```

### 5.3 customizations API 改造

数据源切换，契约不变：

- **GET**：`workspace.list_skills(agent_id=...)` 映射为
  `CustomizationSkillStatus(name=skill.name, description=skill.description or "",
  editable=True)`。字段、顺序、schema 不变。
- **PUT**：保留 `_skill_description(name, content)` 全部 ZIP 校验；解析单
  Agent（复用 threads 的 `_agent_id`），resolve workspace 后，
  `workspace.list_skills(agent_id=...)` 中若已有同名 Skill 则返回 409；
  否则调用 `workspace_service.install_skill(workspace, zip 流, "zip",
  name, agent_id=...)`。同名检查与安装都在既有 `_customization_lock`
  内执行，避免并发 Portal PUT 穿透。ZIP 用完即弃，不落盘。
- **DELETE**：先通过 `workspace.list_skills(agent_id=...)` 确认存在；
  不存在返回 404，存在再调用 `workspace.remove_skill(name, agent_id=...)`。
- **workspace resolve**：`app.state.workspace_manager.get_workspace(
  AGENTSCOPE_USER_ID, agent_id, session_id="")`，
  不依赖任何 chat session；`LocalWorkspaceManager` 按 agent 确定性重建，
  与 Console 是同一份存储。

### 5.4 mount_runtime 简化

- 删除 `mount_skills()`、`_skill_stream()` 及 `mount_runtime()` 中的调用。
- `mount_runtime()` 保留 MCP 挂载职责，docstring 同步收窄。
- A2A / Thread 的调用点不动。

### 5.5 契约保持清单（review 重点）

| 项 | 约束 |
| --- | --- |
| 路由路径 | `/api/customizations`、`/api/customizations/skills/{name}` 不变 |
| HTTP 方法 | GET / PUT / DELETE 不变 |
| operationId | 不重命名路由函数与路径，`api_customizations_get` 稳定 |
| 响应 schema | `restart_required / prompt / mcp / skills / model` 逐字段不变 |
| 认证 | `/api/customizations` 维持公开访问；`/admin/customizations` 维持 management token 保护 |

## 6. 数据与兼容性

1. **线上零迁移**：当前生产 `data/customizations/skills/` 为空。
   若其它实例目录中已有 ZIP，上线前用 `install_skill` 一次性导入 workspace，
   随后目录退役；一次性步骤写入执行计划的上线环节。
2. **description 必须非空**：沿用现有校验，`description` 为 1 到 1024
   字符；Console / workspace 侧同样要求 description 为真值。
3. **生效时机**：新安装的 Skill 在下一轮 run 加载，与 Skill 运行时按轮
   加载的既有行为一致。
4. **`restart_required` 语义**：Skill 写操作沿用现状返回值，不新增重启要求。
5. **同名冲突**：Portal PUT 返回 409，不修改已有 Skill；这是相对当前
   自管 ZIP 覆盖行为的有意变更，用于避免产生 Portal 无法管理的追加条目。

## 7. 测试与验收

- `tests/meerkat/test_customizations.py`：skills 用例改走 fake workspace 的
  `list_skills / install_skill / remove_skill`，覆盖：列表映射、上传校验、
  同名 409、删除、删除不存在 404、空 description 422。
- `tests/meerkat/test_runtime_mounting.py`：删除 skills 挂载相关断言，
  保留 MCP 挂载行为。
- 全量回归：`pytest tests/meerkat -q`。
- 线上验收：内网 HTTP 直连 Console 发送成功；Portal 代理 URL 返回与
  workspace 一致的非空 Skill 列表；Portal 再次上传同名 ZIP 返回 409。

## 8. 风险与边界

1. **远端 workspace**：当前 `LocalWorkspaceManager` 下管理写入按 agent 直连
   安全；切换 Docker / E2B 时，管理写入需包进 `lease_workspace()` 生命周期。
   该决策记录进 ADR。
2. **operationId**：实现期间 diff review 必须确认路由函数与路径未被重命名。
3. **Portal 非空列表渲染**：`skills` 首次从空变非空，需真实 Portal 请求
   核对一次，作为上线验证步骤。
4. **前端无单测**：id helper 以 build + 线上实测兜底；若后续前端引入测试
   框架，补一条降级路径单测即可。
5. **跨入口并发**：`_customization_lock` 只保护 customizations API，不保护
   Console 的 `/workspace/skill/upload`。Portal 与 Console 在极小时间窗口内
   同时上传同名 Skill 时，workspace 原生 add 语义仍可能追加 `name (1)`。
   当前单实例、管理操作低频，接受该窗口；若要严格消除，需要共享 workspace
   写锁或原子 add-if-absent 内核能力，届时另记 ADR。

## 9. 后续产物

- 设计定稿后：填写 `plans/Portal 兼容优化1.md` 执行计划。
- 同期产出 `v2.0.14/R1/ADR.md`，记录「customizations 自管 ZIP 存储 →
  workspace 单一事实源」的存储边界决策与远端 workspace lease 边界。

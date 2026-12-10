# v2.0.14 / R1 ADR

## ADR-001: 将 customizations skills 迁移到 workspace 作为唯一来源

**状态：** 已接受

**日期：** 2026-12-09

### 背景上下文

Console 将 skills 保存为解包后的 workspace 目录。Portal 在
`data/customizations/skills/` 下保存了另一份 ZIP 压缩包副本，并在每次运行
前挂载它们。这两个存储之间不共享读取、写入或删除语义。

`LocalWorkspace.add_skill()` 没有覆盖操作。上传同名但内容不同的 skill 时会
生成 `name (1)`，而只使用 slug 的 customizations 路由无法管理该条目。如果在
customizations 层面采用先 remove 再 install 的顺序，还可能在 remove 成功但
install 失败时造成数据丢失窗口。

兼容面会被挂载两次：`/api/customizations` 是公开的 Portal/design-agent 契约，
而 `/admin/customizations` 则由 management token 保护。

### 决策

1. Workspace 是 Portal 和 Console 唯一的 skill 持久化层。
2. `/api/customizations` 通过 `workspace.list_skills()` 读取 skills，并通过
   `workspace_service.install_skill()` 或 `workspace.remove_skill()` 写入；它
   不再扫描或写入 `data/customizations/skills/` 下的 ZIP 文件。
3. Portal PUT 采用 add-if-absent。如果名称已存在，返回 409；不要移除并重新
   安装该 skill。
4. DELETE 先检查 skill 是否存在；如果不存在，返回 404。
5. 保持 route paths、HTTP methods、operationId 和成功响应 schema 不变。继续
   对 Portal 保持 `/api/customizations` 公开，并继续让
   `/admin/customizations` 由 management token 保护。
6. 移除 `mount_skills()`；`mount_runtime()` 只继续负责 MCP 挂载。

对于当前的 `LocalWorkspaceManager`，管理写入可以直接通过带空 session id 的
`(user_id, agent_id)` 解析 workspace。如果部署以后切换到 Docker、E2B 或其他
remote workspace manager，管理写入必须在 `lease_workspace()` 内执行，并且
必须在发布前重新评审。

### 影响与后果

- Portal 和 Console 展示相同的 skills，因为二者读取同一个 workspace。
- Portal 不再按名称覆盖已有的 customizations ZIP。重复名称会被 409 拒绝，
  避免产生 Portal 路由无法删除的 `name (1)` 条目。
- 公开的 `/api/customizations` 契约在部署层面保持不变，但其写入效果变成了
  直接修改 workspace。部署方必须继续将服务端口视为 trusted-network
  interface。
- `data/customizations/skills/` 不做迁移即退役，因为当前生产目录为空。如果
  其他实例中已有 ZIP 文件，必须先使用 `install_skill()` 导入一次，再退役该
  目录。

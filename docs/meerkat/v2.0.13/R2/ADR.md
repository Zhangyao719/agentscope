# Meerkat v2.0.13 R2 ADR

## ADR-013：Portal 调用 customizations 免 token

### 背景

Portal 统一接入标准允许在可信内网中直接调用实例 Web API，不额外设置专用令牌。
Meerkat 的 `/api/customizations` 目前要求 management token，导致 Portal 无法读取
实例配置。

### 决策

`/api/customizations` 及其子路径在可信内网中不再要求 management token。

### 被否决方案

- 继续要求 management token，由 Portal 侧配置 token。
- 同时放开 `/admin/customizations`。

### 原因

- 与 Portal 的统一接入标准保持一致。
- 只放开 Portal 会调用的管理面，不扩大到 A2A / Thread 调用面。

### 后果

- Portal 可以直接读取和修改实例配置。
- `/admin/customizations` 保持原有 management token 语义。
- 该免 token 策略只适用于可信内网，不适用于公网。

---

## ADR-014：提供 `/web_console` 入口

### 背景

Portal 从 A2A runtime endpoint 反推后端 origin 后，会探测
`/web_console`。Meerkat 目前没有该路由，因此 Portal 无法显示 Web Console
入口。

### 决策

新增 `GET /web_console`，返回 `200 text/html` 的轻量跳转页。

### 被否决方案

- 直接返回 302 到前端地址。
- 把前端和后端合并成同一个进程。

### 原因

- Portal 只要求该路径返回成功 HTML。
- 保持前后端分离部署。

### 后果

- Portal 能展示 Web Console 入口。
- 前端地址由 `MEERKAT_WEB_CONSOLE_URL` 控制。

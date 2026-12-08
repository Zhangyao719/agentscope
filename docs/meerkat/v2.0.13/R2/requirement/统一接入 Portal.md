# 统一接入 Portal（v2.0.13 / R2）

## 1. 背景

Meerkat 现在已经完成了 design-agent 兼容层、Nacos 注册、飞书接入和本地 Web Console。下一步要把这个实例接入中央管理 Portal，让运维人员能从一个统一入口发现实例、查看状态、调试 A2A、打开 Web Console，并管理实例级配置。

本需求只覆盖 Meerkat 与 Portal 的对接边界。

## 2. 目标

- 让 Portal 能通过统一的 `/web_console` 入口打开 Meerkat 的本地 Web Console。
- Portal 在可信内网中调用 Meerkat 的 Web API 时，不再要求额外 token。

## 3. 需求

### 3.1 提供 `/web_console`

Portal 从 A2A runtime endpoint 反推后端 origin 后，会探测：

```text
http://<backend-origin>/web_console
```

当前 Meerkat 后端还没有这个路由。R2 需要在 AgentScope 后端进程上新增：

```text
GET /web_console
```

要求：

- 返回 `200`
- `Content-Type` 为 `text/html`
- 页面可以跳转到本地 Web Console 前端
- 不要求把前端和后端合并成同一个进程

当前前端地址：

```text
http://192.168.60.110:5173/
```

后端地址：

```text
http://192.168.60.110:8766
```

实现方式可以是：

1. 在后端加一个轻量 HTML 跳转页；或
2. 通过反向代理把 `/web_console` 指到前端。

不要求 Portal 直接探测 `5173`。

### 3.2 Portal 调用免 token

Portal 统一接入标准允许在可信内网中直接调用实例 Web API，不额外设置专用令牌。

因此，Meerkat 需要把 Portal 会调用的 Web API 改为免 token：

```text
/api/customizations
```

要求：

- Portal 不传 `Authorization` 时，Meerkat 也允许调用
- 只作用于 Portal 会调用的 Meerkat Web API
- 不作用于 A2A / Thread 调用面
- 不作用于 AgentScope 原生 API
- 不把这个免 token 策略开放到公网

这条需求会覆盖 R1 中“customizations 必须使用 management token”的决策，实施前需要在 R2 ADR 里补一条新决策。

## 4. 验收标准

1. `GET /web_console` 返回 `200 text/html`。
2. Portal 能从实例详情里打开 Web Console 链接。
3. Portal 在可信内网中调用 `/api/customizations` 时，不携带 `Authorization` 也能成功。
4. A2A / Thread 调用面仍保留原有 caller token 语义。

## 5. 非目标

- 不把前端和后端合并成一个进程。
- 不处理同名、同版本多副本问题。
- 不取消 A2A / Thread 的 caller token。
- 不把免 token 的 Web API 暴露到公网。

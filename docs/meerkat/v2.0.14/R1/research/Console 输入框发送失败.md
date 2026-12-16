# Console 输入框发送失败调研（v2.0.14 / R1 后续）

> 调研时间：2026-12-16
> 对应需求：`docs/meerkat/v2.0.14/R1/requirement/Console 输入框发送失败.md`
> 关联 issue：`Zhangyao719/agentscope#3`

## 1. 现象

通过 `http://192.168.60.110:5175` 打开 TRIZ Web Console，输入文字后按 Enter 或点击发送按钮均无反应。

浏览器实际异常：

```text
TypeError: crypto.randomUUID is not a function
    at UserMsg (@agentscope-ai_agentscope_message.js:39:62)
    at useMessages.ts:581:19
    at handleSend (ChatContent.tsx:148:10)
```

网络侧没有 `POST /chat`，说明请求在构造 `UserMsg` 时就中断了。

## 2. 根因

### 2.1 非 secure context

生产 Console 使用内网 HTTP：

```text
http://192.168.60.110:5175
```

`crypto.randomUUID()` 只在 secure context 中提供：

```text
https://...
http://localhost
http://127.0.0.1
```

内网 IP + HTTP 不属于 secure context，因此该函数为 `undefined`。

### 2.2 之前的修复只覆盖了源码直接调用

前端源码中的 16 处裸调已经替换为：

```ts
import { newId } from '@/lib/id';
```

`newId()` 内部有 fallback：

```ts
export function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}
```

但 `@agentscope-ai/agentscope/message` 依赖内部的 `UserMsg` 构造函数仍然直接调用：

```text
crypto.randomUUID()
```

所以之前的修复没有覆盖依赖库内部调用。

### 2.3 异常为什么“无感”

`useMessages.send()` 中：

```ts
const userMsg = UserMsg({ name: 'user', content });
```

这行在 `try` 之前执行。`UserMsg` 构造失败后异常直接冒泡到 `TextInput`；`TextInput` 的 `catch` 只恢复草稿，不弹 toast，因此用户看到的是“按钮没反应、输入还在、没有报错”。

## 3. 方案

### 3.1 方案 A：改用 HTTPS / localhost

能彻底解决 secure context 问题，但需要改生产访问方式和证书配置，不符合当前内网 HTTP 直连的使用方式。

### 3.2 方案 B：全局 polyfill

在前端入口最早位置安装 `crypto.randomUUID` polyfill：

```ts
if (!crypto.randomUUID) {
  crypto.randomUUID = () => {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  };
}
```

放在 `main.tsx` 最顶部，确保在 `App` 和依赖模块执行前安装。

### 3.3 方案 C：升级依赖

如果新版 `@agentscope-ai/agentscope` 已修复内部调用，可以升级依赖。但当前没有证据表明新版已修复，且升级依赖影响面更大。

## 4. 结论

采用方案 B：在 `main.tsx` 入口加全局 polyfill。这是最小改动，不需要改 HTTPS、不需要升级依赖，能覆盖依赖库内部调用。

## 5. 验证

- `npm run build`
- `pytest tests/meerkat -q`
- 生产 `http://192.168.60.110:5175` 实测发送成功，浏览器无 `crypto.randomUUID` 报错。

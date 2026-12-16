# Console 输入框发送失败（v2.0.14 / R1 后续）

## 1. 背景

RTX4090 生产环境通过内网 HTTP 访问 Web Console：

```text
http://192.168.60.110:5175
```

在聊天输入框输入内容后，按 Enter 或点击发送按钮均无反应，也不会发出 `POST /chat`，浏览器控制台报：

```text
TypeError: crypto.randomUUID is not a function
    at UserMsg (@agentscope-ai_agentscope_message.js:39:62)
    at useMessages.ts:581:19
    at handleSend (ChatContent.tsx:148:10)
```

## 2. 目标

- 内网 HTTP 直连 Web Console 时，聊天发送链路完整可用。
- 不依赖 HTTPS / localhost 等 secure context。
- 覆盖 `@agentscope-ai/agentscope/message` 依赖内部的 `crypto.randomUUID()` 调用。
- 不改变现有聊天 API 和消息结构。

## 3. 需求

### 3.1 全局 polyfill

- 在前端入口最早位置安装 `crypto.randomUUID` polyfill。
- 仅当 `crypto.randomUUID` 不存在时安装，不覆盖浏览器原生实现。
- polyfill 需要在任何 `UserMsg` 构造之前执行。
- 使用 `crypto.getRandomValues` 生成 UUID v4；如果 `getRandomValues` 也不可用，回退到 `Math.random`。

### 3.2 发送链路

- `TextInput` 按 Enter / 点击发送时必须调用 `onSend`。
- `useMessages.send()` 构造 `UserMsg` 时不得因 `crypto.randomUUID` 缺失而中断。
- 发送成功后应发出 `POST /chat`。

### 3.3 验证

- 在非 secure context 下打开 Console，输入文字并发送，消息出现在会话中。
- 浏览器控制台无 `crypto.randomUUID is not a function`。
- `npm run build` 通过。
- `pytest tests/meerkat -q` 通过。

## 4. 非目标

- 不把 Console 改成 HTTPS。
- 不升级 `@agentscope-ai/agentscope` 依赖版本。
- 不重构消息发送链路。

## 5. 验收标准

1. `http://192.168.60.110:5175` 能正常发送消息。
2. 浏览器控制台无 `crypto.randomUUID` 报错。
3. 发送时产生 `POST /chat` 请求。
4. `npm run build` 通过。
5. `pytest tests/meerkat -q` 全部通过。
6. 修复 commit 引用 issue `(#3)`。

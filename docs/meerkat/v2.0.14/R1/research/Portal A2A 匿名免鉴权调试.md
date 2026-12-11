# Portal A2A 匿名免鉴权调试调研（v2.0.14 / R1 后续）

> 调研时间：2026-12-11
> 对应需求：`docs/meerkat/v2.0.14/R1/requirement/Portal A2A 匿名免鉴权调试.md`

## 1. 问题现象

Portal「运行实例 A2A 调试台」发送消息返回：

```json
{"error":"目标实例拒绝了认证，请检查 A2A Token 及其权限。"}
```

实例侧验证：

```text
不带 token 调 POST /a2a -> 401 Unauthorized
带正确 caller token 调 POST /a2a -> 200
```

结论：实例鉴权正常，问题在 Portal 没有携带 token。

## 2. Portal 判定逻辑

Portal 后端 `portal/clients.py`：

```python
"authenticationRequired": bool(
    (interface.get("nativeDescriptor") or {}).get("securityRequirements")
)
```

Portal 前端 `portal/static/a2a.js`：

```javascript
const needsToken = endpoint.authenticationRequired && !endpoint.authenticationConfigured;
```

Portal 后端 `portal/app.py`：

```python
if card.security_requirements and not token:
    raise HTTPException(409, "此实例需要认证，请输入 A2A Token。")
```

因此：

- AgentCard 有 `securityRequirements` 时，Portal 会提示输入 Token。
- AgentCard 没有 `securityRequirements` 时，Portal 认为无需认证，不会提示。
- 当前 Meerkat AgentCard 没有声明 security，Portal 裸调后被实例 401。
- Portal target 配置中也没有 `product-definition-moat` 的 `a2a_token`。

## 3. design-agent 参考实现

### 3.1 配置

`E:\projects\design-agent\src\design_agent\config.py`：

```python
a2a_allow_anonymous: bool = False

@property
def anonymous_a2a_access(self) -> bool:
    return self.a2a_allow_anonymous and self.a2a_url is not None
```

### 3.2 AgentCard

`E:\projects\design-agent\src\design_agent\surfaces\a2a\app.py`：

```python
if not settings.anonymous_a2a_access:
    card.security_schemes["bearer"].http_auth_security_scheme.scheme = "bearer"
    card.security_requirements.add().schemes["bearer"].SetInParent()
```

匿名模式下去掉 security 声明，Portal 不再要求 Token。

### 3.3 A2A 身份

```python
ANONYMOUS_A2A_CALLER = "a2a-anonymous"
```

A2A 中间件：

```python
request.state.a2a_caller = (
    ANONYMOUS_A2A_CALLER if settings.anonymous_a2a_access else _caller(request)
)
```

匿名模式下所有 A2A 客户端统一身份，包括携带 token 的客户端。

### 3.4 文件下载

```python
def file_caller(thread_id: str, request: Request) -> str:
    if settings.anonymous_a2a_access and thread_id.startswith("a2a-"):
        return ANONYMOUS_A2A_CALLER
    return _caller(request)
```

匿名访问只覆盖 A2A 输出文件，不覆盖普通 HTTP threads。

### 3.5 线程前缀保留

`_owned()` 在创建线程时拒绝 `a2a-` 前缀：

```python
if thread_id.startswith("a2a-") or is_chat_thread(thread_id):
    raise HTTPException(status_code=404, detail="no such thread")
```

## 4. Meerkat 现状

### 4.1 配置

`src/meerkat/config.py` 当前没有匿名开关。

### 4.2 A2A 鉴权

`src/meerkat/surfaces/design_agent_compat/a2a.py`：

```python
class _CallerContextBuilder(DefaultServerCallContextBuilder):
    def build(self, request: Request) -> Any:
        context = super().build(request)
        context.state["owner"] = verify_caller_token(
            request.headers.get("authorization"),
        )
        return context
```

当前所有 A2A 请求都强制走 `verify_caller_token`。

### 4.3 AgentCard

`_agent_card()` 当前没有声明 `security_schemes` / `security_requirements`。

### 4.4 文件下载

`src/meerkat/surfaces/design_agent_compat/threads.py`：

```python
@app.get("/threads/{thread_id}/files/{name}")
async def download(..., owner: str = Depends(verify_caller_token)):
```

当前所有文件下载都要求 caller token。

### 4.5 线程前缀

`ensure_thread()` 当前允许任意 `THREAD_ID` 匹配的线程名，包括 `a2a-` 前缀。
普通 Thread API 可以创建 `a2a-` 前缀线程，存在与匿名文件访问混淆的风险。

## 5. 照搬方案

1. `MeerkatConfig` 增加 `a2a_allow_anonymous: bool = False`。
2. `meerkat_config_from_env()` 解析 `MEERKAT_A2A_ALLOW_ANONYMOUS`，严格 bool。
3. 新增常量 `ANONYMOUS_A2A_CALLER = "a2a-anonymous"`。
4. `_CallerContextBuilder` 根据开关选择匿名身份或 `verify_caller_token`。
5. `_agent_card()` 在非匿名模式声明 bearer security；匿名模式不声明。
6. 文件下载依赖在匿名模式且 `thread_id.startswith("a2a-")` 时返回匿名身份。
7. `_owned(create=True)` 拒绝普通 Thread API 创建 `a2a-` 前缀线程。
8. 保持 A2A task store 的 owner 过滤，确保旧 authenticated task 不暴露。

## 6. 安全边界

- 匿名模式所有 A2A 客户端共享 `a2a-anonymous` 身份和 task/file 空间。
- 普通 Thread API 仍要求 caller token。
- 匿名文件访问仅限 `a2a-` 前缀线程。
- `a2a-` 前缀保留给适配器，普通 Thread API 不能创建。
- 旧 authenticated A2A task / 文件按 owner 隔离，匿名身份不可见。
- 生产开启匿名模式前必须确认服务端口只暴露给可信网络。

## 7. 结论

照搬 design-agent 的匿名 A2A 语义可在 Meerkat 兼容层内完成，不需要修改
`src/agentscope/` 内核。关键点是同时处理 AgentCard、A2A 身份、文件下载和
`a2a-` 前缀保留，避免只改鉴权而留下越权窗口。

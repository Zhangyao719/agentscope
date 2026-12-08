# Meerkat v2.0.13 R2 CHANGELOG

## Added

- 新增 `GET /web_console`，返回 `200 text/html` 并跳转到 Web Console。

## Changed

- Portal 调用 `/api/customizations` 时不再要求 management token。
- `/admin/customizations` 保持原有 management token 认证语义。

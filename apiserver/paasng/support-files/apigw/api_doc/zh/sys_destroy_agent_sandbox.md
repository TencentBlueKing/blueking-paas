### 功能描述

以应用身份删除一个 Agent 沙箱。调用方须具备 AIDEV 系统角色，可删除**任意应用**下的沙箱（不要求沙箱归属 AI Agent 应用），适用于沙箱创建失败（`err_creating`）、删除异常（`err_deleting`）等异常状态的兜底清理。

已软删除的沙箱或不存在的沙箱 ID 返回 404。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| sandbox_id | string | 是 | 沙箱 ID（UUID） |

#### 2、接口参数

暂无。

### 请求示例

```
curl -X DELETE -H 'x-bkapi-authorization: {"bk_app_code": "bkaidev", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/stag/system/agent_sandbox/sandboxes/1a2b3c4d5e6f4a1b8c9d0e1f2a3b4c5d/
```

### 返回结果示例

Status: No Content

删除成功无响应体。删除失败时返回错误码 `AGENT_SANDBOX_DELETE_FAILED`（HTTP 400）。

### 返回结果参数说明

无。

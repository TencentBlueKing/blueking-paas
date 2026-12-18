### 功能描述

应用身份角色接口：为自身应用创建一个 Agent Sandbox 使用的共享存储 Volume。

仅供应用身份角色 `NON_SYSTEM_APP_SCOPED_MAINTAINER` (自身应用管理角色) 调用（需管理员通过 `create_authed_app_user` 命令登记调用方）。调用方必须经 API 网关应用认证访问（该角色为应用身份，仅使用 SysAPIClient private token 认证不成立）；路径中的 `app_code` 必须与鉴权用的 `bk_app_code` 一致，只能为自身应用创建 Volume。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| app_code | string | 是 | 应用 ID，必须与鉴权用的 bk_app_code 一致 |

#### 2、接口参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| name | string | 是 | 卷名称，应用内唯一，最大 256 字符 |
| display_name | string | 否 | 显示名称，最大 256 字符 |

### 请求示例

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -H 'Content-Type: application/json' -d '{"name": "vol-demo", "display_name": "Demo Volume"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/volumes/
```

### 返回结果示例

Status: Created

```json
{
    "uuid": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
    "name": "vol-demo",
    "display_name": "Demo Volume",
    "application_id": "bk_dbm",
    "storage_instance_id": "cfs-123",
    "storage_path": "app/2b3c4d5e6f7a4b8c9d0e1f2a3b4c5d6e",
    "created": "2026-12-17 12:00:00"
}
```

### 返回结果参数说明

| 名称 | 类型 | 说明 |
| ------ | ------ | ------ |
| uuid | string | 卷 UUID |
| name | string | 卷名称 |
| display_name | string | 显示名称 |
| application_id | string | 应用 code |
| storage_instance_id | string | 存储实例 ID |
| storage_path | string | 共享存储上的 subPath |
| created | string | 创建时间 |

### 常见错误

| 错误码 | HTTP 状态码 | 说明 |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | 调用方未登记为 `NON_SYSTEM_APP_SCOPED_MAINTAINER` 角色，或未通过网关应用认证，或网关应用与当前认证客户端不匹配，或调用方与路径 app_code 不一致 |
| AGENT_SANDBOX_VOLUME_ALREADY_EXISTS | 409 | 同名 Volume 已存在 |
| AGENT_SANDBOX_VOLUME_CREATE_FAILED | 400 | Volume 创建失败 |

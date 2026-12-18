### 功能描述

应用身份角色接口：预览自身应用下一个 Agent Sandbox Volume 内的文本文件，按 `max_bytes` 截断后以 `text/plain` 返回。

仅供应用身份角色 `NON_SYSTEM_APP_SCOPED_MAINTAINER` (自身应用管理角色) 调用（需管理员通过 `create_authed_app_user` 命令登记调用方）。调用方必须经 API 网关应用认证访问（该角色为应用身份，仅使用 SysAPIClient private token 认证不成立）；路径中的 `app_code` 必须与鉴权用的 `bk_app_code` 一致，且 Volume 必须归属该应用。非文本类文件返回 415。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| app_code | string | 是 | 应用 ID，必须与鉴权用的 bk_app_code 一致 |
| volume_id | string | 是 | Volume ID（UUID） |

#### 2、接口参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| path | string | 是 | Volume 内相对路径 |
| max_bytes | integer | 否 | 截断上限（字节），默认 65536，最小 1 |

### 请求示例

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -G --data-urlencode 'path=log.txt' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/volumes/2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e/files/preview
```

### 返回结果示例

Status: OK

响应体为文件文本内容（`text/plain; charset=utf-8`），响应头 `X-Truncated` 标识是否被截断。

### 返回结果参数说明

无。

### 常见错误

| 错误码 | HTTP 状态码 | 说明 |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | 调用方未登记为 `NON_SYSTEM_APP_SCOPED_MAINTAINER` 角色，或未通过网关应用认证，或网关应用与当前认证客户端不匹配，或调用方与路径 app_code 不一致 |
| AGENT_SANDBOX_FILE_NOT_PREVIEWABLE | 415 | 文件不是可预览的文本类型 |
| AGENT_SANDBOX_FILE_NOT_FOUND | 404 | 目标文件不存在 |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | 常驻守护进程服务未就绪 |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | 文件操作失败（如非法路径等客户端错误） |
| AGENT_SANDBOX_DAEMON_API_ERROR | 500 | 常驻守护进程内部异常 |

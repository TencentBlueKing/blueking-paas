### 功能描述

应用身份角色接口：从自身应用名下的一个 Agent 沙箱下载文件，以附件形式返回文件内容。

仅供应用身份角色 `NON_SYSTEM_APP_SCOPED_MAINTAINER` (自身应用管理角色) 调用（需管理员通过 `create_authed_app_user` 命令登记调用方）。调用方必须经 API 网关应用认证访问（该角色为应用身份，仅使用 SysAPIClient private token 认证不成立）；路径中的 `app_code` 必须与鉴权用的 `bk_app_code` 一致，且沙箱必须归属该应用。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| app_code | string | 是 | 应用 ID，必须与鉴权用的 bk_app_code 一致 |
| sandbox_id | string | 是 | 沙箱 ID（带连字符的 UUID） |

#### 2、接口参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| path | string | 是 | 待下载文件在沙箱中的路径 |

### 请求示例

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -G --data-urlencode 'path=/workspace/hello.txt' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d/files/download
```

### 返回结果示例

Status: OK

响应体为文件二进制内容，响应头 `Content-Disposition: attachment; filename="hello.txt"`。

### 返回结果参数说明

无。

### 常见错误

| 错误码 | HTTP 状态码 | 说明 |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | 调用方未登记为 `NON_SYSTEM_APP_SCOPED_MAINTAINER` 角色，或未通过网关应用认证，或网关应用与当前认证客户端不匹配，或调用方与路径 app_code 不一致 |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | 沙箱服务未就绪 |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | 文件下载失败 |

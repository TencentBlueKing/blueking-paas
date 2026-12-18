### 功能描述

应用身份角色接口：在自身应用名下的一个 Agent 沙箱内执行命令，命令执行完成后返回结果。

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
| cmd | string/array | 是 | 待执行命令，支持字符串或字符串列表，不能为空 |
| cwd | string | 否 | 命令执行目录，不提供时使用沙箱默认工作目录 |
| env_vars | object | 否 | 命令执行环境变量 |
| timeout | integer | 否 | 执行超时时间（秒），默认 296，需小于网关最大超时 300s |

### 请求示例

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -H 'Content-Type: application/json' -d '{"cmd": ["echo", "hello"], "timeout": 60}' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d/processes/exec
```

### 返回结果示例

Status: OK

```json
{
    "stdout": "hello\n",
    "stderr": "",
    "exit_code": 0
}
```

### 返回结果参数说明

| 名称 | 类型 | 说明 |
| ------ | ------ | ------ |
| stdout | string | 标准输出 |
| stderr | string | 标准错误 |
| exit_code | integer | 退出码 |

### 常见错误

| 错误码 | HTTP 状态码 | 说明 |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | 调用方未登记为 `NON_SYSTEM_APP_SCOPED_MAINTAINER` 角色，或未通过网关应用认证，或网关应用与当前认证客户端不匹配，或调用方与路径 app_code 不一致 |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | 沙箱服务未就绪 |
| AGENT_SANDBOX_PROCESS_EXEC_TIMEOUT | 408 | 命令执行超时 |
| AGENT_SANDBOX_PROCESS_OPERATION_FAILED | 400 | 命令执行失败 |

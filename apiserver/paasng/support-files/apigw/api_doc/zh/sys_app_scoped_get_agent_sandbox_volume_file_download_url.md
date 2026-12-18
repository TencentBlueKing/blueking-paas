### 功能描述

应用身份角色接口：将自身应用下一个 Agent Sandbox Volume 内的文件按需归档到对象存储，并签发下载 URL 与预览页 URL。

仅供应用身份角色 `NON_SYSTEM_APP_SCOPED_MAINTAINER` (自身应用管理角色) 调用（需管理员通过 `create_authed_app_user` 命令登记调用方）。调用方必须经 API 网关应用认证访问（该角色为应用身份，仅使用 SysAPIClient private token 认证不成立）；路径中的 `app_code` 必须与鉴权用的 `bk_app_code` 一致，且 Volume 必须归属该应用。

`download_url` 是直连对象存储的临时签名地址（带 `download=true`，浏览器另存为）；`preview_url` 指向对象存储前端预览页，用于渲染图片/PDF 等富类型文件。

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
| expires_in | integer | 否 | 签发 URL 的有效期（秒），默认 600，范围 1-3600 |

### 请求示例

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -G --data-urlencode 'path=report.html' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/volumes/2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e/files/download_url
```

### 返回结果示例

Status: OK

```json
{
    "download_url": "https://bkrepo.example.com/report.html?token=xxx&download=true",
    "preview_url": "https://bkrepo.example.com/preview/report.html?token=yyy",
    "expires_at": "2026-12-17T12:10:00Z",
    "size": 13,
    "sha256": "abc123"
}
```

### 返回结果参数说明

| 名称 | 类型 | 说明 |
| ------ | ------ | ------ |
| download_url | string | 对象存储下载 URL，带 download=true |
| preview_url | string | 对象存储前端预览页 URL |
| expires_at | string | URL 过期时间 |
| size | integer | 文件大小（字节） |
| sha256 | string | 文件 SHA256 |

### 常见错误

| 错误码 | HTTP 状态码 | 说明 |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | 调用方未登记为 `NON_SYSTEM_APP_SCOPED_MAINTAINER` 角色，或未通过网关应用认证，或网关应用与当前认证客户端不匹配，或调用方与路径 app_code 不一致 |
| AGENT_SANDBOX_FILE_NOT_FOUND | 404 | 目标文件不存在 |
| AGENT_SANDBOX_FILE_TOO_LARGE | 413 | 文件超过归档大小限制 |
| AGENT_SANDBOX_ARCHIVE_FAILED | 400 | 归档到对象存储失败 |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | 常驻守护进程服务未就绪 |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | 文件操作失败（如非法路径等客户端错误） |
| AGENT_SANDBOX_DAEMON_API_ERROR | 500 | 常驻守护进程内部异常 |

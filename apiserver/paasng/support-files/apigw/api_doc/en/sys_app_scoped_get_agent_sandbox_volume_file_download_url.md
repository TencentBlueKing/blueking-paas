### Description

App-identity API: archive a file inside an Agent sandbox volume owned by the path application to object storage on demand, and sign a download URL and a preview page URL.

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`, and the volume must belong to that application.

`download_url` is a temporary presigned URL for object storage (with `download=true`, browser save-as); `preview_url` points at the object storage frontend preview page for rich types such as images and PDFs.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |
| volume_id | string | Yes | Volume ID (UUID) |

### Query Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| path | string | Yes | Relative path inside the volume |
| expires_in | integer | No | URL lifetime in seconds, defaults to 600, range 1-3600 |

### Request Example

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -G --data-urlencode 'path=report.html' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/volumes/2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e/files/download_url
```

### Response Example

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

### Response Parameters

| Name | Type | Description |
| ------ | ------ | ------ |
| download_url | string | Object storage download URL, with download=true |
| preview_url | string | Object storage frontend preview page URL |
| expires_at | string | URL expiration time |
| size | integer | File size in bytes |
| sha256 | string | File SHA256 |

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_FILE_NOT_FOUND | 404 | The target file does not exist |
| AGENT_SANDBOX_FILE_TOO_LARGE | 413 | The file exceeds the archive size limit |
| AGENT_SANDBOX_ARCHIVE_FAILED | 400 | Failed to archive the file to object storage |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | The resident daemon service is not ready |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | File operation failed (client errors such as an invalid path) |
| AGENT_SANDBOX_DAEMON_API_ERROR | 500 | Internal error in the resident daemon |

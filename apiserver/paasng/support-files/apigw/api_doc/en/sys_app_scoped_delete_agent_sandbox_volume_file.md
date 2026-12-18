### Description

App-identity API: delete a single file inside an Agent sandbox volume owned by the path application (idempotent).

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`, and the volume must belong to that application. On success, any archived artifact of that file in object storage is also cleaned up.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |
| volume_id | string | Yes | Volume ID (UUID) |

### Query Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| path | string | Yes | Relative path inside the volume |

### Request Example

```
curl -X DELETE -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -G --data-urlencode 'path=report.html' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/volumes/2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e/files
```

### Response Example

Status: No Content

No response body on success. Deleting a non-existent file also succeeds (idempotent).

### Response Parameters

None.

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | The resident daemon service is not ready |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | File operation failed (client errors such as an invalid path) |
| AGENT_SANDBOX_DAEMON_API_ERROR | 500 | Internal error in the resident daemon |

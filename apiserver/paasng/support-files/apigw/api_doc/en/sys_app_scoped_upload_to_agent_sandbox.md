### Description

App-identity API: upload a file to an Agent sandbox owned by the path application, using multipart/form-data.

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`, and the sandbox must belong to that application.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |
| sandbox_id | string | Yes | Sandbox ID (hyphenated UUID) |

### Form Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| path | string | Yes | Destination path in the sandbox |
| file | file | Yes | File content to upload |

### Request Example

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -F 'path=/workspace/hello.txt' -F 'file=@./hello.txt' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d/files/upload
```

### Response Example

Status: No Content

No response body on success.

### Response Parameters

None.

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | The sandbox service is not ready |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | Failed to upload the file |

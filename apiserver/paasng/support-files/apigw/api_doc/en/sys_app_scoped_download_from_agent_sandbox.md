### Description

App-identity API: download a file from an Agent sandbox owned by the path application. The file content is returned as an attachment.

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`, and the sandbox must belong to that application.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |
| sandbox_id | string | Yes | Sandbox ID (hyphenated UUID) |

### Query Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| path | string | Yes | Path of the file to download in the sandbox |

### Request Example

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -G --data-urlencode 'path=/workspace/hello.txt' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d/files/download
```

### Response Example

Status: OK

The response body is the file content in binary form, with the header `Content-Disposition: attachment; filename="hello.txt"`.

### Response Parameters

None.

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | The sandbox service is not ready |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | Failed to download the file |

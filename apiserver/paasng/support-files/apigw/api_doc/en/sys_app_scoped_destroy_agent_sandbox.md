### Function Description

App-scoped maintainer API: destroy an Agent sandbox owned by the path application. The endpoint returns after the sandbox is destroyed.

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`, and the sandbox must belong to that application.

### Request Parameters

#### 1. Path Parameters

| Parameter | Type | Required | Description |
| --------- | ---- | -------- | ----------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |
| sandbox_id | string | Yes | Sandbox ID (hyphenated UUID) |

#### 2. Interface Parameters

None.

### Request Example

```
curl -X DELETE -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d
```

### Response Example

Status: No Content

No response body on success. When the deletion fails, the error code `AGENT_SANDBOX_DELETE_FAILED` (HTTP 400) is returned.

### Response Parameters Description

None.

### Common Errors

| Error Code | HTTP Status | Description |
| ---------- | ----------- | ----------- |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_DELETE_FAILED | 400 | Failed to destroy the sandbox |

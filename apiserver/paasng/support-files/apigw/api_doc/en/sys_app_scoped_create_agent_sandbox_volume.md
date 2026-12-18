### Description

App-identity API: create a shared storage volume used by Agent sandboxes for the path application.

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`; a caller can only create volumes for its own application.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |

### Body Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| name | string | Yes | Volume name, unique within the application, max 256 chars |
| display_name | string | No | Display name, max 256 chars |

### Request Example

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -H 'Content-Type: application/json' -d '{"name": "vol-demo", "display_name": "Demo Volume"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/volumes/
```

### Response Example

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

### Response Parameters

| Name | Type | Description |
| ------ | ------ | ------ |
| uuid | string | Volume UUID |
| name | string | Volume name |
| display_name | string | Display name |
| application_id | string | Application code |
| storage_instance_id | string | Storage instance ID |
| storage_path | string | subPath on shared storage |
| created | string | Creation time |

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_VOLUME_ALREADY_EXISTS | 409 | A volume with the same name already exists |
| AGENT_SANDBOX_VOLUME_CREATE_FAILED | 400 | Failed to create the volume |

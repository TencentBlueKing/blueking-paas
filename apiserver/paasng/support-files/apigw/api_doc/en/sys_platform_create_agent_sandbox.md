### Description

Platform system API: create an Agent sandbox for the application. The API returns only after the sandbox is ready to serve requests.

Only platform systems are allowed (the caller must be registered by the platform administrator with the NON_SYSTEM_APP_SCOPED_MAINTAINER role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`; a caller can only create sandboxes for its own application.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |

### Body Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| name | string | No | Sandbox name, unique within the application per tenant, auto-generated when omitted |
| env_vars | object | No | Sandbox environment variables |
| snapshot | string | No | Snapshot (image) used to initialize the sandbox, defaults to the platform image |
| snapshot_entrypoint | array | No | Entrypoint command for the custom image |
| workspace | string | No | Sandbox workspace path |
| ttl_seconds | integer | No | Fixed TTL lifetime in seconds, mutually exclusive with idle_timeout_seconds |
| idle_timeout_seconds | integer | No | Idle recycle timeout in seconds, mutually exclusive with ttl_seconds |
| volume_mounts | array | No | Shared volume mounts, items: {volume_id, mount_path, read_only} |
| workload_type | string | No | Workload type: default (plain Pod) / sandbox_instance |
| cpu | number | No | CPU limit (cores), must not exceed the application's sandbox quota, defaults to the platform default |
| memory | number | No | Memory limit (GB), must not exceed the application's sandbox quota, defaults to the platform default |

### Request Example

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -H 'Content-Type: application/json' -d '{"name": "sbx-demo", "env_vars": {"DEBUG": "false"}}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/agent_sandbox/applications/bk_dbm/sandboxes/
```

### Response Example

Status: Created

```json
{
    "uuid": "1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d",
    "name": "sbx-demo",
    "snapshot": "python:3.11-alpine",
    "target": "default",
    "env_vars": {"DEBUG": "false"},
    "volume_mounts": [],
    "cpu": "4.00",
    "memory": "2.00",
    "workload_type": "default",
    "status": "running",
    "created": "2026-12-15 12:00:00",
    "expired_at": "2026-12-15 12:30:00",
    "last_active_at": "2026-12-15 12:00:00",
    "idle_timeout_seconds": null
}
```

### Response Fields

| Name | Type | Description |
| ------ | ------ | ------ |
| uuid | string | Sandbox UUID (hyphenated), used to operate the sandbox afterwards |
| name | string | Sandbox name |
| snapshot | string | Snapshot (image) used by the sandbox |
| target | string | Target region (cluster) of the sandbox |
| env_vars | object | Sandbox environment variables |
| volume_mounts | array | Resolved shared volume mounts |
| cpu | string | CPU limit (cores) |
| memory | string | Memory limit (GB) |
| workload_type | string | Workload type: default (plain Pod) / sandbox_instance |
| status | string | Lifecycle status recorded by the platform: pending, running, stopped, deleted, err_creating, err_deleting |
| created | string | Creation time |
| expired_at | string | Expiration time (expected deletion time), postponed with the last active time in idle recycle mode |
| last_active_at | string | Last active time |
| idle_timeout_seconds | integer | Idle recycle timeout in seconds, null means fixed TTL mode |

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered as an own-app manager role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_ALREADY_EXISTS | 409 | A sandbox with the same name already exists |
| AGENT_SANDBOX_CREATE_FAILED | 400 | Failed to create the sandbox, data.logs contains the failure logs |
| AGENT_SANDBOX_ACTIVE_COUNT_LIMIT_EXCEEDED | 400 | The application has reached its active sandbox limit |
| AGENT_SANDBOX_RESOURCE_LIMIT_EXCEEDED | 400 | The requested cpu/memory exceeds the application's sandbox quota |
| AGENT_SANDBOX_IMAGE_VALIDATE_FAILED | 400 | The snapshot image does not exist in the registry |
| AGENT_SANDBOX_VOLUME_NOT_FOUND | 400 | The volume in volume_mounts does not exist or is not shared with the application |

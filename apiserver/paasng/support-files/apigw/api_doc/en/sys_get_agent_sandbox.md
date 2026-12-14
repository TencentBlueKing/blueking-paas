### Description

Get a single Agent sandbox's platform record by UUID with application credentials. The caller must have the AIDEV system role and the sandbox must belong to an AI Agent application, otherwise a 403 is returned.

Soft-deleted sandbox records remain queryable (`status` is `deleted`). This is a read-only query. It does not refresh `last_active_at` and does not extend the idle recycle deadline.

### Request Parameters

#### 1. Path parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| sandbox_id | string | Yes | Sandbox ID (UUID), the sandbox UUID returned by the create API |

#### 2. Interface parameters

None.

### Request Example

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bkaidev", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/stag/system/agent_sandbox/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d
```

### Response Example

Status: OK

```json
{
    "uuid": "1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d",
    "name": "sbx-demo",
    "snapshot": "python:3.11-alpine",
    "target": "default",
    "env_vars": {},
    "volume_mounts": [],
    "cpu": "4.00",
    "memory": "2.00",
    "workload_type": "default",
    "status": "running",
    "created": "2026-12-14 12:00:00 +0800",
    "expired_at": "2026-12-14 12:30:00 +0800",
    "last_active_at": "2026-12-14 12:10:00 +0800",
    "idle_timeout_seconds": null
}
```

### Response Parameters Description

| Name | Type | Description |
| ------ | ------ | ------ |
| uuid | string | Sandbox UUID (hyphenated format), which distinguishes rebuilt instances sharing the same name |
| name | string | Sandbox name |
| snapshot | string | Snapshot (image) used by the sandbox |
| target | string | Target region (cluster) the sandbox belongs to |
| env_vars | object | Sandbox environment variables |
| volume_mounts | array | Resolved shared volume mount list |
| cpu | string | CPU limit (cores) |
| memory | string | Memory limit (GB) |
| workload_type | string | Workload type: default (ordinary Pod) / sandbox_instance |
| status | string | Lifecycle status recorded on the platform: pending, running, stopped, deleted, err_creating, err_deleting; `deleted` means the platform has finished the deletion flow |
| created | string | Creation time |
| expired_at | string | Expiration time (expected deletion time); in idle mode it follows the last active time |
| last_active_at | string | Last active time used by the platform for idle detection |
| idle_timeout_seconds | integer | Idle recycle timeout in seconds; null means fixed TTL mode |

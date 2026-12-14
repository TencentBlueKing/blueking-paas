### Description

Get a single Agent sandbox by UUID with application credentials. The caller must have the AIDEV system role and the sandbox must belong to an AI Agent application, otherwise a 403 is returned.

After a Runner heartbeat loss, AIDEV can only confirm that the connection is offline and needs the actual sandbox state to decide whether it is safe to take over: an existing sandbox (including a soft-deleted one) returns 200 and the caller checks `status` to see whether the workload has terminated; a missing sandbox returns 404. This is a read-only query. It does not refresh `last_active_at` and does not extend the idle recycle deadline.

The returned fields are exactly the same as the create/list interfaces (`uuid`, `name`, `snapshot`, `env_vars`, `volume_mounts`, `cpu`, `memory`, `workload_type`, `status`, `created`, `expired_at`, `last_active_at`, `idle_timeout_seconds`).

### Request Parameters

#### 1. Path parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| sandbox_id | string | Yes | Sandbox ID (UUID), the sandbox UUID returned by the create API |

#### 2. Interface parameters

None.

### Request Example

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bkaidev", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/stag/system/agent_sandbox/sandboxes/1a2b3c4d5e6f4a1b8c9d0e1f2a3b4c5d
```

### Response Example

Status: OK

```json
{
    "uuid": "1a2b3c4d5e6f4a1b8c9d0e1f2a3b4c5d",
    "name": "sbx-demo",
    "snapshot": "python:3.11-alpine",
    "env_vars": {},
    "volume_mounts": [],
    "cpu": "4.00",
    "memory": "2.00",
    "workload_type": "default",
    "status": "running",
    "created": "2026-12-14T03:00:00Z",
    "expired_at": "2026-12-14T03:30:00Z",
    "last_active_at": "2026-12-14T03:10:00Z",
    "idle_timeout_seconds": null
}
```

### Response Parameters Description

| Name | Type | Description |
| ------ | ------ | ------ |
| uuid | string | Sandbox UUID, which distinguishes rebuilt instances sharing the same name |
| name | string | Sandbox name |
| snapshot | string | Snapshot (image) used by the sandbox |
| env_vars | object | Sandbox environment variables |
| volume_mounts | array | Resolved shared volume mount list |
| cpu | string | CPU limit (cores) |
| memory | string | Memory limit (GB) |
| workload_type | string | Workload type: default (ordinary Pod) / sandbox_instance |
| status | string | Sandbox status: pending, running, stopped, deleted, err_creating, err_deleting |
| created | string | Creation time |
| expired_at | string | Expiration time (expected deletion time); in idle mode it follows the last active time |
| last_active_at | string | Last active time used by the platform for idle detection |
| idle_timeout_seconds | integer | Idle recycle timeout in seconds; null means fixed TTL mode |

Note: a soft-deleted sandbox record is still returned with `status` set to `deleted`, but the response fields do not include the deletion time. To confirm that the workload has terminated, check `status` or cross-check with the list API.

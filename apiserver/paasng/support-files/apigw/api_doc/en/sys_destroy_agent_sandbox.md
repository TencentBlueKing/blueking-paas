### Function Description

Destroy an Agent sandbox with application credentials. The caller must have the AIDEV system role. Sandboxes under **any application** can be deleted (the sandbox does not have to belong to an AI Agent application). This is the fallback cleanup for sandboxes in error states, such as `err_creating` and `err_deleting`.

Returns 404 when the sandbox has already been soft-deleted or the sandbox ID does not exist.

### Request Parameters

#### 1. Path Parameters

| Parameter | Type | Required | Description |
| --------- | ---- | -------- | ----------- |
| sandbox_id | string | Yes | Sandbox ID (UUID) |

#### 2. Interface Parameters

None.

### Request Example

```
curl -X DELETE -H 'x-bkapi-authorization: {"bk_app_code": "bkaidev", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/stag/system/agent_sandbox/sandboxes/1a2b3c4d5e6f4a1b8c9d0e1f2a3b4c5d/
```

### Response Example

Status: No Content

No response body on success. When the deletion fails, the error code `AGENT_SANDBOX_DELETE_FAILED` (HTTP 400) is returned.

### Response Parameters Description

None.

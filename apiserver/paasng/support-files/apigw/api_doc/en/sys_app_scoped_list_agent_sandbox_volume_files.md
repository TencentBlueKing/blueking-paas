### Description

App-identity API: list files (paginated) inside an Agent sandbox volume owned by the path application.

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`, and the volume must belong to that application.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |
| volume_id | string | Yes | Volume ID (UUID) |

### Query Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| path | string | No | Relative path inside the volume, defaults to the root directory |
| is_recursive | boolean | No | Whether to list recursively, defaults to false |
| page | integer | No | Page number, defaults to 1, min 1 |
| page_size | integer | No | Page size, defaults to 100, min 1, max 500 |
| since | string | No | Start of the modified time range (ISO 8601) |
| until | string | No | End of the modified time range (ISO 8601) |

### Request Example

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -G --data-urlencode 'path=outputs' --data-urlencode 'page=1' --data-urlencode 'page_size=100' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/volumes/2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e/files
```

### Response Example

Status: OK

```json
{
    "count": 1,
    "results": [
        {
            "path": "outputs/report.html",
            "name": "report.html",
            "is_dir": false,
            "size": 13,
            "modified_at": "2026-12-17T10:23:11Z",
            "mime": "text/html"
        }
    ]
}
```

### Response Parameters

| Name | Type | Description |
| ------ | ------ | ------ |
| count | integer | Total number of files |
| results | array | File entries |
| results[].path | string | Relative path of the file inside the volume |
| results[].name | string | File name |
| results[].is_dir | boolean | Whether it is a directory |
| results[].size | integer | File size in bytes |
| results[].modified_at | string | Last modified time |
| results[].mime | string | MIME type |

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | The resident daemon service is not ready |
| AGENT_SANDBOX_FILE_NOT_FOUND | 404 | The target file does not exist |
| AGENT_SANDBOX_FILE_OPERATION_FAILED | 400 | File operation failed (client errors such as an invalid path) |
| AGENT_SANDBOX_DAEMON_API_ERROR | 500 | Internal error in the resident daemon |

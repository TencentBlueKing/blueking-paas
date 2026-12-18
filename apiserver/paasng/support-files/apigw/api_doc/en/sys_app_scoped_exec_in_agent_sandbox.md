### Description

App-identity API: execute a command inside an Agent sandbox owned by the path application. The result is returned after the command finishes.

Only the app-identity role (`NON_SYSTEM_APP_SCOPED_MAINTAINER`) is allowed (the caller must be registered by an administrator with this role via the `create_authed_app_user` command). The caller must be authenticated as an application through the API Gateway (this is an app-identity role and does not hold for SysAPIClient private token authentication alone); the `app_code` in the path must equal the authenticated `bk_app_code`, and the sandbox must belong to that application.

### Path Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| app_code | string | Yes | Application ID, must equal the authenticated bk_app_code |
| sandbox_id | string | Yes | Sandbox ID (hyphenated UUID) |

### Body Parameters

| Name | Type | Required | Description |
| -------- | -------- | --- | -------- |
| cmd | string/array | Yes | Command to execute, supports a string or a list of strings, must not be empty |
| cwd | string | No | Working directory, defaults to the sandbox's default workdir |
| env_vars | object | No | Environment variables for the command |
| timeout | integer | No | Execution timeout in seconds, default 296, must be less than the gateway max timeout 300s |

### Request Example

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -H 'Content-Type: application/json' -d '{"cmd": ["echo", "hello"], "timeout": 60}' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d/processes/exec
```

### Response Example

Status: OK

```json
{
    "stdout": "hello\n",
    "stderr": "",
    "exit_code": 0
}
```

### Response Parameters

| Name | Type | Description |
| ------ | ------ | ------ |
| stdout | string | Standard output |
| stderr | string | Standard error |
| exit_code | integer | Exit code |

### Common Errors

| Error Code | HTTP Status | Description |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | The caller is not registered with the NON_SYSTEM_APP_SCOPED_MAINTAINER role, was not authenticated as an application through the API Gateway, the authenticated client does not match the gateway application binding, or the caller does not match the path app_code |
| AGENT_SANDBOX_SERVICE_NOT_READY | 502 | The sandbox service is not ready |
| AGENT_SANDBOX_PROCESS_EXEC_TIMEOUT | 408 | Command execution timed out |
| AGENT_SANDBOX_PROCESS_OPERATION_FAILED | 400 | Failed to execute the command |

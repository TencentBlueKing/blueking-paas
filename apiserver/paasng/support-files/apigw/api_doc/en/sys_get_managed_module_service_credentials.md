### Function Description

Get credentials of a bound add-on service for a managed application module environment, using application credentials. The caller can only operate on the default module and production environment of applications it manages; other roles or environments get 403.

Returns 404 when the service is not bound; returns `CANNOT_READ_INSTANCE_INFO` when it is bound but no instance has been allocated yet (for example after bind and before the first deploy).

`service_name` is the registered name of the add-on service in the current deployment; it may differ across deployments (e.g. MySQL may be `mysql` or `gcs_mysql`). The caller must pass the name used by this deployment. Keys in `credentials` match the environment variables injected into the application, such as `MYSQL_HOST`.

### Request Parameters

#### 1. Path Parameters

| Parameter Name | Parameter Type | Required | Description |
| -------------- | -------------- | -------- | --------------------- |
| app_code | string | Yes | Application ID |
| module | string | Yes | Module name, must be the default module |
| env | string | Yes | Environment, only `prod` is supported |
| service_name | string | Yes | Registered name of the add-on service, e.g. mysql |

#### 2. Interface Parameters

None.

### Request Example

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "your-app-code", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/bkapps/applications/demo-app/modules/default/envs/prod/service_bindings/mysql/
```

### Response Example

```json
{
  "credentials": {
    "MYSQL_HOST": "10.0.0.1",
    "MYSQL_PORT": "3306",
    "MYSQL_NAME": "db-demo",
    "MYSQL_USER": "user-demo",
    "MYSQL_PASSWORD": "***"
  },
  "config": {
    "admin_url": "https://mysql-svc.example.com/authenticate?token=***"
  }
}
```

### Response Parameter Description

| Field | Type | Description |
| ------- | ------ | ------------- |
| credentials | dict | Credentials. Keys match the environment variables injected into the application, all values are strings. Contains sensitive data such as plain-text passwords and must not be written to logs |
| config | dict | Add-on service instance configuration, varying by service (e.g. a dynamically signed `admin_url` with a short-lived token for some services). Must not be cached or written to logs |

### Error Description

| HTTP Status Code | Error Code | Scenario |
| ------ | ------ | ------ |
| 400 | CANNOT_READ_INSTANCE_INFO | Bound but no valid credentials (usually not provisioned yet) |
| 403 | SYSAPI_CLIENT_PERM_DENIED | The caller is not allowed to access this API |
| 403 | APP_SPARK_APP_REQUIRED | The application is not managed by the caller |
| 403 | APP_SPARK_MODULE_REQUIRED | The target module is not the default module |
| 403 | SYSAPI_ENV_NOT_ALLOWED | The target environment is not production |
| 404 | - | The application or module does not exist, or the service is not bound |

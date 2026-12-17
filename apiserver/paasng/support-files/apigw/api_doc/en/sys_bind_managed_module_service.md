### Function Description

Bind a named add-on service to a module of an application managed by the caller, using application credentials. Only AppSpark can call it for now, and only on the default module of applications whose default module is still sourced from AppSpark; other roles get 403.

The API is idempotent: if the module is already bound with (or shares from another module) the add-on service, success is returned directly and the instance is not changed. The API only creates the binding relationship, the instance is allocated on the module's next deployment and injected into the application as env variables.

`service_name` is the registered name of the add-on service in the current deployment; it may differ across deployments (e.g. MySQL may be `mysql` or `gcs_mysql`). The caller must pass the name used by this deployment.

### Request Parameters

#### 1. Path Parameters

| Parameter Name | Parameter Type | Required | Description |
| -------------- | -------------- | -------- | --------------------- |
| app_code | string | Yes | Application ID |
| module | string | Yes | Module name, must be the default module |
| service_name | string | Yes | Registered name of the add-on service, e.g. mysql |

#### 2. Interface Parameters

None.

### Request Example

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/bkapps/applications/spark-demo/modules/default/service_bindings/mysql/
```

### Response Example

200 with an empty body on success.

### Error Description

| HTTP Status Code | Error Code | Scenario |
| ------ | ------ | ------ |
| 400 | CANNOT_BIND_SERVICE | The add-on service is not registered, the binding policy disallows the module from using it, or no plan is configured for the module |
| 403 | SYSAPI_CLIENT_PERM_DENIED | The caller is not AppSpark |
| 403 | APP_SPARK_APP_REQUIRED | The application is not managed by AppSpark |
| 403 | APP_SPARK_MODULE_REQUIRED | The target module is not the default module |
| 404 | - | The application or module does not exist |

### Function Description

Get the credentials of a standalone add-on service instance using application credentials. The caller must have a system role registered as an instance owner (only AppSpark for now), otherwise 403 is returned; the owner is determined by the caller's system role.

The credentials are read from the add-on service on every request, identical to those returned by the provision API. 404 is returned when the instance does not exist, has been released, or does not belong to the caller; if the registered instance no longer exists in the add-on service, the registration is discarded and 404 is returned as well.

### Request Parameters

#### 1. Path Parameters

| Parameter Name | Parameter Type | Required | Description |
| -------------- | -------------- | -------- | --------------------- |
| instance_id | string | Yes | ID of the add-on service instance, returned by the provision API |

#### 2. Interface Parameters

None.

### Request Example

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/standalone_services/instances/6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f/
```

### Response Example

```json
{
    "instance_id": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
    "credentials": {
        "MYSQL_HOST": "10.0.0.1",
        "MYSQL_PORT": "3306",
        "MYSQL_NAME": "app_spark-spark-demo",
        "MYSQL_USER": "app_spark-spark-demo",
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
| instance_id | string | ID of the add-on service instance |
| credentials | dict | Credentials. The keys are identical to the env variables injected into applications by this add-on in production, all values are strings. Sensitive values such as passwords are returned in plain text, the caller must not display them to users or write them into logs |
| config | dict | Add-on service instance configuration, varying by service (e.g. a dynamically signed `admin_url` with a short-lived token for some services). Must not be cached or written to logs |

The response contains sensitive data such as passwords, the caller should not write it to logs.

### Error Description

| HTTP Status Code | Error Code | Scenario |
| ------ | ------ | ------ |
| 400 | CANNOT_READ_INSTANCE_INFO | The add-on service is unavailable, failed to read the credentials |
| 403 | SYSAPI_CLIENT_PERM_DENIED | The caller does not have a system role registered as an instance owner |
| 404 | STANDALONE_SERVICE_INSTANCE_NOT_FOUND | The instance does not exist, has been released, does not belong to the caller, or no longer exists in the add-on service |

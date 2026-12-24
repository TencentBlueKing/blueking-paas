### Function Description

Provision a standalone add-on service instance using application credentials, and return the instance ID and its credentials. Standalone instances do not belong to any Developer Center application, which suits third-party systems that need add-on services before they have applications, e.g. AppSpark projects using MySQL before their first release.

The caller must have a system role registered as an instance owner (only AppSpark for now), otherwise 403 is returned. The owner is determined by the caller's system role, so a caller can only operate on its own instances.

The request parameter `key` is an idempotency key: within the same caller and add-on service, the same `key` maps to the same instance. If the key has been used with the same plan, the existing instance is returned and no new instance is created; the key can't be used with another plan of the add-on service until the instance is released; concurrent requests with the same key also create only one instance. If the instance no longer exists in the add-on service (e.g. deleted directly), the registration is discarded and a new instance is created. The meaning of the key is up to the caller, which keeps track of who each instance is allocated to. It's recommended to use a value that can be derived again from the caller's business object (e.g. the project ID), so that the instance can be found again by provisioning with the same key when the local record or the response is lost.

The instance uses the plan specified by the request parameter `plan`. The available plans are configured for the caller by the platform, each plan has its own instance pool, and the plan names (e.g. `default`) are provided by the platform. No Developer Center application is created and no add-on binding records of applications are produced.

### Request Parameters

#### 1. Path Parameters

| Parameter Name | Parameter Type | Required | Description |
| -------------- | -------------- | -------- | --------------------- |
| service_name | string | Yes | Registered name of the add-on service in the current deployment, e.g. "mysql" |

> Note: The registered name of an add-on service is decided by the deployment and may differ between deployments, e.g. MySQL may be registered as `mysql` or `gcs_mysql`. There is no API to query services by type yet, so the caller should pass the service name of the deployment. `STANDALONE_SERVICE_NOT_CONFIGURED` is returned for a service that is not registered, or has no plan of the name configured for the caller.

#### 2. Interface Parameters

| Field | Type | Required | Description |
| ------- | ------ | ---------- | ------------- |
| plan | string | Yes | Name of the plan configured for the caller by the platform, e.g. "default" |
| key | string | Yes | Idempotency key, only lowercase letters, digits, underscores and hyphens are allowed, at most 64 characters |
| tenant_id | string | Yes | Tenant ID of the instance |
| operator | string | No | Username of the operator, only used for recording |

### Request Example

```
curl -X POST -H 'content-type: application/json' -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' -d '{"plan": "default", "key": "spark-demo", "tenant_id": "default", "operator": "admin"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/standalone_services/services/mysql/instances/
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
| instance_id | string | ID of the add-on service instance, used to get and release the instance |
| credentials | dict | Credentials. The keys are identical to the env variables injected into applications by this add-on in production, all values are strings. Sensitive values such as passwords are returned in plain text, the caller must not display them to users or write them into logs |
| config | dict | Add-on service instance configuration, varying by service (e.g. a dynamically signed `admin_url` with a short-lived token for some services). Must not be cached or written to logs |

The response contains sensitive data such as passwords, the caller should not write it to logs.

### Error Description

| HTTP Status Code | Error Code | Scenario |
| ------ | ------ | ------ |
| 400 | STANDALONE_SERVICE_NOT_CONFIGURED | The add-on service does not exist, no plan of the name is configured for the caller, or the configured plan is unavailable |
| 400 | CANNOT_PROVISION_INSTANCE | The add-on service is unavailable or failed to create the instance |
| 400 | CANNOT_READ_INSTANCE_INFO | Failed to read the credentials, retry later |
| 403 | SYSAPI_CLIENT_PERM_DENIED | The caller does not have a system role registered as an instance owner |
| 409 | STANDALONE_SERVICE_KEY_CONFLICT | The `key` has been used with another plan of the add-on service, release the instance first |

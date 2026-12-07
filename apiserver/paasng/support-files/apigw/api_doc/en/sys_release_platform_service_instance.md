### Function Description

Release an add-on service instance of a third-party platform using application credentials: the instance in the add-on service is deleted (resources are recycled, e.g. the MySQL database is dropped), and the registration is deleted. The caller must have a system role registered as a platform (only AppSpark for now), otherwise 403 is returned; the platform is determined by the caller's system role.

The API is idempotent: success is also returned when the instance has been released, or it no longer exists in the add-on service. Nothing is done and success is returned when the instance does not belong to the caller's platform. The registration is kept when the deletion fails, so the caller can retry. Provisioning again with the same idempotency key after releasing creates a new instance.

### Request Parameters

#### 1. Path Parameters

| Parameter Name | Parameter Type | Required | Description |
| -------------- | -------------- | -------- | --------------------- |
| instance_id | string | Yes | ID of the add-on service instance, returned by the provision API |

#### 2. Interface Parameters

None.

### Request Example

```
curl -X DELETE -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/platform_services/instances/6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f/
```

### Response Example

204 with no response body on success.

### Error Description

| HTTP Status Code | Error Code | Scenario |
| ------ | ------ | ------ |
| 400 | CANNOT_DESTROY_SERVICE | The add-on service failed to delete the instance, the registration is kept and the caller can retry |
| 403 | SYSAPI_CLIENT_PERM_DENIED | The caller does not have a system role registered as a platform |

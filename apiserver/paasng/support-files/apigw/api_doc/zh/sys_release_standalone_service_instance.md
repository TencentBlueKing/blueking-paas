### 功能描述

以应用身份释放独立增强服务实例：删除增强服务中的实例（回收资源，如 MySQL 删库），并删除登记。调用方必须是已登记为实例归属方的系统角色（目前只有 AppSpark），其他角色调用返回 403；归属方由调用方的系统角色决定。

接口是幂等的：实例已释放，或实例在增强服务中已不存在时，同样返回成功。实例不属于当前调用方时不做任何操作，同样返回成功。删除失败时保留登记，调用方可以重试。释放后用同一 `key`（幂等键）再次申请会得到一个新的实例。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| instance_id | string | 是 | 增强服务实例 ID，由申请接口返回 |

#### 2、接口参数

暂无。

### 请求示例

```
curl -X DELETE -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/standalone_services/instances/6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f/
```

### 返回结果示例

成功时返回 204，无响应体。

### 错误说明

| HTTP 状态码 | 错误码 | 场景 |
| ------ | ------ | ------ |
| 400 | CANNOT_DESTROY_SERVICE | 增强服务删除实例失败，登记已保留，可重试 |
| 403 | SYSAPI_CLIENT_PERM_DENIED | 调用方不是已登记为实例归属方的系统角色 |

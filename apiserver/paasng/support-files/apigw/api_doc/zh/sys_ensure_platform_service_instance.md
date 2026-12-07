### 功能描述

以应用身份为第三方平台申请增强服务实例，返回实例 ID 与连接信息。这类实例不属于任何开发者中心应用，适用于平台在还没有应用时就需要使用增强服务的场景，例如 AppSpark 项目在首次发布前使用 MySQL。

调用方必须是已登记平台的系统角色（目前只有 AppSpark），其他角色调用返回 403。平台由调用方的系统角色决定，调用方只能操作自己平台的实例。

接口按幂等键保证幂等：同一平台、同一增强服务下，相同的幂等键对应同一个实例。已申请过时直接返回该实例，不会重复创建；使用相同幂等键的并发申请也只会创建一个实例。已申请的实例在增强服务中已不存在时（如被直接删除），会丢弃原登记并重新创建实例。apiserver 不关心幂等键的含义，实例在平台内分配给谁由平台自己记录。建议使用能从平台对象重新算出的值作为幂等键（如项目 ID），这样在平台本地记录丢失或申请响应丢失时，可以用同一幂等键再次申请找回实例。

实例使用平台为该增强服务配置的专用方案，不创建开发者中心应用，也不产生应用的增强服务绑定记录。未给当前平台配置方案的增强服务不能申请。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| service_name | string | 是 | 增强服务在当前部署中的注册名，如 "mysql" |

> 注意：增强服务的注册名由部署决定，不同部署可能不一致，例如 MySQL 可能注册为 `mysql` 或 `gcs_mysql`。目前没有按服务类型查询的接口，调用方需按部署环境传入对应的服务名，传入未注册或未给当前平台配置方案的服务名会返回 `PLATFORM_SERVICE_NOT_CONFIGURED`。

#### 2、接口参数

| 字段 | 类型 | 是否必填 | 描述 |
| ------ | ------ | ------ | ------ |
| idempotency_key | string | 是 | 幂等键，仅允许小写字母、数字、下划线与连接符，最长 64 个字符 |
| tenant_id | string | 是 | 实例所属租户 ID |
| operator | string | 否 | 操作人用户名，仅用于记录 |

### 请求示例

```
curl -X POST -H 'content-type: application/json' -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' -d '{"idempotency_key": "spark-demo", "tenant_id": "default", "operator": "admin"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/platform_services/services/mysql/instances/
```

### 返回结果示例

```json
{
    "instance_id": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
    "credentials": {
        "MYSQL_HOST": "10.0.0.1",
        "MYSQL_PORT": "3306",
        "MYSQL_NAME": "app_spark-spark-demo",
        "MYSQL_USER": "app_spark-spark-demo",
        "MYSQL_PASSWORD": "***"
    }
}
```

### 返回结果参数说明

| 字段 | 类型 | 描述 |
| ------ | ------ | ------ |
| instance_id | string | 增强服务实例 ID，查询与释放实例时使用 |
| credentials | dict | 连接信息，键名与该增强服务在正式环境注入应用的环境变量名一致，值均为字符串 |

响应中包含密码等敏感信息，调用方不应将其写入日志。

### 错误说明

| HTTP 状态码 | 错误码 | 场景 |
| ------ | ------ | ------ |
| 400 | PLATFORM_SERVICE_NOT_CONFIGURED | 增强服务不存在，当前平台未配置该增强服务的方案，或配置的方案不可用 |
| 400 | CANNOT_PROVISION_INSTANCE | 增强服务不可用或创建实例失败 |
| 400 | CANNOT_READ_INSTANCE_INFO | 读取连接信息失败，可重试 |
| 403 | SYSAPI_CLIENT_PERM_DENIED | 调用方不是已登记平台的系统角色 |

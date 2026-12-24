### 功能描述

以应用身份申请独立增强服务实例，返回实例 ID 与连接信息。独立实例不属于任何开发者中心应用，适用于第三方系统在还没有应用时就需要使用增强服务的场景，例如 AppSpark 项目在首次发布前使用 MySQL。

调用方必须是已登记为实例归属方的系统角色（目前只有 AppSpark），其他角色调用返回 403。归属方由调用方的系统角色决定，调用方只能操作自己的实例。

请求参数 `key` 是一个幂等键：同一调用方、同一增强服务下，相同的 `key` 对应同一个实例。已用同一方案申请过时直接返回该实例，不会重复创建；实例释放前，同一 `key` 不能用于申请该增强服务的其他方案；使用相同 `key` 的并发申请也只会创建一个实例。已申请的实例在增强服务中已不存在时（如被直接删除），会丢弃原登记并重新创建实例。apiserver 不关心 `key` 的含义，实例在调用方内部分配给谁由调用方自己记录。建议使用能从调用方的业务对象重新算出的值作为 `key`（如项目 ID），这样在调用方本地记录丢失或申请响应丢失时，可以用同一 `key` 再次申请找回实例。

实例使用请求参数 `plan` 指定的方案。可用的方案由平台为调用方配置，每个方案对应独立的实例池，方案名（如 `default`）由平台提供。实例不创建开发者中心应用，也不产生应用的增强服务绑定记录。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| service_name | string | 是 | 增强服务在当前部署中的注册名，如 "mysql" |

> 注意：增强服务的注册名由部署决定，不同部署可能不一致，例如 MySQL 可能注册为 `mysql` 或 `gcs_mysql`。目前没有按服务类型查询的接口，调用方需按部署环境传入对应的服务名，传入未注册的服务名，或未给当前调用方配置该名称的方案，会返回 `STANDALONE_SERVICE_NOT_CONFIGURED`。

#### 2、接口参数

| 字段 | 类型 | 是否必填 | 描述 |
| ------ | ------ | ------ | ------ |
| plan | string | 是 | 方案名，由平台为调用方配置，如 "default" |
| key | string | 是 | 幂等键，仅允许小写字母、数字、下划线与连接符，最长 64 个字符 |
| tenant_id | string | 是 | 实例所属租户 ID |
| operator | string | 否 | 操作人用户名，仅用于记录 |

### 请求示例

```
curl -X POST -H 'content-type: application/json' -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' -d '{"plan": "default", "key": "spark-demo", "tenant_id": "default", "operator": "admin"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/standalone_services/services/mysql/instances/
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
    },
    "config": {
        "admin_url": "https://mysql-svc.example.com/authenticate?token=***"
    }
}
```

### 返回结果参数说明

| 字段 | 类型 | 描述 |
| ------ | ------ | ------ |
| instance_id | string | 增强服务实例 ID，查询与释放实例时使用 |
| credentials | dict | 连接信息，键名与该增强服务在正式环境注入应用的环境变量名一致，值均为字符串。包含明文密码等敏感信息，调用方不要展示给用户或写入日志 |
| config | dict | 增强服务实例配置信息，内容取决于具体增强服务（例如部分增强服务动态签发带时效性凭证的 `admin_url`），调用方不应缓存或写入日志 |

响应中包含密码等敏感信息，调用方不应将其写入日志。

### 错误说明

| HTTP 状态码 | 错误码 | 场景 |
| ------ | ------ | ------ |
| 400 | STANDALONE_SERVICE_NOT_CONFIGURED | 增强服务不存在，未给当前调用方配置该名称的方案，或配置的方案不可用 |
| 400 | CANNOT_PROVISION_INSTANCE | 增强服务不可用或创建实例失败 |
| 400 | CANNOT_READ_INSTANCE_INFO | 读取连接信息失败，可重试 |
| 403 | SYSAPI_CLIENT_PERM_DENIED | 调用方不是已登记为实例归属方的系统角色 |
| 409 | STANDALONE_SERVICE_KEY_CONFLICT | 该 `key` 已用于申请该增强服务的其他方案，需先释放原实例 |

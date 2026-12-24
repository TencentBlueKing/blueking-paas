### 功能描述

以应用身份查询调用方管理的应用模块在指定环境已绑定增强服务的连接凭据。调用方只能操作自己管理的应用的默认模块与生产环境，其他角色或环境调用返回 403。

未绑定该增强服务时返回 404；已绑定但尚未分配实例（例如绑定后还没部署过）时返回 `CANNOT_READ_INSTANCE_INFO`。

`service_name` 为增强服务在当前部署中的注册名，不同部署可能不一致（如 MySQL 可能是 `mysql` 或 `gcs_mysql`），调用方需按部署环境传入对应名字。返回的 `credentials` 键名与注入应用的环境变量一致，例如 `MYSQL_HOST`。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| app_code | string | 是 | 应用 ID |
| module | string | 是 | 模块名称，必须是默认模块 |
| env | string | 是 | 环境，目前仅支持 `prod` |
| service_name | string | 是 | 增强服务注册名，如 mysql |

#### 2、接口参数

暂无。

### 请求示例

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "your-app-code", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/bkapps/applications/demo-app/modules/default/envs/prod/service_bindings/mysql/
```

### 返回结果示例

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

### 返回结果参数说明

| 字段 | 类型 | 描述 |
| ------ | ------ | ------ |
| credentials | dict | 连接信息，键名与注入应用的环境变量一致，值均为字符串。包含明文密码等敏感信息，调用方不应写入日志 |
| config | dict | 增强服务实例配置信息，内容取决于具体增强服务（例如部分增强服务动态签发带时效性凭证的 `admin_url`），调用方不应缓存或写入日志 |

### 错误说明

| HTTP 状态码 | 错误码 | 场景 |
| ------ | ------ | ------ |
| 400 | CANNOT_READ_INSTANCE_INFO | 已绑定但读不到有效配置（通常是还没分配实例） |
| 403 | SYSAPI_CLIENT_PERM_DENIED | 调用方无权访问 |
| 403 | APP_SPARK_APP_REQUIRED | 应用不归调用方管理 |
| 403 | APP_SPARK_MODULE_REQUIRED | 目标模块不是默认模块 |
| 403 | SYSAPI_ENV_NOT_ALLOWED | 目标环境不是生产环境 |
| 404 | - | 应用、模块不存在，或未绑定该增强服务 |

### 功能描述

以应用身份为调用方管理的应用模块绑定指定增强服务。目前只有 AppSpark 可调用，且只能操作默认模块来源仍为 AppSpark 的应用的默认模块，其他角色调用返回 403。

接口幂等：模块已绑定（或已共享其他模块的）该增强服务时直接返回成功，不会更换实例。接口只建立绑定关系，实例在模块下次部署时分配，并以环境变量注入应用。

`service_name` 为增强服务在当前部署中的注册名，不同部署可能不一致（如 MySQL 可能是 `mysql` 或 `gcs_mysql`），调用方需按部署环境传入对应名字。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| app_code | string | 是 | 应用 ID |
| module | string | 是 | 模块名称，必须是默认模块 |
| service_name | string | 是 | 增强服务注册名，如 mysql |

#### 2、接口参数

暂无。

### 请求示例

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/bkapps/applications/spark-demo/modules/default/service_bindings/mysql/
```

### 返回结果示例

成功时返回 200，没有响应体。

### 错误说明

| HTTP 状态码 | 错误码 | 场景 |
| ------ | ------ | ------ |
| 400 | CANNOT_BIND_SERVICE | 未注册该增强服务、绑定策略不允许该模块使用，或没有为该模块配置可用的方案 |
| 403 | SYSAPI_CLIENT_PERM_DENIED | 调用方不是 AppSpark |
| 403 | APP_SPARK_APP_REQUIRED | 应用不归 AppSpark 管理 |
| 403 | APP_SPARK_MODULE_REQUIRED | 目标模块不是默认模块 |
| 404 | - | 应用或模块不存在 |

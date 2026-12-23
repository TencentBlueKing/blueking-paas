### 功能描述

以应用身份查询独立增强服务实例的连接信息。调用方必须是已登记为实例归属方的系统角色（目前只有 AppSpark），其他角色调用返回 403；归属方由调用方的系统角色决定。

连接信息每次从增强服务实时读取，与申请接口返回的内容一致。实例不存在、已释放或不属于当前调用方时返回 404；已登记的实例在增强服务中已不存在时，会丢弃登记并同样返回 404。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| instance_id | string | 是 | 增强服务实例 ID，由申请接口返回 |

#### 2、接口参数

暂无。

### 请求示例

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bk-app-spark", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/system/standalone_services/instances/6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f/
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
| instance_id | string | 增强服务实例 ID |
| credentials | dict | 连接信息，键名与该增强服务在正式环境注入应用的环境变量名一致，值均为字符串。包含明文密码等敏感信息，调用方不要展示给用户或写入日志 |
| config | dict | 增强服务实例配置信息，内容取决于具体增强服务（例如部分增强服务动态签发带时效性凭证的 `admin_url`），调用方不应缓存或写入日志 |

响应中包含密码等敏感信息，调用方不应将其写入日志。

### 错误说明

| HTTP 状态码 | 错误码 | 场景 |
| ------ | ------ | ------ |
| 400 | CANNOT_READ_INSTANCE_INFO | 增强服务不可用，读取连接信息失败 |
| 403 | SYSAPI_CLIENT_PERM_DENIED | 调用方不是已登记为实例归属方的系统角色 |
| 404 | STANDALONE_SERVICE_INSTANCE_NOT_FOUND | 实例不存在、已释放、不属于当前调用方，或在增强服务中已不存在 |

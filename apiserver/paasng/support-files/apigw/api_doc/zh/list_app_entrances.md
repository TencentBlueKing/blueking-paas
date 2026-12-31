### 功能描述
查看应用下所有模块和环境的全部访问入口，同时包含平台分配的内置访问地址（`subdomain` / `subpath`）和用户绑定的自定义独立域名（`custom`）。

### 请求参数

#### 1、路径参数：
| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | ---- | -------- |
| app_code | string | 是 | 应用 ID，如 "appid1" |

#### 2、接口参数：
暂无。

### 请求示例
```bash
curl -X GET -H 'X-Bkapi-Authorization: {"bk_app_code": "apigw-api-test", "bk_app_secret": "***", "bk_token": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/bkapps/applications/appid1/entrances/
```

### 返回结果示例
```json
[
    {
        "name": "default",
        "is_default": true,
        "envs": {
            "stag": [
                {
                    "module": "default",
                    "env": "stag",
                    "address": {
                        "id": null,
                        "url": "http://stag-dot-appid1.example.com/",
                        "type": "subdomain"
                    },
                    "is_running": true
                },
                {
                    "module": "default",
                    "env": "stag",
                    "address": {
                        "id": 1,
                        "url": "https://custom.example.com/subpath/",
                        "type": "custom"
                    },
                    "is_running": true
                }
            ],
            "prod": [
                {
                    "module": "default",
                    "env": "prod",
                    "address": {
                        "id": null,
                        "url": "http://appid1.example.com",
                        "type": "subdomain"
                    },
                    "is_running": false
                }
            ]
        }
    }
]
```

### 返回结果参数说明
| 字段 | 类型 | 描述 |
| ---- | ---- | ---- |
| name | string | 模块名 |
| is_default | boolean | 是否主模块 |
| envs | object | 按环境名（如 `stag`、`prod`）分组的访问入口列表 |
| envs.<env>[].module | string | 模块名 |
| envs.<env>[].env | string | 环境名 |
| envs.<env>[].is_running | boolean | 该环境是否正在运行 |
| envs.<env>[].address | object | 访问地址信息 |
| envs.<env>[].address.id | int/null | 独立域名记录 ID，仅 `type` 为 `custom` 时有值，内置地址为 `null` |
| envs.<env>[].address.url | string | 完整访问地址 URL |
| envs.<env>[].address.type | string | 地址类型：`subdomain`（子域名）/ `subpath`（子路径）/ `custom`（独立域名） |

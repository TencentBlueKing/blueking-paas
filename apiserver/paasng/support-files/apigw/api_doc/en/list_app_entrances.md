### Function Description
List all access entrances of an application across all modules and environments, including both platform-allocated built-in addresses (`subdomain` / `subpath`) and user-bound custom domains (`custom`).

### Request Parameters

#### 1. Path Parameters:
| Parameter Name | Parameter Type | Required | Description |
| -------------- | -------------- | -------- | ----------- |
| app_code | string | Yes | Application ID, e.g. "appid1" |

#### 2. API Parameters:
None.

### Request Example
```bash
curl -X GET -H 'X-Bkapi-Authorization: {"bk_app_code": "apigw-api-test", "bk_app_secret": "***", "bk_token": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/prod/bkapps/applications/appid1/entrances/
```

### Response Example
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

### Response Fields
| Field | Type | Description |
| ----- | ---- | ----------- |
| name | string | Module name |
| is_default | boolean | Whether this is the default module |
| envs | object | Access entrances grouped by environment name (e.g. `stag`, `prod`) |
| envs.<env>[].module | string | Module name |
| envs.<env>[].env | string | Environment name |
| envs.<env>[].is_running | boolean | Whether the environment is currently running |
| envs.<env>[].address | object | Access address details |
| envs.<env>[].address.id | int/null | Custom domain record ID; set only when `type` is `custom`, `null` for built-in addresses |
| envs.<env>[].address.url | string | Full access URL |
| envs.<env>[].address.type | string | Address type: `subdomain` / `subpath` / `custom` |

### 功能描述

应用身份接口：为应用创建一个 Agent 沙箱，接口在沙箱就绪、可以接受请求后才返回。

仅供应用身份角色 `NON_SYSTEM_APP_SCOPED_MAINTAINER` (自身应用管理角色) 调用（需管理员通过 `create_authed_app_user` 命令登记调用方）。调用方必须经 API 网关应用认证访问（该角色为应用身份，仅使用 SysAPIClient private token 认证不成立）；路径中的 `app_code` 必须与鉴权用的 `bk_app_code` 一致，只能为自身应用创建沙箱。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| app_code | string | 是 | 应用 ID，必须与鉴权用的 bk_app_code 一致 |

#### 2、接口参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| name | string | 否 | 沙箱名称，租户内应用内唯一，未提供时自动生成 |
| env_vars | object | 否 | 沙箱环境变量 |
| snapshot | string | 否 | 沙箱初始化使用的快照（镜像），不提供时使用默认镜像 |
| snapshot_entrypoint | array | 否 | 自定义镜像的入口启动命令 |
| workspace | string | 否 | 沙箱工作空间 |
| ttl_seconds | integer | 否 | 固定 TTL 模式的存活时长（秒），与 idle_timeout_seconds 互斥 |
| idle_timeout_seconds | integer | 否 | 闲置回收时长（秒），与 ttl_seconds 互斥 |
| volume_mounts | array | 否 | 共享卷挂载列表，元素为 {volume_id, mount_path, read_only} |
| workload_type | string | 否 | 工作负载类型：default（普通 Pod）/ sandbox_instance |
| cpu | number | 否 | CPU 上限（核），不能超过应用的沙箱资源上限，不提供则取默认值 |
| memory | number | 否 | 内存上限（GB），不能超过应用的沙箱资源上限，不提供则取默认值 |

### 请求示例

```
curl -X POST -H 'x-bkapi-authorization: {"bk_app_code": "bk_dbm", "bk_app_secret": "***"}' -H 'Content-Type: application/json' -d '{"name": "sbx-demo", "env_vars": {"DEBUG": "false"}}' --insecure https://bkapi.example.com/api/bkpaas3/prod/app_scoped/agent_sandbox/applications/bk_dbm/sandboxes/
```

### 返回结果示例

Status: Created

```json
{
    "uuid": "1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d",
    "name": "sbx-demo",
    "snapshot": "python:3.11-alpine",
    "target": "default",
    "env_vars": {"DEBUG": "false"},
    "volume_mounts": [],
    "cpu": "4.00",
    "memory": "2.00",
    "workload_type": "default",
    "status": "running",
    "created": "2026-12-15 12:00:00",
    "expired_at": "2026-12-15 12:30:00",
    "last_active_at": "2026-12-15 12:00:00",
    "idle_timeout_seconds": null
}
```

### 返回结果参数说明

| 名称 | 类型 | 说明 |
| ------ | ------ | ------ |
| uuid | string | 沙箱 UUID（带连字符格式），用于后续按 UUID 操作沙箱 |
| name | string | 沙箱名称 |
| snapshot | string | 沙箱使用的快照（镜像） |
| target | string | 沙箱所属目标区域（集群） |
| env_vars | object | 沙箱环境变量 |
| volume_mounts | array | 已解析的共享卷挂载列表 |
| cpu | string | CPU 上限（核） |
| memory | string | 内存上限（GB） |
| workload_type | string | 工作负载类型：default（普通 Pod）/ sandbox_instance |
| status | string | 记录的生命周期状态：pending、running、stopped、deleted、err_creating、err_deleting |
| created | string | 创建时间 |
| expired_at | string | 过期时间（预计删除时间），闲置回收模式下随最后活跃时间顺延 |
| last_active_at | string | 最后活跃时间 |
| idle_timeout_seconds | integer | 闲置回收时长（秒），为 null 表示固定 TTL 模式 |

### 常见错误

| 错误码 | HTTP 状态码 | 说明 |
| ------ | ------ | ------ |
| SYSAPI_CLIENT_PERM_DENIED | 403 | 调用方未登记为 `NON_SYSTEM_APP_SCOPED_MAINTAINER` 角色，或未通过网关应用认证，或网关应用与当前认证客户端不匹配，或调用方与路径 app_code 不一致 |
| AGENT_SANDBOX_ALREADY_EXISTS | 409 | 同名沙箱已存在 |
| AGENT_SANDBOX_CREATE_FAILED | 400 | 沙箱创建失败，data.logs 返回失败日志 |
| AGENT_SANDBOX_ACTIVE_COUNT_LIMIT_EXCEEDED | 400 | 达到应用的活跃沙箱数量上限 |
| AGENT_SANDBOX_RESOURCE_LIMIT_EXCEEDED | 400 | 请求的 cpu/memory 超出应用的沙箱资源上限 |
| AGENT_SANDBOX_IMAGE_VALIDATE_FAILED | 400 | snapshot 镜像在镜像仓库中不存在 |
| AGENT_SANDBOX_VOLUME_NOT_FOUND | 400 | volume_mounts 中的 volume 不存在或未授权给本应用 |

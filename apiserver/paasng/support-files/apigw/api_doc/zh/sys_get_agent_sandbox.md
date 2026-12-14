### 功能描述

以应用身份按 UUID 查询单个 Agent 沙箱的平台记录信息。调用方须具备 AIDEV 系统角色，且沙箱必须属于 AI Agent 应用，否则返回 403。

已软删除的沙箱记录仍可查询（`status` 为 `deleted`）。本接口为纯查询读，不会刷新 `last_active_at`，不会延长闲置回收期限。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| -------- | -------- | --- | -------- |
| sandbox_id | string | 是 | 沙箱 ID（UUID），为创建接口返回的沙箱 UUID |

#### 2、接口参数

暂无。

### 请求示例

```
curl -X GET -H 'x-bkapi-authorization: {"bk_app_code": "bkaidev", "bk_app_secret": "***"}' --insecure https://bkapi.example.com/api/bkpaas3/stag/system/agent_sandbox/sandboxes/1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d
```

### 返回结果示例

Status: OK

```json
{
    "uuid": "1a2b3c4d-5e6f-4a1b-8c9d-0e1f2a3b4c5d",
    "name": "sbx-demo",
    "snapshot": "python:3.11-alpine",
    "target": "default",
    "env_vars": {},
    "volume_mounts": [],
    "cpu": "4.00",
    "memory": "2.00",
    "workload_type": "default",
    "status": "running",
    "created": "2026-12-14 12:00:00 +0800",
    "expired_at": "2026-12-14 12:30:00 +0800",
    "last_active_at": "2026-12-14 12:10:00 +0800",
    "idle_timeout_seconds": null
}
```

### 返回结果参数说明

| 名称 | 类型 | 说明 |
| ------ | ------ | ------ |
| uuid | string | 沙箱 UUID（带连字符格式），按 UUID 区分同名重建的实例 |
| name | string | 沙箱名称 |
| snapshot | string | 沙箱使用的快照（镜像） |
| target | string | 沙箱所属目标区域（集群） |
| env_vars | object | 沙箱环境变量 |
| volume_mounts | array | 已解析的共享卷挂载列表 |
| cpu | string | CPU 上限（核） |
| memory | string | 内存上限（GB） |
| workload_type | string | 工作负载类型：default（普通 Pod）/ sandbox_instance |
| status | string | 平台记录的生命周期状态：pending、running、stopped、deleted、err_creating、err_deleting；`deleted` 表示平台已完成删除流程 |
| created | string | 创建时间 |
| expired_at | string | 过期时间（预计删除时间），闲置回收模式下随最后活跃时间顺延 |
| last_active_at | string | 最后活跃时间，即 PaaS 判定闲置使用的时间 |
| idle_timeout_seconds | integer | 闲置回收时长（秒），为 null 表示固定 TTL 模式 |

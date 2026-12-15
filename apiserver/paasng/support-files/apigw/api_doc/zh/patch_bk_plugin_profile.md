### 功能描述

编辑蓝鲸插件档案信息（插件简介、联系人员、插件分类、插件使用方），仅限 AIDEV 系统角色调用。

接口采用部分更新语义：仅更新请求中显式携带的字段，未传字段保持原值；显式 null 或空字符串清空对应字段。

### 请求参数

#### 1、路径参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| :--- | :--- | :--- | :--- |
| code | string | 是 | 应用 ID |

#### 2、接口参数

| 参数名称 | 参数类型 | 必须 | 参数说明 |
| :--- | :--- | :--- | :--- |
| introduction | string 或 null | 否 | 插件简介，最长 512 字符；未传不变，空字符串或 null 清空 |
| contact | string 或 null | 否 | 联系人员，使用 `,` 分隔的用户名，最长 128 字符；未传不变，空值清空 |
| tag | int 或 null | 否 | 插件分类 ID，必须是已存在的分类；未传不变，null 清除分类 |
| distributors | string 数组 | 否 | 插件使用方代号列表；未传不变，传入时整体替换，空数组清空 |

至少需要携带上述一个字段。

### 请求示例

```bash
curl -X PATCH \
  -H 'Content-Type: application/json' \
  -H 'X-Bkapi-Authorization: {"bk_app_code": "bk_aidev", "bk_app_secret": "***"}' \
  -d '{"introduction": "智能体插件简介", "contact": "user1,user2", "tag": 1, "distributors": ["bkchat"]}' \
  --insecure \
  https://bkapi.example.com/prod/system/bk_plugins/ai-test/profile/
```

### 返回结果示例

```json
{
    "introduction": "智能体插件简介",
    "contact": "user1,user2",
    "tag": 1,
    "api_gw_name": "bp-ai-test",
    "api_gw_id": 1,
    "api_gw_last_synced_at": "2026-11-30 10:00:00"
}
```

### 返回结果参数说明

| 字段 | 类型 | 是否必填 | 描述 |
| --- | --- | --- | --- |
| introduction | null 或 string | 否 | 插件简介 |
| contact | null 或 string | 否 | 联系人员，使用 `,` 分隔的用户名 |
| tag | null 或 int | 否 | 插件分类 ID |
| api_gw_name | null 或 string | 否 | 已绑定的 API 网关名称 |
| api_gw_id | null 或 int | 否 | 已绑定的 API 网关 ID |
| api_gw_last_synced_at | null 或 string | 否 | 最近一次同步网关的时间 |

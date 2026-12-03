### Description

Partially update a bk_plugin's profile (introduction, contact, tag and distributors). Only the AIDEV system role is allowed to call this API.

Fields not present in the request body keep their current values; explicit null or empty string clears the corresponding field. All changes in a single request are applied atomically: if any field fails, the whole request is rolled back.

### Request Parameters

#### 1、Path Parameters

| Parameter | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| code | string | Yes | Application ID |

#### 2、Body Parameters

| Parameter | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| introduction | string or null | No | Plugin introduction, max 512 chars; unchanged if absent, cleared on empty |
| contact | string or null | No | Contacts separated by `;`, max 128 chars; unchanged if absent, cleared on empty |
| tag | int or null | No | Plugin tag ID, must be an existing tag; unchanged if absent, cleared on null |
| distributors | string array | No | Distributor code_name list; unchanged if absent, replaced as a whole when given, cleared by an empty array |

At least one of the fields above is required.

### Request Example

```bash
curl -X PATCH \
  -H 'X-Bkapi-Authorization: {"bk_app_code": "bk_aidev", "bk_app_secret": "***"}' \
  -d '{"introduction": "agent plugin introduction", "tag": 1, "distributors": ["bkchat"]}' \
  --insecure \
  https://bkapi.example.com/prod/system/bk_plugins/ai-test/profile/
```

### Response Example

```json
{
    "introduction": "agent plugin introduction",
    "contact": "user1;user2",
    "tag": 1,
    "api_gw_name": "bp-ai-test",
    "api_gw_id": 1,
    "api_gw_last_synced_at": "2026-11-30 10:00:00"
}
```

### Response Parameters Description

| Field | Type | Required | Description |
| --- | --- | --- | ---- |
| introduction | null or string | No | Plugin introduction |
| contact | null or string | No | Contacts separated by `;` |
| tag | null or int | No | Plugin tag ID |
| api_gw_name | null or string | No | Bound API gateway name |
| api_gw_id | null or int | No | Bound API gateway ID |
| api_gw_last_synced_at | null or string | No | Time of the last gateway sync |

# 发布到开发者中心

项目所有者选一个版本，AppSpark 把它作为标准云原生应用发布到蓝鲸开发者中心的生产环境，拿到可以分享的访问地址。
应用默认模块的源码来源是 AppSpark，代码在 `app_spark_api/publication/` 和 `app_spark_api/infras/bk_paas/`，
发布的各步骤按执行顺序放在 `publication/steps/` 下。

## 前置要求

### 在开发者中心开通权限

缺了下面任何一件，发布都会失败并提示「AppSpark 未获得开发者中心授权，请联系管理员」：

1. 把本服务的 app_code（`APP_CODE`，默认 `bk-app-spark`）注册为 AppSpark 系统角色（角色值 100）。在开发者中心
   apiserver 里执行：

   ```bash
   python manage.py create_authed_app_user --bk_app_code bk-app-spark --role 100
   ```

2. 网关资源权限：开发者中心的 bkpaas3 网关已为 `bk-app-spark` 预授权发布要用的资源，用默认 app_code 时不需要
   申请。改了 `APP_CODE` 时，要在 API 网关上为它申请 `BKPAAS_APIGW_NAME` 指向的网关的资源权限，至少包括
   `sys_validate_app_basic_info`、`create_sys_app_spark_app`、`upload_ai_agent_source_package_via_link`、
   `sys_deploy_with_module`、`sys_get_deployment_result`。

### 项目源码

构建方式固定为 `buildpack`，项目源码里要带 `app_desc.yaml` 与 `.python-version`。开发者中心的 Python 构建
工具要支持 heroku-24、Python 3.14 与 uv。

### 配置

开发者中心的系统 API 走蓝鲸 API 网关，以本服务的应用身份调用，不需要用户登录态：

- 必填：`APP_SECRET`、`BK_API_URL_TMPL`、`BLOBSTORE_BKREPO_CONFIG`（源码包存在制品库，见
  [发布用的源码包](repo_server.md#发布用的源码包)）、`RABBITMQ_*`（发布在 Celery worker 上执行）
- 可选：`APP_CODE`（默认 `bk-app-spark`，与网关预授权一致）、`BKPAAS_APIGW_NAME`（不同版本的开发者中心不一样）、
  `BKPAAS_APIGW_ENVIRONMENT`、`BKPAAS_URL`

说明和默认值见 [conf.yaml.tpl](../conf.yaml.tpl)「发布到开发者中心」「蓝鲸 API 网关」。

## 版本与检查点

有文件变更时，Agent 先把代码提交推到远端，再用当前本地时间打 Git tag，如 `v20261125-123456-632`，精确到毫秒。
如果同名 tag 已被占用，就再取一次当前时间。远端已指向这次提交就算成功；网络错误不换号。
整个过程不重复提交代码，也不改动已有 tag。

本地时间指 Agent 进程的时区。镜像固定为 `Asia/Shanghai`。本地开发时 Agent 继承宿主机的 `TZ`。
API 启动沙箱 Agent 时不再传入 `TZ`。版本号不含时区，不要按浏览器或当前请求的时区解析。

每个会话默认保留最近 10 条检查点，可用 `AGENT_CHECKPOINTS_KEPT` 调整。更早的检查点记录会在回收时删除，
远端 tag 仍保留。这个配置不改变项目发布时的数量上限。

项目所有者通过 `GET /api/projects/{project_id}/versions/` 获取可发布版本，其他人访问返回 404。
所有会话的检查点按登记时间倒序排列，同一时刻按登记主键倒序。**先取最近 10 条，再排除中断项**，
不从更早的记录补位。例如最近 10 条中有 2 条中断，就只返回 8 个版本；没有可选版本时返回 `[]`。

每项包含版本号 `version_id`、登记时间 `saved_at`、来源会话序号 `conversation_number`、
变更说明 `summary`、摘要状态 `summary_status`、是否最新 `is_latest` 和是否在线 `is_online`。
新旧版本均使用原始 Git tag 作为版本号。线上版本即使已不在列表中，仍可通过发布状态查看。

首次发布、更新、下架后重新发布均调用 `POST /api/projects/{project_id}/publication/publish/`。
传入列表里的 `version_id` 就按原标签打包；不传时选列表第一项。指定版本不在列表中返回 400
`PUBLICATION_VERSION_NOT_FOUND`，不会改发最新版。未指定且列表为空返回 400 `PUBLICATION_NO_VERSION`。
目标已在线上时返回 409 `PUBLICATION_VERSION_ALREADY_ONLINE`，不创建任务。切换版本不改变工作区、对话或业务数据。

### 版本变更说明

完整检查点登记后即可发布。Agent 在后台只根据当轮用户输入生成摘要，去掉客套和重复内容，保留主要需求和限制。
模型按用户表达需求时的主要语言撰写中文或英文摘要。中英混用时忽略代码、技术术语、文件路径和 URL，
无法判断时默认使用中文。摘要生成后不会随查看者的界面语言改变。
摘要帮助用户按对话意图辨认版本，不读取代码 diff，也不保证所提需求均已实现。没有当轮文本时不使用历史消息替代。

摘要标题为 `type(scope): subject`，例如 `style(login): 仅加宽登录页按钮`。
`type` 必填，只能是 feat、fix、docs、style、refactor、perf、test、chore 之一。
无法确定影响范围时省略 `scope` 和括号，例如 `fix: 修复偶发闪退` 或 `fix: Prevent intermittent crashes`。
全文最多 120 个字符，尽量精简。仅在标题不足以说明需求时，空一行补充正文。
中断、没有文件改动的轮次不生成摘要，旧版本不补生成。

发布状态的 `version_summaries` 按版本号索引最新版本、线上版本、进行中任务和最近失败涉及的版本。
每项的 `status` 为 `generating`（生成中）、`ready`（展示 `summary`）或 `unavailable`（暂无变更说明）。
生成失败、旧版没有摘要或登记后两分钟仍未收到结果时，均按 `unavailable` 展示。摘要不影响版本选择和部署。

摘要也会作为 Git Notes 推送到 Forgejo 的 `refs/notes/commits`，不改提交标题、SHA 或版本标签。
控制面回写和 Git Notes 推送失败时互不回滚。普通克隆不会拉取 notes，可在本地用
`git fetch origin refs/notes/commits:refs/notes/commits` 拉取后，用 `git notes show <版本标签>` 查看。

## 怎么工作

```mermaid
flowchart LR
    V[选版本] --> B["绑定应用<br/>首次发布时创建"]
    B --> P[打包源码]
    P --> U[上传制品库]
    U --> D[提交部署]
    D --> R[轮询部署结果]
```

1. **选版本**：按项目版本列表校验并记录目标 `version_id`。任务受理后不因新增检查点而改变目标。
2. **绑定应用**：首次发布时在开发者中心创建应用，之后一直复用。已发布时再发布就是更新版本，完成前线上旧版本
   继续服务。项目开通过预览增强服务（之后预览实例被回收也算）时，每次发布都为应用默认模块绑定同名增强服务，已绑定
   时开发者中心直接返回成功；正式实例在随后部署时分配，环境变量名与预览一致。绑定失败时本次发布失败，不提交部署。
3. **打包、上传、提交部署**：在 Celery worker 上执行，之后由 blue_krill 的 `poll_task` 每 3 秒轮询一次部署结果，
   超过 15 分钟判失败。
4. **展示结果**：任务结束后，发布面板打开时主动展开最近一次部署记录；用户看过之后不再自动弹出，下一次任务结束后
   又会出现。线上版本和最近一次失败不受影响。

接口挂在 `/api/projects/{project_id}/publication/` 下，只对项目所有者可见，其他人一律 404。同一个项目同时只能
有一个发布任务。

## 关键设计决策

- **应用 ID 固定为项目 ID，名称只在首次发布时传一次**。名称默认取项目名称，按开发者中心的规则过滤后为空就用
  项目 ID。AppSpark 不保存名称，也不在本地查重，重名以开发者中心为准：发布面板打开和改名时调
  `publication/app-name-validate/` 问开发者中心；发起首次发布时建任务前再问一次，重名直接返回 409
  `PUBLICATION_APP_NAME_CONFLICT`，不建任务也不留失败记录。问不到开发者中心时照常发起，由创建应用时的校验兜底；
  建任务后才撞名同样返回 409，但会留下一条失败记录。
- **发布状态从任务表推出来，不另存**：线上版本、进行中的任务、最近一次失败都由发布任务记录得出，不会和任务
  本身不一致。
- **提交部署不重试**：worker 崩溃或部署请求结果不明时，不重做也不重发，以免重复部署，让用户到开发者中心查看
  部署记录。轮询只读不写，停了（投递失败、消息丢失）也不重新投递：查询发布状态时，发起 10 分钟还没提交部署、
  或部署超过 15 分钟仍未结束的任务直接判失败。
- **失败按该由谁处理区分**：应用名称重名返回 409，用户改名即可；开发者中心按其他业务规则拒绝（如应用 ID 已存在）
  返回 400，detail 原样是开发者中心的说明；
  开发者中心连不上、5xx 或限流返回 502；本服务没配好对接或没获得授权返回 503；本服务内部错误返回 500。
- **打包会占住 worker 几分钟**：`celery-worker` 的并发数要留出余量。

## 脱离 AppSpark 管理

用户在开发者中心把应用改成代码仓库部署后，应用就脱离 AppSpark 管理，之后的发布会失败并提示到开发者中心操作。

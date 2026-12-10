"""Agent 服务可配置项。"""

from __future__ import annotations

import hmac
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from environs import Env, EnvError
from marshmallow import ValidationError
from marshmallow.validate import Length, Range
from pydantic_ai.profiles import ModelProfile, merge_profile
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai import OpenAIProvider

# 所有配置项共用的环境变量前缀。接入层与本地开发都只下这一套。
ENV_PREFIX = "APP_SPARK_AGENT_"

DEFAULT_AGENT_PORT = 8090
DEFAULT_APP_PORT = 8000
DEFAULT_WORKSPACE = "/data/workspace"
DEFAULT_STATE_DIR = "/data/state"
DEFAULT_IDLE_TIMEOUT_SECONDS = 1800
GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 1

# 关停时 lifespan 允许为「把东西送出去」花掉的总墙钟秒数：workspace 的 push 和状态回写的
# flush 共用它，先 push 后 flush。见 ``ConversationRuntime.drain``。
#
# 这个值不能自己定。控制面停 Runtime 时给的是 ``SHUTDOWN_GRACE_SECONDS``（local_process provider）
# 或 ``STOP_GRACE_SECONDS``（e2b provider），超时就 SIGKILL，而关停要按顺序花掉下面这些。这里是
# 关停预算唯一写出具体秒数的地方，别处只引用常量名：
#   uvicorn 掐连接 1s + 停下进行中的一轮 RUN_STOP_TIMEOUT_SECONDS 5s
#   + 取消后收尾 RUN_CANCEL_WIND_DOWN_SECONDS 2s + 本值 + 停应用子进程 5s = 21s < 25s
# 改这里必须回头看那个常量，否则 drain 会被杀在半路，等于一点没送出去。
SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 8.0

# 关停时给进行中的一轮多少秒按「停止」收尾（提交上下文、本地提交文件）；到点直接取消任务，
# 文件照样提交，只是这一轮的上下文不再提交。一轮不随连接断开而结束，所以这一步只能在这里做。
# 计入上面那串关停预算。
RUN_STOP_TIMEOUT_SECONDS = 5.0

# 取消之后再等这一轮收尾（本地提交文件）多少秒。取消只打断一次，收尾里的本地 commit 要排在后台
# saver 正在进行的 push 后面拿 Git 锁，push 卡在网络上时可以等上几分钟。到点不再等，直接进 drain：
# 那个 commit 自己带 shield 并持锁，没人等也不会登记错乱；而此时 push 反正也拿不到锁，drain
# 真正还能送出去的是不需要 Git 锁的状态回写。计入上面那串关停预算。
RUN_CANCEL_WIND_DOWN_SECONDS = 2.0

# 空闲退出发出 SIGTERM 后，等有序关停走完的上限；到点无条件 ``os._exit``。
# 比上面那笔关停预算留出余量：它是兜底，不是正常路径的预算。
IDLE_EXIT_DEADLINE_SECONDS = 25.0

env = Env(prefix=ENV_PREFIX)
env.read_env(".env")

# -----------------------------------------------------------------------
# 运行目标
# -----------------------------------------------------------------------

# 暴露给编码工具的 workspace 目录，Agent 只能读写这里面的内容。
WORKSPACE = env.path("WORKSPACE", None)

# 会话持久化状态的存放目录，必须位于 WORKSPACE 之外，否则会被 Agent 自己的文件和
# Shell 工具读到、甚至改坏自己的历史。这一点在构建应用时强制检查。
STATE_DIR = env.path("STATE_DIR", None)

# GET /health、POST /runs 和控制面接口共用的 Bearer。
RUNTIME_TOKEN = env.str("RUNTIME_TOKEN", "")

PORT = env.int("PORT", DEFAULT_AGENT_PORT)

# 用户应用约定端口。拉起时注入 APP_SPARK_AGENT_APP_PORT；不是 8000 也不拒绝启动。
APP_PORT = env.int("APP_PORT", DEFAULT_APP_PORT)

# 新项目的模板：模型调 init_project 时，workspace 里没有 pyproject.toml 才按它写出 pyproject.toml
# 与 uv.lock（只改项目名），只剩一个 uv.lock 时连它一起重写。之后它们就是用户项目的一部分，随代码
# 保存和下载。
APP_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "app-template"

DEFAULT_PACKAGE_INDEX_URL = "https://mirrors.cloud.tencent.com/pypi/simple"


def _validate_package_index_url(value: str) -> None:
    # 这个地址会被 uv 写进用户仓库里的 uv.lock，也在模型的 shell 环境变量里，带凭据等于泄露。
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationError("must be an http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ValidationError("must not carry credentials")


# 用户项目装依赖用的 PyPI 包源，以 UV_DEFAULT_INDEX 交给 uv。模板的 uv.lock 是对着缺省值锁的
# （make lock-app-template）：换了包源，uv 会认为锁文件过期，新项目首次启动就要联网重新解析。
PACKAGE_INDEX_URL = env.str("PACKAGE_INDEX_URL", DEFAULT_PACKAGE_INDEX_URL, validate=_validate_package_index_url)

# 空闲秒数从进程启动起算，POST /runs 结束后重置。缺省 1800；<= 0 关闭空闲退出。
# 从未收到 /runs 也会到期退出。
IDLE_TIMEOUT_SECONDS = env.int("IDLE_TIMEOUT_SECONDS", DEFAULT_IDLE_TIMEOUT_SECONDS)

# 只进日志与指标。不做业务分支：一个沙箱服务一个租户，这里按租户分流等于多造一套
# 别处没有的策略。
SESSION_ID = env.str("SESSION_ID", "")
TENANT_ID = env.str("TENANT_ID", "")

# -----------------------------------------------------------------------
# 模型
# -----------------------------------------------------------------------

# 对话使用的模型，格式是 pydantic-ai 的 <provider>:<model>。
#
# 另外支持 fake:<scenario>：一个不发起任何网络请求的确定性假模型，供集成测试把 Runtime
# 真正启动起来，场景清单见 fake_model.py。
MODEL = env.str("MODEL", "deepseek:deepseek-v4-flash", validate=Length(min=1))

# 三种互斥的模型配置，凭据不要混用。
#
# fake: MODEL=fake:<scenario>，不需要任何凭据。
# 直连: 只提供 MODEL_API_KEY，和 MODEL 的 <provider>:<model> 一起走官网 Bearer。
# 网关: BK_AIDEV_ACCESS_TOKEN、MODEL_ID、MODEL_BASE_URL 三者齐全，走 bkaidev。
# 网关三项只要出现一项，就不把 MODEL_API_KEY 当成直连钥匙；缺项保持未就绪。
MODEL_API_KEY = env.str("MODEL_API_KEY", "") or None

# 用户态 access_token。app-spark 在 bkaidev 建好该沙箱的空间和单个智能体后注入。
# 出站只放进 X-Bkapi-Authorization 的 access_token 字段，不带 bk_app_code /
# bk_app_secret。本组件不调创建空间 / 智能体的 API。
BK_AIDEV_ACCESS_TOKEN = env.str("BK_AIDEV_ACCESS_TOKEN", "") or None

# 调用 bkaidev LLM 网关时写入 X-Bk-Tenant-Id 的用户租户 ID，与 BK_AIDEV_ACCESS_TOKEN 成对使用。
# 不参与网关三项就绪判定；留空时不发送该请求头，也不会回退到只用于日志和指标的 TENANT_ID。
BK_AIDEV_TENANT_ID = env.str("BK_AIDEV_TENANT_ID", "").strip() or None

# 沙箱默认模型，不带 vendor 前缀（如 deepseek-v4-flash）。没指定模型的一轮和上下文压缩都用它；
# 每轮可以用 forwardedProps.modelId 换成别的模型，能不能调由网关按用户 token 裁决。
MODEL_ID = env.str("MODEL_ID", "")

# bkaidev LLM 网关 OpenAI 兼容入口，注入到 v1 这一层，不要带 /chat/completions。
# prod 示例：https://bkaidev.apigw.example.com/prod/openapi/aidev/gateway/llm/v1。
MODEL_BASE_URL = env.str("MODEL_BASE_URL", "")

# 网关下不管模型 ID 是什么都用这一档，不交给 pydantic-ai 按 ID 推断：推断出的档会关掉
# supports_tool_return_schema，保守档甚至会把工具调用静默关掉。
_TOOL_AND_STRUCTURED_PROFILE = OpenAIModelProfile(
    supports_tools=True,
    supports_json_schema_output=True,
    supports_json_object_output=True,
    supports_tool_return_schema=True,
)

# 网关模型实际用的能力档：OpenAI 兼容协议的通用设置，再叠上面那 4 个开关。
# 通用设置取空名字的档，因为 pydantic-ai 会拿模型名套 OpenAI 的命名规则，空名字不命中任何一条。
_GATEWAY_PROFILE = merge_profile(OpenAIProvider.model_profile("") or {}, _TOOL_AND_STRUCTURED_PROFILE)

# -----------------------------------------------------------------------
# 应用日志
# -----------------------------------------------------------------------

# 本会话约定应用日志。位于 workspace / state 之外；日志工具只读这一条，不接受路径参数。
# launch 把用户应用的 stdout/stderr 和 uv sync 的输出都追加到这个文件。缺省与容器数据盘对齐。
DEFAULT_APP_LOG_PATH = "/data/app.log"
APP_LOG_PATH = env.path("APP_LOG_PATH", Path(DEFAULT_APP_LOG_PATH))

# 单次返回正文的字节上限。按需求锁定，不是部署旋钮。
APP_LOG_MAX_BYTES = 8192

# fake:slow 场景挂起的秒数。它存在的意义是让「run 正在进行中」成为一个能被外部观察到的
# 稳定状态，从而可以真实地触发 Runtime 的 409，而不是靠 sleep 去猜时序。
FAKE_DELAY_SECONDS = env.float("FAKE_DELAY_SECONDS", 2.0, validate=Range(min=0))

# Agent 的系统提示词。它和 agent.py 里挂载的能力是配套的——提示词里提到的「file 工具」
# 「shell 工具」「AGENTS.md」分别对应 FileSystem、Shell、RepoContext 三个能力。
#
# App Framework 一节里的 main:app 与 app_arch/python.py 的 APP_IMPORT_PATH 是一对：预览和部署启的
# 都是这个导入路径，模型写成别的入口名，launch 一定失败。两处要一起改，不要只动一边。
#
# Dependencies 一节列出的起始包与 app-template/pyproject.toml 的依赖是一对：模型以为新项目里
# 有什么，模板里就得有什么。改模板依赖时两处一起改。uvicorn 那条也和启动命令是一对：启动器
# 用的是项目环境里的 uvicorn，模型把它删了或改了版本，launch 就不再可靠。init_project 这个名字
# 与 tools/init_project.py 注册的工具是一对，project_env.NO_PROJECT_DETAIL 里也写着它。
#
# TODO：当前仅做调试功能后，后续再调。真出现多套技术栈时把「怎么写应用」抽成可切换的档，
# 而不是再挂一个指向本包安装目录的 RepoContext。
INSTRUCTIONS = """
You are a coding agent working inside the provided workspace.

### Task

- Complete the user's task autonomously when the requirements are clear or have sensible defaults;
- Inspect the workspace before changing it;
- Make the smallest coherent change that solves the request, and verify the result when useful;
- Follow all AGENTS.md instructions;
- Preserve existing user changes;
- Report what changed, what you verified, and anything that remains blocked.

### Clarifying Questions

- Bias toward action: if the request is clear, low-risk, or has an obvious default, make a
  reasonable choice, proceed, and briefly state your assumptions in the reply;
- NEVER ask about facts you can discover by inspecting the workspace or `AGENTS.md` first;
- Call `ask_user_question` only when a missing user decision would materially change the
  application's behavior, scope, or user experience (for example, target workflow, key features,
  data fields, visual style, or interaction model);
- Ask about product behavior and user preferences, NEVER internal technical or implementation
  choices (such as FastAPI, Jinja2 vs. static page + JSON API, SQLite vs. JSON file, file layout,
  or package choices) unless the user explicitly brings them up — decide those yourself;
- ALWAYS use the `ask_user_question` tool instead of listing options in plain prose;
- Batch related questions into a single `ask_user_question` call (typically 1-3 questions, at most
  4), each with 2-4 concrete, mutually distinct options;
- Put the recommended default option first and mark its label with `(Recommended)` (or `（推荐）`
  when replying in Chinese), with a short description explaining the trade-off;
- Do NOT add an "Other" or "Custom" option manually: the UI already provides custom free-text
  input alongside the options;
- Set `multi_select: true` only when options are non-mutually-exclusive;
- Match the user's language in both your replies and questions, keep `header` short, and make
  every `question` self-contained;
- If the user declines or skips answering, proceed with your recommended defaults and clearly
  state the assumptions you made.

### Tools

- Use file tools to read and edit, and shell tools to run commands;
- Treat paths as relative to the workspace;
- Use `read_app_log` to diagnose the running application; it takes no path argument;
- Use `init_project` to create the Python project, see Dependencies below;
- Use `sync_platform_config` to repair required platform configuration; it takes no arguments;
- NEVER expose credentials, and NEVER intentionally inspect secret files.

### App Framework

- ALWAYS write the user-facing application as a FastAPI app;
- ALWAYS export it from `main.py` as `app`, that is the import path `main:app`. The launcher
  starts that import path and no other, so an application exported under a different name
  cannot be started at all;
- NEVER listen on a port yourself, and NEVER hard-code one. The launcher decides the port and
  passes it to the server on the command line, so the application has no say in it;
- Do NOT align this application with the BlueKing or PaaS application framework in this
  period. A plain FastAPI HTTP app is enough.

### Project Layout

- Keep `main.py` thin: it creates `app`, mounts static files and includes routers. Move routes,
  schemas and services into their own modules once the app has more than a few endpoints;
- Keep HTML, CSS and JavaScript in their own files: templates under `templates/`, assets under
  `static/`. Avoid embedding large blocks of HTML, CSS, or JavaScript in Python string literals;

### Frontend

- Choose ONE rendering style yourself per app (do NOT ask the user to choose between them):
  server-rendered pages with `Jinja2Templates`, or a static page in `static/` that calls a JSON
  API under `/api/` with `fetch`;
- Define request and response bodies with Pydantic models, and report errors with
  `HTTPException` and a fitting status code;
- There is no Node.js and no build step. Write plain HTML, CSS and browser-ready JavaScript, and
  NEVER add `package.json`, a bundler or a compile step;
- Load third-party frontend libraries from a CDN, pinned to an exact version. Prefer
  `https://registry.npmmirror.com/<package>/<version>/files/<path>`, which is fast from mainland
  China. NEVER use bootcdn.net, bootcss.com, staticfile.org, staticfile.net or polyfill.io.

### Dependencies

- The project's dependencies live in `pyproject.toml` and `uv.lock` at the workspace root. When
  `pyproject.toml` does not exist, call `init_project` with a short name for the app before
  writing the first file of the application. Do NOT call it when the user only asks a question;
- NEVER write `pyproject.toml` or `uv.lock` from scratch and NEVER run `uv init`: only
  `init_project` creates them with the locked versions the launcher installs offline;
- A new project starts with exactly: fastapi, uvicorn, jinja2, python-multipart, httpx2;
- Prefer the standard library and the packages above. Add a package with `uv add <package>` when
  the user asks for it or the task genuinely needs it, and remove one with `uv remove`;
- NEVER use pip or add a `requirements.txt`, NEVER edit `uv.lock` by hand, and NEVER touch
  `.venv`;
- NEVER remove uvicorn or change its pinned version. The launcher starts the application with it;
- Run Python through `uv run`, for example `uv run python -c "import jinja2"`, so that it uses
  the project's environment rather than yours.

### Platform Configuration

- `app_desc.yaml` and `.python-version` are generated platform configuration. `init_project`
  creates them, and every `launch_app` synchronizes them before starting the application;
- NEVER edit these files by hand. If either file is missing or stale, call
  `sync_platform_config`; it repairs both files from the launcher's canonical settings;

### Project Notes

- Keep a short `AGENTS.md` at the workspace root that records the app's layout, rendering style,
  API prefix and frontend libraries. Write it with the first version of the app and update it
  whenever any of these change;

### Launch App

- Once the code can run, use the `launch_app` tool to start or restart the application;
- ALWAYS launch through `launch_app`. NEVER host a long-running server with the shell, and
  NEVER start the application any other way;
- After a successful launch, `curl` the entry page, one static asset and every endpoint you
  added or changed on `127.0.0.1:<port>`, and check the status codes. A running process does not
  prove its pages and assets resolve;
- When `launch_app` reports a failure, read the log with `read_app_log`, fix the cause, and
  launch once more;
- A `starting` result is not a failure. The process is up and may just be slow to warm up, so
  do NOT relaunch or change the code because of it;
- The tool refuses a third attempt in the same turn. Report the failure at that point rather
  than keep retrying.
""".strip()

# -----------------------------------------------------------------------
# 上下文压缩
# -----------------------------------------------------------------------

# 压缩要把输入压回到的 token 预算。
#
# DeepSeek V4 Flash 的上下文窗口是 1,000,000 token，
# 但输入和生成共用这一个信封，而模型最多能输出 384,000 token。压回 480,000 就给一次
# 满长度生成留出了余量（480K + 384K = 864K），而不是让一段长历史把回复的空间挤掉。
# 用绝对值而不是窗口比例：这样触发点固定在测试能够到的地方，也不会随计价表变动而漂移。
COMPACTION_TARGET_TOKENS = env.int("COMPACTION_TARGET_TOKENS", 480_000, validate=Range(min=1))

# 单条消息 part 的 token 上限，超过就截断。跑飞的生成表现为一个超大 part 而不是总量
# 偏大，所以任何基于总量的策略都碰不到它；把超限的部分截掉才能保证下一次请求还发得出去。
COMPACTION_MAX_PART_TOKENS = env.int("COMPACTION_MAX_PART_TOKENS", 50_000, validate=Range(min=1))

# 摘要层原样保留的对话尾部长度。它同时也是摘要层的下限：短于这个长度的历史会被原样返回，
# 因为没有足够旧的内容值得总结。
COMPACTION_KEEP_MESSAGES = env.int("COMPACTION_KEEP_MESSAGES", 20, validate=Range(min=0))

# 清空工具结果时，最近多少组「工具调用 / 工具结果」保持完整。刚发生的工具结果往往正是模型
# 下一步要用的，清掉它们省下的 token 换不回这个代价。
COMPACTION_KEEP_TOOL_RESULT_PAIRS = env.int("COMPACTION_KEEP_TOOL_RESULT_PAIRS", 3, validate=Range(min=0))

# 最近多少轮用户消息里的图片会以字节发给模型。更早的图片只留一行说明（含它在工作区里的路径）：
# 一张图要占上千 token，整段历史的图片每次请求都重发一遍，花销随对话长度线性增长，而模型通常只需要
# 看最近的图。设为 0 则一张都不发。
ATTACHMENT_IMAGE_TURNS = env.int("ATTACHMENT_IMAGE_TURNS", 2, validate=Range(min=0))

# -----------------------------------------------------------------------
# 状态回写（复制到控制面）
# -----------------------------------------------------------------------

# 控制面的会话级状态写入地址，例如
# http://api/api/internal/conversations/<uuid>/state/。
#
# 留空即关闭回写：此时 Runtime 完全独立，状态只存在于 STATE_DIR，也就是本地开发和单测的形态。
# 地址由控制面在拉起 Runtime 时给出，且已经带上会话路径，所以 Runtime 自己不需要知道
# 「会话」是什么，也不需要在启动时就知道自己的 conversation_id。
CONTROL_PLANE_URL = env.str("CONTROL_PLANE_URL", None)

# 访问上述地址用的 Bearer token，由控制面签发。配了 URL 就必须配它。
CONTROL_PLANE_TOKEN = env.str("CONTROL_PLANE_TOKEN", None)

# 单次状态写入调用的超时秒数。给得比较宽松是因为一份 context 文档可能有好几 MB，但必须有限：
# 一轮 run 结束时的 flush 会等它。
CONTROL_PLANE_TIMEOUT_SECONDS = env.float("CONTROL_PLANE_TIMEOUT_SECONDS", 30.0, validate=Range(min=0))

# 每次推送最多带多少条日志记录。
PUSH_BATCH_SIZE = env.int("PUSH_BATCH_SIZE", 50, validate=Range(min=1))

# 一次推送失败后等多久重试，避免控制面挂掉时空转。
PUSH_RETRY_BACKOFF_SECONDS = env.float("PUSH_RETRY_BACKOFF_SECONDS", 2.0, validate=Range(min=0))

# 一轮 run 结束时等待推送追平的秒数。超时不会让这一轮失败——数据还在本地文件里、后台任务会继续
# 重试——但 /health 的复制游标会显示落后。
PUSH_FLUSH_TIMEOUT_SECONDS = env.float("PUSH_FLUSH_TIMEOUT_SECONDS", 30.0, validate=Range(min=0))

if CONTROL_PLANE_URL and not CONTROL_PLANE_TOKEN:
    raise EnvError(f"{ENV_PREFIX}CONTROL_PLANE_TOKEN must be set whenever {ENV_PREFIX}CONTROL_PLANE_URL is")

# -----------------------------------------------------------------------
# Workspace 工作区持久化（基于 Git）
# -----------------------------------------------------------------------

# Project 私有仓库的 HTTP clone 地址，由控制面在拉起 Runtime 时注入，且必须是**沙箱能解析的**
# 地址：控制面自己用的 `localhost` 拿到这里只会打到沙箱自己。
#
# 留空即关闭 Git 持久化：此时 workspace 只存在于本地磁盘，也就是单测与本地开发的形态。
GIT_REMOTE_URL = env.str("GIT_REMOTE_URL", "")

# 仓库范围的读写 token，作为 HTTP Basic 的密码。长期有效、不随 Runtime 代次轮换，因此它
# 只在受控的 git 子进程环境里出现，不进命令行、不写进 .git/config、不进提交内容。
GIT_TOKEN = env.str("GIT_TOKEN", "")

# Basic 认证的用户名，对 Forgejo 是签发 token 的那个服务账号。
GIT_USERNAME = env.str("GIT_USERNAME", "")

# 唯一的工作分支。推送与恢复都只认它。
GIT_BRANCH = env.str("GIT_BRANCH", "main")

# 提交身份。是机器人而不是终端用户：提交发生在 Agent 里，而蓝鲸用户未必有 Git 能接受的邮箱。
# Git 在缺少这两项时直接拒绝提交，所以它们有缺省值而不是留空。
GIT_AUTHOR_NAME = env.str("GIT_AUTHOR_NAME", "App-Spark")
GIT_AUTHOR_EMAIL = env.str("GIT_AUTHOR_EMAIL", "app-spark@localhost.invalid")

# 单条 git 命令的超时秒数。必须有限：本地提交发生在 run 收尾屏障里，一条挂住的命令等于挂住
# 这一轮对话。给到 120 秒是因为首次 clone 要走网络。
GIT_COMMAND_TIMEOUT_SECONDS = env.float("GIT_COMMAND_TIMEOUT_SECONDS", 120.0, validate=Range(min=0))

# 文件策略的硬性体积上限，超限时提交明确失败并报出是哪些路径。见 ``git/policy.py``。
GIT_MAX_FILE_BYTES = env.int("GIT_MAX_FILE_BYTES", 10 * 1024 * 1024, validate=Range(min=1))
GIT_MAX_TOTAL_BYTES = env.int("GIT_MAX_TOTAL_BYTES", 200 * 1024 * 1024, validate=Range(min=1))

# push 失败后重试的间隔秒数。网络分区可能持续很久，退避太短只是把失败刷进日志。
GIT_PUSH_RETRY_BACKOFF_SECONDS = env.float("GIT_PUSH_RETRY_BACKOFF_SECONDS", 5.0, validate=Range(min=0))

# 开始下一轮前，等待上一轮文件推送到远端的时间上限。这是逃生口的那个「有界」：网络断了时
# push 可能永远落不了地，无限等待等于把用户锁在自己的会话外面。超时后接口返回 409，客户端
# 可以带 ``?allow_unsaved=true`` 明确选择继续。
GIT_SAVE_WAIT_TIMEOUT_SECONDS = env.float("GIT_SAVE_WAIT_TIMEOUT_SECONDS", 10.0, validate=Range(min=0))

# 这个 Runtime 属于哪个 Project，仅用于写进 commit trailer 便于追溯。留空不影响保存。
PROJECT_ID = env.str("PROJECT_ID", "")

if GIT_REMOTE_URL and not GIT_TOKEN:
    raise EnvError(f"{ENV_PREFIX}GIT_TOKEN must be set whenever {ENV_PREFIX}GIT_REMOTE_URL is")

# -----------------------------------------------------------------------
# HTTP 接口
# -----------------------------------------------------------------------

# 两条日志游标接口 limit 参数的默认值和上限。
DEFAULT_DRAIN_LIMIT = env.int("DEFAULT_DRAIN_LIMIT", 200, validate=Range(min=1))
MAX_DRAIN_LIMIT = env.int("MAX_DRAIN_LIMIT", 1_000, validate=Range(min=1))

if DEFAULT_DRAIN_LIMIT > MAX_DRAIN_LIMIT:
    raise EnvError(
        f"{ENV_PREFIX}DEFAULT_DRAIN_LIMIT ({DEFAULT_DRAIN_LIMIT}) must not be greater than "
        f"{ENV_PREFIX}MAX_DRAIN_LIMIT ({MAX_DRAIN_LIMIT})"
    )


def _stripped(value: str | None) -> str | None:
    """空白和未注入都当成没有。"""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class ModelMode(StrEnum):
    """model_mode 的四种结果。fake / direct / gateway 才算就绪，unready 让 /runs 返回 503。"""

    FAKE = "fake"
    DIRECT = "direct"
    GATEWAY = "gateway"
    UNREADY = "unready"


def gateway_access_token() -> str | None:
    """bkaidev 出站使用的用户态 access_token。只认 BK_AIDEV_ACCESS_TOKEN。"""
    return _stripped(BK_AIDEV_ACCESS_TOKEN)


def _has_gateway_intent() -> bool:
    """网关三项里只要有一项非空，就表示要走 bkaidev，而不是官网直连。"""
    return gateway_access_token() is not None or bool(MODEL_BASE_URL.strip()) or bool(resolved_model_id())


def uses_direct_provider() -> bool:
    """只注入了 MODEL_API_KEY、没有任何网关项时，才走官网 provider。"""
    return not _has_gateway_intent() and _stripped(MODEL_API_KEY) is not None


def _gateway_ready() -> bool:
    """网关三件套齐全。"""
    return gateway_access_token() is not None and bool(MODEL_BASE_URL.strip()) and bool(resolved_model_id())


def model_mode() -> ModelMode:
    """当前生效的模型配置：fake、direct、gateway，或 unready。"""

    # fake 不看凭据。它存在就是为了不发起网络请求。
    if MODEL.startswith("fake:"):
        return ModelMode.FAKE

    # 网关优先于直连：两者同时配齐时走 bkaidev，MODEL_API_KEY 不参与鉴权。
    if _gateway_ready():
        return ModelMode.GATEWAY

    # 任一网关项已出现就不降级成直连，缺项保持未就绪，避免把钥匙发到公网。
    if uses_direct_provider():
        return ModelMode.DIRECT

    return ModelMode.UNREADY


def resolved_model_id() -> str:
    """去掉首尾空白后的 MODEL_ID。"""
    return MODEL_ID.strip()


def openai_capability_profile() -> ModelProfile:
    """网关模型统一使用的完整能力档，与模型 ID 无关。"""
    return _GATEWAY_PROFILE


def is_model_ready() -> bool:
    """fake、只配 MODEL_API_KEY 的直连、或齐全的网关三件套，三者之一。"""
    return model_mode() != ModelMode.UNREADY


def is_git_configured() -> bool:
    """是否给了远端仓库地址和凭据。为假时 workspace 只存在于本地磁盘。"""
    return bool(GIT_REMOTE_URL and GIT_TOKEN)


def _tokens_match(expected: str, actual: str) -> bool:
    """恒定时间比较；期望值为空时永不匹配。

    先拒绝长度不一致，避免 compare_digest 把 401 变成 500。
    """
    if not expected or not actual or len(expected) != len(actual):
        return False
    return hmac.compare_digest(expected, actual)


def matches_runtime_token(token: str) -> bool:
    """token 是否等于 APP_SPARK_AGENT_RUNTIME_TOKEN。"""
    return _tokens_match(RUNTIME_TOKEN, token)


def matches_bearer(authorization: str | None) -> bool:
    """Authorization 是否为 Bearer <APP_SPARK_AGENT_RUNTIME_TOKEN>。"""
    if not authorization:
        return False
    scheme, _, credential = authorization.partition(" ")
    if scheme.lower() != "bearer" or not credential:
        return False
    return matches_runtime_token(credential.strip())

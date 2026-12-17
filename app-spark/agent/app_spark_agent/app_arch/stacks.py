# TencentBlueKing is pleased to support the open source community by making
# 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
# Copyright (C) Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except
# in compliance with the License. You may obtain a copy of the License at
#
#     http://opensource.org/licenses/MIT
#
# Unless required by applicable law or agreed to in writing, software distributed under
# the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
# either express or implied. See the License for the specific language governing permissions and
# limitations under the License.
#
# We undertake not to change the open source license (MIT license) applicable
# to the current version of the project delivered to anyone in the future.

"""Application stack registry and workspace stack detection."""

import re
import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, cast


class AppStack(StrEnum):
    """Supported application framework stacks."""

    DJANGO = "django"
    # Legacy stack. New workspaces are Django; detection still has to recognize old FastAPI ones.
    FASTAPI = "fastapi"


DEFAULT_APP_STACK = AppStack.DJANGO

# Split PEP 508 dependency strings such as "django>=6.0.8,<6.1", "uvicorn[standard]==0.54.0", or "pkg@url".
_DEP_NAME_SPLIT = re.compile(r"[\s<>=!~;\[@(]")


@dataclass(frozen=True)
class StackSpec:
    """Framework-specific contract shared by launch, deployment, and system instructions."""

    stack: AppStack
    import_path: str
    server_module: str
    server_options: tuple[str, ...]
    pre_start_args: tuple[str, ...] | None
    instructions: str

    def build_server_args(self, *, host: str, port: int) -> tuple[str, ...]:
        """Return the interpreter arguments that start this stack's server."""

        # gunicorn takes --bind. uvicorn takes --host and --port. Any other module has no
        # agreed flags, so fail here instead of emitting a uvicorn command line.
        if self.server_module == "gunicorn":
            return (
                "-m",
                "gunicorn",
                self.import_path,
                "--bind",
                f"{host}:{port}",
                *self.server_options,
            )

        if self.server_module == "uvicorn":
            return (
                "-m",
                "uvicorn",
                self.import_path,
                "--host",
                host,
                "--port",
                str(port),
                *self.server_options,
            )

        raise ValueError(f"unsupported server module {self.server_module!r}")


DJANGO_INSTRUCTIONS = """
### App Framework

- ALWAYS write the user-facing application as a Django app;
- Keep the WSGI entry point at `config/wsgi.py` exporting `application`, that is the import path
  `config.wsgi:application`. The launcher starts that import path with Gunicorn and no other, so
  changing the settings module or WSGI entry breaks both preview and deployment;
- Write standard synchronous Django views (`def`), NOT `async def`; Gunicorn runs this app over
  WSGI where synchronous Django views, ORM queries, forms and templates are the first-class path;
- NEVER listen on a port yourself, and NEVER hard-code one. The launcher decides the port and
  passes it to the server on the command line, so the application has no say in it;
- BlueKing authentication is already wired (`config/auth.py`): use `request.user` directly, and do
  NOT build custom login/register pages or alter the auth setup. Beyond that, do NOT align with
  the BlueKing or PaaS application framework — a plain Django web app is enough.

### Project Layout

- `init_project` creates `manage.py` and the `config/` package (`auth.py`, `settings.py`,
  `urls.py`, `wsgi.py`). Keep `config/settings.py`'s platform defaults (`ALLOWED_HOSTS`, WhiteNoise
  static settings, proxy SSL header, BlueKing auth, signed-cookie sessions, env-driven MySQL, and
  omitted `XFrameOptionsMiddleware`) intact so sandbox preview and PaaS deployment continue to work;
- Read further settings from the process environment through the `env` object in
  `config/settings.py` (`env.str`, `env.bool`, `env.list`). Do not replace it with `os.environ`;
- Put domain models, views, forms, and URLs into one or more Django apps (created with
  `uv run python manage.py startapp <app_name>` or hand-written) and register them in
  `INSTALLED_APPS` and `config/urls.py`;
- A new project has NO database until MySQL is enabled. When the user needs data that must survive
  across requests or restarts, call `enable_mysql` FIRST, then define models and create migrations.
  Do NOT call `enable_mysql` for apps that only keep data in memory, files, or cookies;
- After `enable_mysql`, and after adding or modifying models, ALWAYS create migrations with
  `uv run python manage.py makemigrations --noinput` and apply them with
  `uv run python manage.py migrate --noinput`. Commit the migration files in `migrations/`; the
  launcher also runs `manage.py migrate --noinput` before starting when MySQL is enabled;
- Maintain schema ONLY through Django models and migrations. NEVER write raw DDL (CREATE/ALTER
  TABLE) by hand. New fields MUST be nullable or carry a default so
  `makemigrations --noinput` can run unattended;
- Access the database through Django ORM only. NEVER import a MySQL driver directly or hard-code
  connection settings — `config/settings.py` reads `MYSQL_*` / `GCS_MYSQL_*` from the environment;
- NEVER query the database at module import time or inside `AppConfig.ready()` (put seed data in
  Django data migrations instead): PaaS buildpack runs `manage.py collectstatic` before migrations;
- Keep HTML, CSS and JavaScript in their own files: templates under `templates/` (or app
  `templates/`), static assets under `static/`. Avoid embedding large blocks of HTML, CSS, or
  JavaScript in Python string literals.

### Frontend

- Choose ONE rendering style yourself per app (do NOT ask the user to choose between them):
  server-rendered Django templates, or an HTML page under `templates/` with static JS in
  `static/` that calls Django JSON endpoints under `/api/` with `fetch` and `JsonResponse`;
- Display the signed-in user's name visibly in the UI by default (e.g. in the top-right corner of
  the page header or top bar) using `{{ user.display_name|default:user.username }}` (Django's auth
  context processor is enabled), unless the user explicitly asks to omit it;
- For non-GET `fetch` requests against Django endpoints, send the CSRF token from the
  `csrftoken` cookie in `X-CSRFToken` (or render `{% csrf_token %}` in HTML forms);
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
  `init_project` creates them with the locked versions the launcher installs offline, together
  with the starter Django layout (`manage.py` and `config/`);
- A new project starts with exactly: django, django-environ, gunicorn, httpx2, pymysql,
  whitenoise, bkpaas-auth;
- Prefer the standard library and the packages above. Add a package with `uv add <package>` when
  the user asks for it or the task genuinely needs it, and remove one with `uv remove`;
- NEVER use pip or add a `requirements.txt`, NEVER edit `uv.lock` by hand, and NEVER touch
  `.venv`;
- NEVER remove gunicorn or change its pinned version. The launcher starts the application with it;
- Run Python and Django commands through `uv run`, for example
  `uv run python manage.py check` or `uv run python manage.py makemigrations --noinput`, so that they use
  the project's environment rather than yours.
""".strip()

FASTAPI_INSTRUCTIONS = """
### App Framework

- This existing workspace uses FastAPI. Keep developing it as a FastAPI app rather than migrating
  it to another framework unless the user explicitly asks;
- ALWAYS export the app from `main.py` as `app`, that is the import path `main:app`. The launcher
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
  `static/`. Avoid embedding large blocks of HTML, CSS, or JavaScript in Python string literals.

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

- The project's dependencies live in `pyproject.toml` and `uv.lock` at the workspace root;
- Prefer the standard library and existing project packages. Add a package with `uv add <package>`
  when the user asks for it or the task genuinely needs it, and remove one with `uv remove`;
- NEVER use pip or add a `requirements.txt`, NEVER edit `uv.lock` by hand, and NEVER touch
  `.venv`;
- NEVER remove uvicorn or change its pinned version. The launcher starts the application with it;
- Run Python through `uv run`, for example `uv run python -c "import fastapi"`, so that it uses
  the project's environment rather than yours.
""".strip()

_STACK_SPECS: dict[AppStack, StackSpec] = {
    AppStack.DJANGO: StackSpec(
        stack=AppStack.DJANGO,
        import_path="config.wsgi:application",
        server_module="gunicorn",
        # Leave worker count to gunicorn / WEB_CONCURRENCY. MySQL (when enabled) tolerates
        # concurrent writers; apps without a database have nothing to serialize either.
        server_options=("--access-logfile", "-", "--error-logfile", "-"),
        # Preview migrate only when the workspace has marked MySQL enabled; see AppSupervisor.
        pre_start_args=("manage.py", "migrate", "--noinput"),
        instructions=DJANGO_INSTRUCTIONS,
    ),
    AppStack.FASTAPI: StackSpec(
        stack=AppStack.FASTAPI,
        import_path="main:app",
        server_module="uvicorn",
        server_options=(),
        pre_start_args=None,
        instructions=FASTAPI_INSTRUCTIONS,
    ),
}


def get_stack_spec(stack: AppStack) -> StackSpec:
    """Return the StackSpec registered for stack."""
    return _STACK_SPECS[stack]


class WorkspaceStackDetector:
    """Decide which application stack one workspace uses."""

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    def resolve(self) -> AppStack:
        """Determine which application stack this workspace belongs to."""

        data = self._load_pyproject()

        # Explicit [tool.app-spark] marker written by init_project always wins.
        declared = self._read_declared_template(data)
        if declared is not None:
            return declared

        # Legacy workspaces predate [tool.app-spark]; infer from dependencies first.
        deps = self._read_dependency_names(data)
        has_django = "django" in deps
        has_fastapi = "fastapi" in deps

        # If both frameworks appear without an explicit marker, use manage.py as the tie-breaker so
        # adding django to a legacy FastAPI project without a Django skeleton does not flip its stack.
        if has_django and has_fastapi:
            return AppStack.DJANGO if (self._workspace / "manage.py").is_file() else AppStack.FASTAPI

        if has_django:
            return AppStack.DJANGO

        if has_fastapi:
            return AppStack.FASTAPI

        # Fallback when pyproject.toml is absent, malformed, or names neither framework.
        if (self._workspace / "manage.py").is_file():
            return AppStack.DJANGO

        if (self._workspace / "main.py").is_file():
            return AppStack.FASTAPI

        return DEFAULT_APP_STACK

    def _load_pyproject(self) -> dict[str, Any]:
        """Read this workspace's pyproject.toml, or an empty mapping when it is absent or invalid."""

        pyproject_path = self._workspace / "pyproject.toml"
        if not pyproject_path.is_file():
            return {}

        # Malformed TOML must not crash stack detection; callers fall back to file markers or let
        # uv sync surface the exact syntax error to the model.
        try:
            return tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        except OSError, UnicodeDecodeError, tomllib.TOMLDecodeError:
            return {}

    def _read_declared_template(self, data: dict[str, Any]) -> AppStack | None:
        """Read the explicit [tool.app-spark].template marker when present and valid."""

        tool = self._as_str_dict(data.get("tool"))
        if tool is None:
            return None

        app_spark = self._as_str_dict(tool.get("app-spark"))
        if app_spark is None:
            return None

        raw_template = app_spark.get("template")
        if not isinstance(raw_template, str):
            return None

        try:
            return AppStack(raw_template.strip().lower())
        except ValueError:
            return None

    def _read_dependency_names(self, data: dict[str, Any]) -> set[str]:
        """Extract normalized lowercase package names from project.dependencies."""

        project = self._as_str_dict(data.get("project"))
        if project is None:
            return set()

        dependencies = project.get("dependencies")
        if not isinstance(dependencies, list):
            return set()

        return {
            _DEP_NAME_SPLIT.split(dep.strip(), maxsplit=1)[0].lower()
            for dep in cast(list[Any], dependencies)
            if isinstance(dep, str) and dep.strip()
        }

    @staticmethod
    def _as_str_dict(value: Any) -> dict[str, Any] | None:
        """Narrow a parsed TOML table to dict[str, Any] for strict type checking."""

        if not isinstance(value, dict):
            return None

        return cast(dict[str, Any], value)


def resolve_workspace_stack(workspace: Path) -> AppStack:
    """Determine which application stack workspace belongs to."""

    return WorkspaceStackDetector(workspace).resolve()

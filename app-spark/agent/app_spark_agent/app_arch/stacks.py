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
    FASTAPI = "fastapi"


DEFAULT_APP_STACK = AppStack.DJANGO

# Split PEP 508 dependency strings such as "django>=6.0.8,<6.1" or "uvicorn[standard]==0.54.0".
_DEP_NAME_SPLIT = re.compile(r"[\s<>=!~;\[]")


@dataclass(frozen=True)
class StackSpec:
    """Framework-specific contract shared by launch, deployment, and system instructions."""

    stack: AppStack
    server_module: str
    import_path: str
    pre_start_args: tuple[str, ...] | None
    instructions: str


DJANGO_INSTRUCTIONS = """
### App Framework

- ALWAYS write the user-facing application as a Django app;
- Keep the WSGI entry point at `config/wsgi.py` exporting `application`, that is the import path
  `config.wsgi:application`. The launcher starts that import path with Gunicorn and no other, so
  changing the settings module or WSGI entry breaks both preview and deployment;
- Write standard synchronous Django views (`def`), NOT `async def`, unless the user explicitly
  asks for async or streaming behavior;
- NEVER listen on a port yourself, and NEVER hard-code one. The launcher decides the port and
  passes it to the server on the command line, so the application has no say in it;
- Do NOT align this application with the BlueKing or PaaS application framework in this
  period. A plain Django web app is enough.

### Project Layout

- `init_project` creates `manage.py` and the `config/` package (`settings.py`, `urls.py`,
  `wsgi.py`). Keep `config/settings.py`'s platform defaults (`ALLOWED_HOSTS`, WhiteNoise static
  settings, proxy SSL header, and omitted `XFrameOptionsMiddleware`) intact so sandbox preview
  and PaaS deployment continue to work;
- Put domain models, views, forms, and URLs into one or more Django apps (created with
  `uv run python manage.py startapp <app_name>` or hand-written) and register them in
  `INSTALLED_APPS` and `config/urls.py`;
- After adding or modifying models, ALWAYS create migrations with
  `uv run python manage.py makemigrations` and apply them with
  `uv run python manage.py migrate`. Commit the migration files in `migrations/`; the launcher
  also runs `manage.py migrate --noinput` before starting so cold-restored sandboxes have tables;
- Access the database through Django ORM and migrations, NEVER import `sqlite3` directly, open
  `db.sqlite3` as a file, or rely on SQLite-only SQL syntax, so the app stays compatible when
  switched to MySQL in production;
- Keep HTML, CSS and JavaScript in their own files: templates under `templates/` (or app
  `templates/`), static assets under `static/`. Avoid embedding large blocks of HTML, CSS, or
  JavaScript in Python string literals.

### Frontend

- Choose ONE rendering style yourself per app (do NOT ask the user to choose between them):
  server-rendered Django templates, or an HTML page under `templates/` with static JS in
  `static/` that calls Django JSON endpoints under `/api/` with `fetch` and `JsonResponse`;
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
- A new project starts with exactly: django, gunicorn, httpx2, whitenoise;
- Prefer the standard library and the packages above. Add a package with `uv add <package>` when
  the user asks for it or the task genuinely needs it, and remove one with `uv remove`;
- NEVER use pip or add a `requirements.txt`, NEVER edit `uv.lock` by hand, and NEVER touch
  `.venv`;
- NEVER remove gunicorn or change its pinned version. The launcher starts the application with it;
- Run Python and Django commands through `uv run`, for example
  `uv run python manage.py check` or `uv run python manage.py makemigrations`, so that they use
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
        server_module="gunicorn",
        import_path="config.wsgi:application",
        pre_start_args=("manage.py", "migrate", "--noinput"),
        instructions=DJANGO_INSTRUCTIONS,
    ),
    AppStack.FASTAPI: StackSpec(
        stack=AppStack.FASTAPI,
        server_module="uvicorn",
        import_path="main:app",
        pre_start_args=None,
        instructions=FASTAPI_INSTRUCTIONS,
    ),
}


def get_stack_spec(stack: AppStack) -> StackSpec:
    """Return the StackSpec registered for stack."""
    return _STACK_SPECS[stack]


def resolve_workspace_stack(workspace: Path) -> AppStack:
    """Determine which application stack workspace belongs to."""

    pyproject_path = workspace / "pyproject.toml"

    # Empty workspace: a brand-new project always uses the current default stack.
    if not pyproject_path.is_file():
        return DEFAULT_APP_STACK

    declared = _read_stack_from_pyproject(pyproject_path)
    if declared is not None:
        return declared

    # Fallback when pyproject.toml has neither an explicit marker nor recognized dependencies.
    if (workspace / "manage.py").is_file():
        return AppStack.DJANGO

    if (workspace / "main.py").is_file():
        return AppStack.FASTAPI

    return DEFAULT_APP_STACK


def _read_stack_from_pyproject(pyproject_path: Path) -> AppStack | None:
    """Read the explicit template marker or infer the stack from declared dependencies."""

    # Malformed TOML must not crash stack detection; callers fall back to file markers or let
    # uv sync surface the exact syntax error to the model.
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, tomllib.TOMLDecodeError:
        return None

    # Explicit marker written by init_project wins over dependency heuristics so adding an
    # auxiliary package later never flips a project's stack.
    tool = _as_str_dict(data.get("tool"))
    if tool is not None:
        app_spark = _as_str_dict(tool.get("app-spark"))
        if app_spark is not None:
            raw_template = app_spark.get("template")
            if isinstance(raw_template, str):
                try:
                    return AppStack(raw_template.strip().lower())
                except ValueError:
                    pass

    # Legacy FastAPI workspaces predate [tool.app-spark]; infer from project.dependencies.
    project = _as_str_dict(data.get("project"))
    if project is None:
        return None

    dependencies = project.get("dependencies")
    if not isinstance(dependencies, list):
        return None

    names = {
        _DEP_NAME_SPLIT.split(dep.strip(), maxsplit=1)[0].lower()
        for dep in cast(list[Any], dependencies)
        if isinstance(dep, str) and dep.strip()
    }
    if "django" in names:
        return AppStack.DJANGO

    if "fastapi" in names:
        return AppStack.FASTAPI

    return None


def _as_str_dict(value: Any) -> dict[str, Any] | None:
    """Narrow a parsed TOML table to dict[str, Any] for strict type checking."""
    if not isinstance(value, dict):
        return None

    return cast(dict[str, Any], value)

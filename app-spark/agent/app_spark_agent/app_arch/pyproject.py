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

"""Read and edit a workspace's pyproject.toml for one architecture operation."""

from __future__ import annotations

import re
import tomllib
from functools import cached_property
from pathlib import Path
from typing import Any, cast

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import Array, Table

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.stacks import DEFAULT_APP_STACK, AppStack
from app_spark_agent.utils import write_atomic

PYPROJECT_FILENAME = "pyproject.toml"

# Split PEP 508 dependency strings such as "django>=6.0.8,<6.1", "uvicorn[standard]==0.54.0", or "pkg@url".
_DEP_NAME_SPLIT = re.compile(r"[\s<>=!~;\[@(]")


class WorkspacePyproject:
    """Share a single document across stack detection, add-on configuration and deployment hooks.

    Create a fresh instance for each operation so subsequent Shell edits are visible.
    Optional metadata reads tolerate a missing or broken file. Editing requires valid TOML.
    """

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.path = workspace / PYPROJECT_FILENAME
        self._changed = False
        self._saved = False

    def exists(self) -> bool:
        """Return whether the workspace has a pyproject.toml file."""
        return self.path.is_file()

    @cached_property
    def _original(self) -> bytes:
        if not self.exists():
            raise FileNotFoundError(self.path)
        return self.path.read_bytes()

    @cached_property
    def _document(self) -> tomlkit.TOMLDocument:
        try:
            return tomlkit.parse(self._original.decode("utf-8"))
        except (TOMLKitError, UnicodeDecodeError) as exc:
            raise ValueError(f"pyproject.toml is not valid TOML: {exc}") from exc

    def _get(self, *keys: str) -> object:
        """Look up optional metadata without preventing legacy workspace detection."""
        try:
            value: Any = self._document
            for key in keys:
                value = value[key]
        except OSError, ValueError, KeyError, TypeError:
            return None
        return value

    @property
    def text(self) -> str:
        """Render the document with its comments and formatting intact."""
        return self._document.as_string()

    @property
    def name(self) -> str:
        """Return the required project name when rendering a project template."""
        try:
            name = self._document["project"]["name"]
        except KeyError, TypeError:
            name = None
        if not isinstance(name, str) or not name.strip():
            raise ValueError("pyproject.toml must declare a project name")
        return name

    @name.setter
    def name(self, value: str) -> None:
        if self.name != value:
            self._document["project"]["name"] = value
            self._changed = True

    @property
    def template(self) -> str | None:
        """Return the declared AppSpark template name, normalized for stack detection."""
        value = self._get("tool", "app-spark", "template")
        return value.strip().lower() if isinstance(value, str) else None

    @property
    def stack(self) -> AppStack:
        """Prefer the declared template. Early FastAPI templates only declared the dependency."""
        template = self.template
        if template and template in AppStack:
            return AppStack(template)
        if "fastapi" in self.dependency_names:
            return AppStack.FASTAPI
        return DEFAULT_APP_STACK

    @property
    def dependency_names(self) -> frozenset[str]:
        """Return lower-case package names from project.dependencies."""
        return frozenset(_DEP_NAME_SPLIT.split(dep, maxsplit=1)[0] for dep in self._strings("project", "dependencies"))

    @property
    def addons(self) -> frozenset[str]:
        """Return the add-on kinds declared by this version."""
        return self._strings("tool", "app-spark", "addons")

    def _strings(self, *keys: str) -> frozenset[str]:
        raw = self._get(*keys)
        if not isinstance(raw, list):
            return frozenset()
        return frozenset(
            item.strip().lower() for item in cast(list[Any], raw) if isinstance(item, str) and item.strip()
        )

    def add_addon(self, kind: AddonKind) -> bool:
        """Declare kind in memory. Return whether the declaration changed."""
        addons = _ensure_addons_array(self._document)
        if any(item.strip().lower() == kind for item in addons):
            return False

        addons.append(kind.value)
        self._changed = True
        return True

    def save(self) -> None:
        """Validate pending edits with the standard TOML parser and replace the file atomically."""
        if not self._changed:
            return
        updated = self.text
        try:
            tomllib.loads(updated)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"refusing to write invalid pyproject.toml: {exc}") from exc
        write_atomic(self.path, updated.encode("utf-8"))
        self._changed = False
        self._saved = True

    def restore(self) -> None:
        """Restore the original bytes if a subsequent deployment hook update fails."""
        if self._saved:
            write_atomic(self.path, self._original)
        if self._saved or self._changed:
            del self._document
        self._saved = False
        self._changed = False


def _ensure_addons_array(document: tomlkit.TOMLDocument) -> list[str]:
    """Create missing add-on tables without changing the project's template."""
    tool = document.setdefault("tool", tomlkit.table(is_super_table=True))
    if not isinstance(tool, Table):
        raise ValueError("[tool] must be a TOML table")  # noqa: TRY004
    app_spark = tool.setdefault("app-spark", tomlkit.table())
    if not isinstance(app_spark, Table):
        raise ValueError("[tool.app-spark] must be a TOML table")  # noqa: TRY004
    addons = app_spark.setdefault("addons", tomlkit.array())
    if not isinstance(addons, Array) or not all(isinstance(item, str) for item in addons.unwrap()):
        raise ValueError("[tool.app-spark].addons must be a TOML array of strings")
    return cast(list[str], addons)

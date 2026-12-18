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
#
"""Check if the system APIs are organized as expected.

The system APIs are the APIs which are called by other systems, they are served under the
`sys/api/` prefix and protected by the permissions of `paasng.infras.sysapi_client`. To make
them easy to be distinguished from the user-facing APIs, they must follow the conventions
below:

1. A view class serves the `sys/api/` urls if and only if its name starts with `Sys` or `AppScoped`.
2. A view class serves the `sys/api/` or `app_scoped/api/` urls if and only if it configures a
   sysapi client permission.
3. A url name starts with `sys.` (or `app_scoped.`) if and only if it serves the `sys/api/`
   (or `app_scoped/api/`) urls.
4. A module must not define both the `Sys` / `AppScoped` and non-system view classes.

Any violation of the conventions above produces an error by the Django system check
framework. Each rule has exactly one error id `perm_insure.E10N`, the last digit `N` is the
serial number of the rule above, e.g. `perm_insure.E103` always means the rule 3 is violated.
The two directions of a rule share the same id, they are told apart by the error message.

For the views that cannot follow the conventions, add them to `SYS_API_CHECKING_EXCLUDED_VIEWS`
in `conf.py` to skip the checking. The deprecated views which are not checked for historical
reasons are the typical cases.
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Iterable

from django.conf import settings
from django.core.checks import Error, register
from django.urls import URLPattern, URLResolver

from .conf import (
    APP_SCOPED_API_URL_PREFIX,
    SYS_API_CHECKING_EXCLUDED_VIEWS,
    SYS_API_URL_PREFIX,
    SYSAPI_ROLE_MODULE,
)

# The mapping from the url prefix to the view class prefix and url name prefix.
URL_PREFIX_MAPPING = {
    SYS_API_URL_PREFIX: ("Sys", "sys."),
    APP_SCOPED_API_URL_PREFIX: ("AppScoped", "app_scoped."),
}


@dataclass(frozen=True)
class UrlEntry:
    """A single url entry resolved from the project's urlconf.

    :param url: The full url pattern, with the leading regex anchors stripped.
    :param name: The url name, it's empty when the route has no name.
    :param callback: The view callback, it's a DRF view function or a Django view function.
    """

    url: str
    name: str | None
    callback: Callable


def iter_url_patterns() -> Iterable[UrlEntry]:
    """Iterate over all url patterns of the project's urlconf."""

    def walk(patterns, prefix: str = ""):
        for item in patterns:
            if isinstance(item, URLPattern):
                yield prefix + item.pattern.regex.pattern, item.name, item.callback
            elif isinstance(item, URLResolver):
                yield from walk(item.url_patterns, prefix + item.pattern.regex.pattern)

    urlconf = __import__(settings.ROOT_URLCONF, {}, {}, [""])
    for url, name, callback in walk(urlconf.urlpatterns):
        # The url patterns are regular expressions, strip the anchors to make it readable.
        yield UrlEntry(url=url.lstrip("^"), name=name, callback=callback)


def is_sys_api_url(url: str) -> bool:
    """Check if the url is served under a system API prefix."""
    return any(url.startswith(prefix) for prefix in URL_PREFIX_MAPPING)


def get_url_group(entry: UrlEntry) -> str | None:
    """Return the url prefix key if the url is a system API url, otherwise None."""
    for prefix in URL_PREFIX_MAPPING:
        if entry.url.startswith(prefix):
            return prefix
    return None


def _split_urls(entries: list[UrlEntry]) -> tuple[list[str], list[str]]:
    """Split the urls into the system API ones and the other ones."""
    sys_urls = [entry.url for entry in entries if is_sys_api_url(entry.url)]
    other_urls = [entry.url for entry in entries if not is_sys_api_url(entry.url)]
    return sys_urls, other_urls


def get_view_class(callback: Callable) -> type | None:
    """Get the view class from a callback, return None if it's not a class based view."""
    return getattr(callback, "cls", None) or getattr(callback, "view_class", None)


def is_sys_view_cls(view_cls: type) -> bool:
    """Check if the view class is marked with a system API naming prefix.

    Valid prefixes are `Sys` and `AppScoped`. Note that a class named "Sysfoo" is not
    considered as a system view, the prefix must be followed by an upper-cased character,
    e.g. "SysFooViewSet" or "AppScopedFooViewSet".
    """
    return get_view_cls_group(view_cls) is not None


def get_view_cls_group(view_cls: type) -> str | None:
    """Return the url prefix key matching the view class name prefix, otherwise None."""
    name = view_cls.__name__
    for prefix, (cls_prefix, _) in URL_PREFIX_MAPPING.items():
        if name.startswith(cls_prefix) and name[len(cls_prefix) : len(cls_prefix) + 1].isupper():
            return prefix
    return None


def is_sysapi_permission(perm_cls: type) -> bool:
    """Check if the permission class is provided by the sysapi client module."""
    return getattr(perm_cls, "__module__", None) == SYSAPI_ROLE_MODULE


def _check_view_naming(view_cls: type, sys_urls: list[str], other_urls: list[str]) -> list[Error]:
    """Rule 1 (E101): the `Sys` / `AppScoped` prefix and the served urls must match each other.

    The `Sys` view serves the `sys/api/` urls and the `AppScoped` view serves the
    `app_scoped/api/` urls.
    """
    errors = []
    view_cls_group = get_view_cls_group(view_cls)
    for url in sys_urls:
        expected_group = next(prefix for prefix in URL_PREFIX_MAPPING if url.startswith(prefix))
        if view_cls_group != expected_group:
            expected_cls_prefix = URL_PREFIX_MAPPING[expected_group][0]
            errors.append(
                Error(
                    msg=(
                        f"The view class {view_cls.__name__} ({view_cls.__module__}) serves the system API url "
                        f"{url!r}, but its name doesn't start with the `{expected_cls_prefix}` prefix."
                    ),
                    hint=(
                        f"Rename the view class to `{expected_cls_prefix}<Name>` so that it can be told apart "
                        "from the user-facing views. If it's a legacy view that cannot be renamed, add it to "
                        "`perm_insure.conf.SYS_API_CHECKING_EXCLUDED_VIEWS` instead."
                    ),
                    id="perm_insure.E101",
                )
            )
            break
    if other_urls and is_sys_view_cls(view_cls):
        errors.append(
            Error(
                msg=(
                    f"The view class {view_cls.__name__} ({view_cls.__module__}) has a system API prefix, "
                    f"but it serves the non system API url {other_urls[0]!r}."
                ),
                hint=(
                    "The `Sys` and `AppScoped` prefixes are reserved for the views which only serve the "
                    "system API urls, split the mixed view or remove the prefix."
                ),
                id="perm_insure.E101",
            )
        )
    return errors


def _check_view_permissions(view_cls: type, sys_urls: list[str], other_urls: list[str]) -> list[Error]:
    """Rule 2 (E102): the sysapi permission and the served urls must match each other."""
    permissions = getattr(view_cls, "permission_classes", None) or []
    has_sysapi_perm = any(is_sysapi_permission(perm) for perm in permissions)

    errors = []
    if sys_urls and not has_sysapi_perm:
        errors.append(
            Error(
                msg=(
                    f"The view class {view_cls.__name__} ({view_cls.__module__}) serves the system API url "
                    f"{sys_urls[0]!r}, but it doesn't configure the sysapi client permission."
                ),
                hint=(
                    "Use `sysapi_client_perm_class()` or `sysapi_client_view_actions_perm()` to declare "
                    "which client action is required by the system API."
                ),
                id="perm_insure.E102",
            )
        )
    elif other_urls and has_sysapi_perm:
        errors.append(
            Error(
                msg=(
                    f"The view class {view_cls.__name__} ({view_cls.__module__}) configures the sysapi client "
                    f"permission, but it serves the non system API url {other_urls[0]!r}."
                ),
                hint=(
                    "The sysapi client permission only applies to the `sys/api/` urls, split the mixed "
                    "view into two view classes."
                ),
                id="perm_insure.E102",
            )
        )
    return errors


def _check_url_naming(entries: list[UrlEntry]) -> list[Error]:
    """Rule 3 (E103): the `sys.` url name prefix and the served urls must match each other."""
    errors = []
    for entry in entries:
        if not entry.name:
            continue
        url_group = get_url_group(entry)
        all_name_prefixes = tuple(name_prefix for _, name_prefix in URL_PREFIX_MAPPING.values())
        named_group = next((prefix for prefix in all_name_prefixes if entry.name.startswith(prefix)), None)
        if url_group is None:
            if named_group is not None:
                errors.append(
                    Error(
                        msg=(
                            f"The non system API url {entry.url!r} is named {entry.name!r}, which starts with "
                            f"the `{named_group}` prefix."
                        ),
                        hint=(f"The `{named_group}` prefix is reserved for the system APIs, rename the url."),
                        id="perm_insure.E103",
                    )
                )
            continue

        expected_name_prefix = URL_PREFIX_MAPPING[url_group][1]
        if named_group != expected_name_prefix:
            errors.append(
                Error(
                    msg=(
                        f"The system API url {entry.url!r} is named {entry.name!r}, which doesn't start "
                        f"with the `{expected_name_prefix}` prefix."
                    ),
                    hint=(f"Rename the url to `{expected_name_prefix}api.<name-mirrors-the-path>`."),
                    id="perm_insure.E103",
                )
            )
    return errors


def _check_module_layout(entries_by_view: dict[type, list[UrlEntry]]) -> list[Error]:
    """Rule 4 (E104): a module must not mix the system API views and the non-system ones."""
    module_views: dict[str, list[type]] = defaultdict(list)
    for view_cls in entries_by_view:
        module_views[view_cls.__module__].append(view_cls)

    errors = []
    for module_name, view_classes in sorted(module_views.items()):
        sys_classes = [cls for cls in view_classes if is_sys_view_cls(cls)]
        other_classes = [cls for cls in view_classes if not is_sys_view_cls(cls)]
        if sys_classes and other_classes:
            errors.append(
                Error(
                    msg=(
                        f"The module {module_name} defines both the system API views "
                        f"{sorted(cls.__name__ for cls in sys_classes)} and the non system API views "
                        f"{sorted(cls.__name__ for cls in other_classes)}."
                    ),
                    hint=(
                        "Move the system API views into a dedicated `sys_api.py` module (or a module whose "
                        "name ends with `_sys_api`), so that the two kinds of views are separated."
                    ),
                    id="perm_insure.E104",
                )
            )
    return errors


@register()
def check_sys_api_view_layout(app_configs, **kwargs) -> list[Error]:
    """Check if the system API views are organized as expected."""
    checked_entries: list[UrlEntry] = []
    # Group the url entries by their view class, the non class-based views are checked by
    # `check_views_perm_configured()` instead, skip them here.
    entries_by_view: dict[type, list[UrlEntry]] = defaultdict(list)
    for entry in iter_url_patterns():
        view_cls = get_view_class(entry.callback)
        if view_cls is not None and view_cls.__name__ in SYS_API_CHECKING_EXCLUDED_VIEWS:
            continue
        checked_entries.append(entry)
        if view_cls is not None:
            entries_by_view[view_cls].append(entry)

    errors = _check_url_naming(checked_entries)
    for view_cls, view_entries in entries_by_view.items():
        sys_urls, other_urls = _split_urls(view_entries)
        errors.extend(_check_view_naming(view_cls, sys_urls, other_urls))
        errors.extend(_check_view_permissions(view_cls, sys_urls, other_urls))

    errors.extend(_check_module_layout(entries_by_view))
    return errors

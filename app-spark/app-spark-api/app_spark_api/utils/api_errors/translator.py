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

"""Reusable MRO-based exception-to-``APIError`` translator.

Kept free of domain imports so ``app_spark_api.utils`` remains a leaf package. The authoritative
domain exception mapping lives in :mod:`app_spark_api.error_mappings`.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import MappingProxyType
from typing import TYPE_CHECKING

import attrs
from blue_krill.web.std_error import APIError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


def _freeze_rules(rules: Mapping[type[Exception], APIError]) -> MappingProxyType[type[Exception], APIError]:
    return MappingProxyType(dict(rules))


@attrs.define
class CapturedError:
    """Outcome populated by :meth:`ErrorTranslator.capture`.

    Check :attr:`failed` after exiting the ``with`` block; when ``True``, :attr:`message` holds a
    user-safe string and :attr:`exc` preserves the original exception for operator logs.
    """

    exc: Exception | None = None
    error: APIError | None = None
    message: str = ""

    @property
    def failed(self) -> bool:
        """Return whether an exception was captured inside the ``with`` block."""
        return self.exc is not None


@attrs.frozen
class ErrorTranslator:
    """Translate domain/infrastructure exceptions into public :class:`APIError` descriptors via MRO.

    Matching walks ``type(exc).__mro__`` from most specific to least specific, so registration
    order never causes a base class to shadow a subclass.

    Example::

        translator = ErrorTranslator({
            AgentBusyError: error_codes.AGENT_BUSY,
            AgentRuntimeError: error_codes.AGENT_UNAVAILABLE,
        })

        # 1. Plain lookup / user-safe message
        api_error = translator.lookup(exc)
        msg = translator.safe_message(exc, fallback="Operation failed.")

        # 2. Context manager that re-raises matched exceptions as APIError
        with translator.translate():
            await do_work()

        # 3. Context manager that captures any Exception into a user-safe outcome
        with translator.capture(fallback="Operation failed.") as captured:
            await do_work()
        if captured.failed:
            logger.error("Work failed", exc_info=captured.exc)
            await record_failure(captured.message)

    :param rules: Mapping from exception class to public :class:`APIError` descriptor.
    """

    _rules: MappingProxyType[type[Exception], APIError] = attrs.field(converter=_freeze_rules)

    @property
    def exception_types(self) -> tuple[type[Exception], ...]:
        """Return every exception class registered in this translator."""
        return tuple(self._rules)

    def extend(self, rules: Mapping[type[Exception], APIError]) -> ErrorTranslator:
        """Return a new immutable translator with ``rules`` added or overriding existing entries.

        :param rules: Additional or overriding ``exception_type -> APIError`` entries.
        :return: A new :class:`ErrorTranslator` instance.
        """
        return ErrorTranslator({**self._rules, **rules})

    def lookup(self, exc: Exception) -> APIError | None:
        """Resolve ``exc`` to its nearest registered :class:`APIError`, or ``None`` if unmatched.

        An existing :class:`APIError` is returned unchanged so a catch-all ``Exception`` rule
        never overwrites an already-translated public error.

        :param exc: Exception instance to resolve.
        :return: Matching :class:`APIError` descriptor/instance, or ``None``.
        """
        if isinstance(exc, APIError):
            return exc
        for base in type(exc).__mro__:
            if base in self._rules:
                return self._rules[base]
        return None

    def safe_message(self, exc: Exception, *, fallback: str) -> str:
        """Return a user-safe message for ``exc``, or ``fallback`` when unmatched.

        :param exc: Exception instance to describe.
        :param fallback: User-safe message returned when ``exc`` matches no rule.
        :return: Public error message without internal exception details.
        """
        error = self.lookup(exc)
        return str(error.message) if error is not None else fallback

    @contextmanager
    def translate(
        self,
        *,
        fallback: APIError | None = None,
        overrides: Mapping[type[Exception], APIError] | None = None,
    ) -> Iterator[None]:
        """Re-raise matched exceptions raised inside the block as :class:`APIError`.

        Works in both synchronous functions and ``async def`` coroutines (a plain ``with`` block
        may wrap ``await`` expressions). Existing :class:`APIError` instances pass through
        unchanged, and ``BaseException`` subclasses (such as ``asyncio.CancelledError``) are never
        intercepted.

        :param fallback: Optional :class:`APIError` raised when an unmatched ``Exception`` occurs;
            when ``None``, unmatched exceptions propagate unchanged.
        :param overrides: Optional per-block rules layered on top of this translator.
        """
        active = self.extend(overrides) if overrides else self
        try:
            yield
        except APIError:
            raise
        except Exception as exc:
            error = active.lookup(exc) or fallback
            if error is None:
                raise
            raise error.format() from exc

    @contextmanager
    def capture(
        self,
        *,
        fallback: str,
        overrides: Mapping[type[Exception], APIError] | None = None,
        passthrough: type[Exception] | tuple[type[Exception], ...] = (),
    ) -> Iterator[CapturedError]:
        """Capture any ``Exception`` raised inside the block into a :class:`CapturedError`.

        ``BaseException`` subclasses (``asyncio.CancelledError``, ``GeneratorExit``, etc.) and
        exceptions matching ``passthrough`` propagate untouched.

        :param fallback: Safe message stored when the caught exception matches no rule.
        :param overrides: Optional per-block rules layered on top of this translator.
        :param passthrough: Exception type(s) that should propagate instead of being captured.
        :yield: :class:`CapturedError` populated if an exception is caught.
        """
        active = self.extend(overrides) if overrides else self
        outcome = CapturedError()
        try:
            yield outcome
        except Exception as exc:
            if passthrough and isinstance(exc, passthrough):
                raise
            error = active.lookup(exc)
            outcome.exc = exc
            outcome.error = error
            outcome.message = str(error.message) if error is not None else fallback

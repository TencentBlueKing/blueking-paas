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

"""Unit tests for :mod:`app_spark_api.utils.api_errors.translator`."""

from __future__ import annotations

import asyncio

import pytest
from blue_krill.web.std_error import APIError

from app_spark_api.utils.api_errors.error_codes import error_codes
from app_spark_api.utils.api_errors.translator import ErrorTranslator


class _BaseDomainError(Exception):
    pass


class _SubDomainError(_BaseDomainError):
    pass


class _LeafDomainError(_SubDomainError):
    pass


class _OtherError(Exception):
    pass


SECRET = "http://secret.internal:9000/token=abc"


def _code_of(error: APIError | None) -> str | None:
    return error.code if error is not None else None


class TestErrorTranslator:
    def test_lookup_uses_mro_nearest_base_regardless_of_registration_order(self):
        # Register base class BEFORE subclass to prove insertion order does not shadow subclasses.
        translator = ErrorTranslator(
            {
                _BaseDomainError: error_codes.AGENT_UNAVAILABLE,
                _SubDomainError: error_codes.AGENT_BUSY,
            }
        )

        assert _code_of(translator.lookup(_LeafDomainError(SECRET))) == error_codes.AGENT_BUSY.code
        assert _code_of(translator.lookup(_BaseDomainError(SECRET))) == error_codes.AGENT_UNAVAILABLE.code
        assert translator.lookup(_OtherError(SECRET)) is None

    def test_lookup_preserves_existing_api_error_even_with_exception_catch_all(self):
        translator = ErrorTranslator({Exception: error_codes.INTERNAL_SERVER_ERROR})
        existing = error_codes.PROJECT_ID_TAKEN.f(project_id="demo")

        assert translator.lookup(existing) is existing

    def test_extend_returns_new_immutable_instance_and_overrides_entries(self):
        base = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})
        extended = base.extend(
            {
                _BaseDomainError: error_codes.CONVERSATION_CLOSED,
                _OtherError: error_codes.BAD_REQUEST,
            }
        )

        assert _code_of(base.lookup(_BaseDomainError())) == error_codes.AGENT_UNAVAILABLE.code
        assert base.lookup(_OtherError()) is None
        assert _code_of(extended.lookup(_BaseDomainError())) == error_codes.CONVERSATION_CLOSED.code
        assert _code_of(extended.lookup(_OtherError())) == error_codes.BAD_REQUEST.code
        assert set(extended.exception_types) == {_BaseDomainError, _OtherError}

    def test_safe_message_uses_public_message_or_fallback_without_leaking_secret(self):
        translator = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})

        matched = translator.safe_message(_LeafDomainError(SECRET), fallback="Fallback.")
        unmatched = translator.safe_message(_OtherError(SECRET), fallback="Fallback.")

        assert matched == str(error_codes.AGENT_UNAVAILABLE.message)
        assert unmatched == "Fallback."
        assert SECRET not in matched
        assert SECRET not in unmatched

    def test_translate_reraises_matched_exception_as_formatted_api_error_with_cause(self):
        translator = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})
        origin = _SubDomainError(SECRET)

        with pytest.raises(APIError) as exc_info, translator.translate():
            raise origin

        assert exc_info.value.code == error_codes.AGENT_UNAVAILABLE.code
        assert exc_info.value.__cause__ is origin
        assert SECRET not in str(exc_info.value.message)

    def test_translate_propagates_unmatched_without_fallback_and_uses_fallback_when_given(self):
        translator = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})

        with pytest.raises(_OtherError), translator.translate():
            raise _OtherError(SECRET)

        with (
            pytest.raises(APIError) as exc_info,
            translator.translate(fallback=error_codes.INTERNAL_SERVER_ERROR),
        ):
            raise _OtherError(SECRET)
        assert exc_info.value.code == error_codes.INTERNAL_SERVER_ERROR.code

    def test_translate_respects_overrides_and_passes_existing_api_error_through(self):
        translator = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})

        with (
            pytest.raises(APIError) as exc_info,
            translator.translate(overrides={_SubDomainError: error_codes.AGENT_BUSY}),
        ):
            raise _LeafDomainError(SECRET)
        assert exc_info.value.code == error_codes.AGENT_BUSY.code

        existing = error_codes.PROJECT_ID_TAKEN.f(project_id="demo")
        with (
            pytest.raises(APIError) as exc_info,
            translator.translate(fallback=error_codes.INTERNAL_SERVER_ERROR),
        ):
            raise existing
        assert exc_info.value is existing

    async def test_translate_works_in_async_and_does_not_catch_cancelled_error(self):
        translator = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})

        async def fail_domain() -> None:
            await asyncio.sleep(0)
            raise _BaseDomainError(SECRET)

        async def fail_cancel() -> None:
            await asyncio.sleep(0)
            raise asyncio.CancelledError

        with pytest.raises(APIError) as exc_info, translator.translate():
            await fail_domain()
        assert exc_info.value.code == error_codes.AGENT_UNAVAILABLE.code

        with (
            pytest.raises(asyncio.CancelledError),
            translator.translate(fallback=error_codes.INTERNAL_SERVER_ERROR),
        ):
            await fail_cancel()

    def test_capture_records_clean_and_failed_outcomes(self):
        translator = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})

        with translator.capture(fallback="Fallback.") as ok:
            pass
        assert ok.failed is False
        assert ok.exc is None
        assert ok.error is None
        assert ok.message == ""

        origin = _LeafDomainError(SECRET)
        with translator.capture(fallback="Fallback.") as matched:
            raise origin
        assert matched.failed is True
        assert matched.exc is origin
        assert _code_of(matched.error) == error_codes.AGENT_UNAVAILABLE.code
        assert matched.message == str(error_codes.AGENT_UNAVAILABLE.message)
        assert SECRET not in matched.message

        other = _OtherError(SECRET)
        with translator.capture(fallback="Fallback.") as unmatched:
            raise other
        assert unmatched.failed is True
        assert unmatched.exc is other
        assert unmatched.error is None
        assert unmatched.message == "Fallback."

    def test_capture_respects_overrides_passthrough_and_base_exceptions(self):
        translator = ErrorTranslator({_BaseDomainError: error_codes.AGENT_UNAVAILABLE})

        with translator.capture(
            fallback="Fallback.",
            overrides={_SubDomainError: error_codes.AGENT_BUSY},
        ) as overridden:
            raise _LeafDomainError(SECRET)
        assert _code_of(overridden.error) == error_codes.AGENT_BUSY.code
        assert overridden.message == str(error_codes.AGENT_BUSY.message)

        with (
            pytest.raises(_OtherError),
            translator.capture(fallback="Fallback.", passthrough=_OtherError),
        ):
            raise _OtherError(SECRET)

        with pytest.raises(asyncio.CancelledError), translator.capture(fallback="Fallback."):
            raise asyncio.CancelledError

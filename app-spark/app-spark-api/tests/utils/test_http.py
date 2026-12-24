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

from __future__ import annotations

from contextlib import aclosing
from typing import TYPE_CHECKING

from app_spark_api.utils.http import ClosingStreamingHttpResponse

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


async def test_closing_streaming_http_response_closes_generator_on_early_exit():
    """ASGIHandler 退出 aclosing(aiter(response)) 时，内层异步生成器的 finally 应立即执行。"""
    closed = False

    async def _gen() -> AsyncGenerator[bytes]:
        nonlocal closed
        try:
            yield b"chunk-1"
            yield b"chunk-2"
        finally:
            closed = True

    response = ClosingStreamingHttpResponse(_gen(), content_type="text/event-stream")

    async with aclosing(aiter(response)) as content:
        assert await anext(content) == b"chunk-1"

    assert closed is True


async def test_closing_streaming_http_response_streams_all_chunks_to_completion():
    closed = False

    async def _gen() -> AsyncGenerator[bytes]:
        nonlocal closed
        try:
            yield b"a"
            yield b"b"
        finally:
            closed = True

    response = ClosingStreamingHttpResponse(_gen(), content_type="text/event-stream")

    async with aclosing(aiter(response)) as content:
        chunks = [chunk async for chunk in content]

    assert chunks == [b"a", b"b"]
    assert closed is True

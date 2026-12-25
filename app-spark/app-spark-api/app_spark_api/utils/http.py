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
from typing import TYPE_CHECKING, Any

from django.http import StreamingHttpResponse

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


class ClosingStreamingHttpResponse(StreamingHttpResponse):
    """在退出流式响应时显式 ``aclose`` 内层异步生成器，避免客户端中途断连时上游资源拖到 GC 才释放。

    Django 的 ``ASGIHandler.send_response`` 只对 ``response.__aiter__()`` 套了 ``aclosing``，而
    ``StreamingHttpResponse.streaming_content``（``awrapper``）与 ``__aiter__`` 对内层迭代器做
    ``async for`` 时均未调用 ``aclose``。本子类直接持有传入的异步生成器并在 ``__aiter__`` 中补齐
    ``aclosing``。

    Example::

        return ClosingStreamingHttpResponse(
            stream_events(),
            content_type="text/event-stream",
        )
    """

    def __init__(self, streaming_content: AsyncGenerator[bytes], **kwargs: Any) -> None:
        self._async_stream = streaming_content
        super().__init__(streaming_content, **kwargs)

    async def __aiter__(self) -> AsyncGenerator[bytes]:
        async with aclosing(self._async_stream) as stream:
            async for part in stream:
                yield self.make_bytes(part)

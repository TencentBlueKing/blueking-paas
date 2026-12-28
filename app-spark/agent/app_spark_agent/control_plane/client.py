"""Speaking the control plane's conversation-scoped HTTP contract.

The Runtime knows nothing about conversations, projects, or tenants on the other side. It is
handed a conversation-scoped base URL and a token. The URL already contains everything
the control plane needs to route requests for that conversation.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, cast

import httpx2

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.state import Channel

# How long a single ingest call may take. Generous because a context document can be several
# megabytes, but finite: a control plane that has stopped answering must not pin the
# replicator's task forever, since a run's end-of-turn flush waits on it.
DEFAULT_TIMEOUT_SECONDS = 30.0

# The path each channel is appended to, relative to the conversation-scoped base URL. Kept as a
# table rather than derived from the enum value, because the wire spelling is the control
# plane's REST convention (`ui-events`) and the channel name is ours (`ui_event`).
_CHANNEL_PATHS = {
    Channel.MESSAGE: "state/messages",
    Channel.UI_EVENT: "state/ui-events",
}

CONTEXT_PATH = "state/context"
CHECKPOINT_PATH = "state/checkpoint"
ATTACHMENTS_PATH = "state/attachments"
ADDONS_PATH = "addons"


@dataclass(frozen=True)
class AttachmentSource:
    """Where one attachment comes from, as the control plane decides.

    :param url: Absolute, or relative to the conversation-scoped base URL.
    :param authenticated: Whether the request carries this Runtime's token.
    """

    url: str
    authenticated: bool


@dataclass(frozen=True)
class AttachmentMeta:
    """What one attachment is, and where it comes from."""

    filename: str
    mime_type: str
    size: int
    source: AttachmentSource


class ControlPlaneError(RuntimeError):
    """A failed control-plane operation with optional structured API details.

    :param message: Local diagnostic context.
    :param status_code: HTTP status when a response was received.
    :param code: Stable control-plane error code, independent of translated text.
    :param detail: Public explanation returned by the control plane.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.detail = detail


class AttachmentTooLargeError(ControlPlaneError):
    """An attachment download was longer than the caller accepts; downloading it again changes nothing."""


class ControlPlaneClient:
    """An HTTP client for one conversation's control-plane endpoints.

    Example::

        client = ControlPlaneClient(
            base_url="http://api/api/internal/conversations/<uuid>/",
            token="...",
        )
        acknowledged = await client.append(Channel.MESSAGE, records)

    :param base_url: Conversation-scoped root shared by state and add-on endpoints.
    :param token: Bearer token minted by the control plane when it started this Runtime.
    :param timeout_seconds: Timeout for a single call.
    :param transport: What to send requests over, defaulting to httpx2's own. This is httpx2's
        designated seam for replacing the network underneath a client; tests use it to drive a
        real control-plane application in-process instead of over a socket.
    """

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        # A trailing slash so `httpx2` resolves the relative channel paths *under* the base
        # rather than replacing its last segment.
        self.base_url = base_url if base_url.endswith("/") else f"{base_url}/"
        self._client = httpx2.AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout_seconds,
            transport=transport,
        )
        # 下载预签名地址用：不带任何凭据。与上面那个一样保持 httpx 默认的不跟随跳转，免得被引去别处。
        self._anonymous_client = httpx2.AsyncClient(timeout=timeout_seconds, transport=transport)

    async def append(self, channel: Channel, records: Sequence[dict[str, Any]]) -> int:
        """Hand one batch of channel entries to the control plane.

        Safe to repeat: entries are identified by their sequence number, so a batch that was
        accepted but whose acknowledgement was lost is ignored the second time round.

        :param channel: Channel the entries belong to.
        :param records: Entries as :meth:`~app_spark_agent.state.log.AppendLog.dump` produced
            them.
        :return: The last sequence number the control plane now holds for this channel, which
            may be ahead of this batch if an earlier retry already landed.
        :raises ControlPlaneError: If the control plane cannot be reached or refused the batch.
        """
        payload = await self._send("POST", _CHANNEL_PATHS[channel], {"records": list(records)})
        return _read_int(payload, "last_seq")

    async def put_context(self, context: dict[str, Any]) -> int:
        """Replace the control plane's copy of the conversation context.

        Not an append: only the newest version means anything, so a version the control plane
        has already moved past is expected to be accepted as a no-op rather than refused.

        :param context: Context document as ``ConversationContext.as_payload`` produced it.
        :return: The context version the control plane now holds.
        :raises ControlPlaneError: If the control plane cannot be reached or refused the write.
        """
        payload = await self._send("PUT", CONTEXT_PATH, context)
        return _read_int(payload, "context_version")

    async def put_checkpoint(self, checkpoint: dict[str, Any]) -> None:
        """Record a restore point: a commit and tag that are both on the Git remote.

        Safe to repeat, and repeated on purpose. A checkpoint whose acknowledgement was lost has
        to be re-reported rather than re-made: the commit is already on the remote, and making
        another would add an identical tree under a new SHA for no reason.

        Once the control plane has taken it, the checkpoint is what a cold start restores the
        workspace from.

        :param checkpoint: ``commit``, ``tag``, ``run_id``, ``context_version`` and ``completed``.
        :raises ControlPlaneError: If the control plane cannot be reached or refused the write.
        """
        await self._send("PUT", CHECKPOINT_PATH, checkpoint)

    async def put_checkpoint_summary(self, commit: str, summary: str | None) -> None:
        """单独回写指定提交的摘要，None 表示本次没有生成可用的说明。"""

        await self._send("PUT", f"{CHECKPOINT_PATH}/summary", {"commit": commit, "summary": summary})

    async def get_attachment(self, attachment_id: str) -> AttachmentMeta:
        """Return what one of the conversation's attachments is and where it comes from.

        :param attachment_id: The attachment's ID, as carried by an app-spark-attachment:// reference.
        :raises ControlPlaneError: If the control plane cannot be reached or refused, with
            status_code set when it answered; 404 means the conversation has no such attachment.
        """
        path = f"{ATTACHMENTS_PATH}/{attachment_id}/"
        try:
            response = await self._client.get(path)
        except httpx2.HTTPError as exc:
            raise ControlPlaneError(f"could not reach the control plane at {path}: {exc}") from exc

        if response.status_code != HTTPStatus.OK:
            raise _response_error(path, response)

        try:
            payload = response.json()
            source = payload["source"]
            return AttachmentMeta(
                filename=str(payload["filename"]),
                mime_type=str(payload["mime_type"]),
                size=int(payload["size"]),
                source=AttachmentSource(url=str(source["url"]), authenticated=bool(source["authenticated"])),
            )
        except (ValueError, UnicodeDecodeError, KeyError, TypeError) as exc:
            raise ControlPlaneError(f"unreadable attachment response from {path}: {exc}") from exc

    async def download_attachment(self, source: AttachmentSource, *, max_bytes: int) -> bytes:
        """Download an attachment from where the control plane said it is.

        :param max_bytes: Largest body accepted; a longer one is refused rather than cut short.
        :raises AttachmentTooLargeError: If the body is longer than max_bytes.
        :raises ControlPlaneError: If the download failed, with status_code set when the server
            answered.
        """
        # 只按 authenticated 选客户端，不认存储后端：带 token 的那个只该发给控制面，
        # 预签名地址自带授权，带上 token 等于把它交给存储服务。
        client = self._client if source.authenticated else self._anonymous_client
        try:
            async with client.stream("GET", source.url) as response:
                if response.status_code != HTTPStatus.OK:
                    await response.aread()
                    raise _response_error("an attachment download", response)

                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    # 边收边量：Content-Length 可能缺失或不实，超限就断开，不先把整份收进内存。
                    if len(body) > max_bytes:
                        raise AttachmentTooLargeError(f"an attachment download exceeded {max_bytes} bytes")
        except httpx2.HTTPError as exc:
            raise ControlPlaneError(f"could not download an attachment: {exc}") from exc

        return bytes(body)

    async def ensure_addon(self, kind: AddonKind) -> dict[str, str]:
        """Open (or reclaim) a preview add-on and return its connection environment variables.

        :param kind: Add-on kind registered on the control plane (for example mysql).
        :return: Environment variables to inject into the app process and model Shell. Includes
            secrets; callers must not return them to the model or write them to disk.
        :raises ControlPlaneError: If the request fails or the response lacks a non-empty env object.
        """
        path = f"{ADDONS_PATH}/{kind}/"
        payload = await self._send("POST", path, {})
        return _read_addon_env(payload, path)

    async def get_addon_env(self, kind: AddonKind) -> dict[str, str] | None:
        """Read an existing preview instance's credentials without provisioning one.

        :param kind: Add-on kind registered on the control plane.
        :return: Connection variables, or None if the project has no such preview instance.
        :raises ControlPlaneError: If the lookup failed or the credentials are unreadable.
        """
        path = f"{ADDONS_PATH}/{kind}/"
        try:
            payload = await self._send("GET", path)
        except ControlPlaneError as exc:
            # A revoked conversation token also returns 404. Only this code means no instance.
            if exc.code == "ADDON_NOT_PROVISIONED":
                return None
            raise
        return _read_addon_env(payload, path)

    async def aclose(self) -> None:
        """Release the underlying connection pools."""
        await self._client.aclose()
        await self._anonymous_client.aclose()

    async def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Perform one control-plane call and return its decoded body."""
        try:
            response = await self._client.request(method, path, json=body)
        except httpx2.HTTPError as exc:
            raise ControlPlaneError(f"could not reach the control plane at {path}: {exc}") from exc

        if response.status_code != HTTPStatus.OK:
            raise _response_error(path, response)
        try:
            payload = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ControlPlaneError(f"the control plane answered {path} with non-JSON") from exc
        if not isinstance(payload, dict):
            raise ControlPlaneError(f"expected a JSON object from {path}")
        # `Response.json()` is `Any`, so narrowing it to a dict leaves the key and value types
        # unknown; this is the one place that names them.
        return cast(dict[str, Any], payload)


def _read_addon_env(payload: dict[str, Any], path: str) -> dict[str, str]:
    env = payload.get("env")
    if not isinstance(env, dict) or not env:
        raise ControlPlaneError(f"unreadable addon response from {path}: env must be a non-empty object")
    return {str(key): str(value) for key, value in cast(dict[Any, Any], env).items()}


def _read_int(payload: dict[str, Any], key: str) -> int:
    """Return one integer field of an ingest response, or say what was wrong with it."""
    try:
        return int(payload[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ControlPlaneError(f"unreadable ingest response, {key} is missing or not an integer: {exc}") from exc


def _response_error(path: str, response: httpx2.Response) -> ControlPlaneError:
    """Read the API error envelope without depending on Django or blue-krill."""
    try:
        payload = response.json()
    except ValueError, UnicodeDecodeError:
        payload = None
    code = payload.get("code") if isinstance(payload, dict) else None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    code = code if isinstance(code, str) and code else None
    detail = detail if isinstance(detail, str) else None
    # 代理可能回一页 HTML。状态码留下，正文不整段抄进异常。
    message = f"the control plane answered {path} with {response.status_code}"
    if code:
        message += f" [{code}]"
    if detail:
        message += f": {detail}"
    return ControlPlaneError(message, status_code=response.status_code, code=code, detail=detail)

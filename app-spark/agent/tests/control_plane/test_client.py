"""The control-plane error contract is independent of its server framework."""

from http import HTTPStatus

import httpx2
import pytest

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.control_plane import ControlPlaneClient, ControlPlaneError
from app_spark_agent.state import Channel


@pytest.mark.parametrize("operation", ["append", "put_context", "put_checkpoint"])
async def test_structured_api_errors_keep_the_code_detail_and_http_status(operation):
    def respond(request):
        return httpx2.Response(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            json={"code": "INVALID_CONVERSATION_STATE", "detail": "The conversation state is invalid."},
        )

    client = ControlPlaneClient(
        base_url="http://api.invalid/conversations/x/", token="secret", transport=httpx2.MockTransport(respond)
    )
    try:
        call = client.append(Channel.MESSAGE, []) if operation == "append" else getattr(client, operation)({})
        with pytest.raises(ControlPlaneError) as caught:
            await call
        error = caught.value
        assert error.status_code == 422
        assert error.code == "INVALID_CONVERSATION_STATE"
        assert error.detail == "The conversation state is invalid."
        assert "INVALID_CONVERSATION_STATE" in str(error)
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("body", "expected_detail"),
    [
        ({"detail": "detail only"}, "detail only"),
        ({"code": 42, "detail": ["invalid shape"]}, None),
        (["not an object"], None),
    ],
)
async def test_malformed_error_envelopes_preserve_http_status(body, expected_detail):
    client = ControlPlaneClient(
        base_url="http://api.invalid/conversations/x/",
        token="secret",
        transport=httpx2.MockTransport(lambda request: httpx2.Response(403, json=body)),
    )
    try:
        with pytest.raises(ControlPlaneError) as caught:
            await client.put_context({})
        assert caught.value.status_code == 403
        assert caught.value.code is None
        assert caught.value.detail == expected_detail
    finally:
        await client.aclose()


async def test_proxy_error_pages_are_not_copied_into_exceptions():
    client = ControlPlaneClient(
        base_url="http://api.invalid/conversations/x/",
        token="secret",
        transport=httpx2.MockTransport(lambda request: httpx2.Response(502, text="<html>private-proxy-dump</html>")),
    )
    try:
        with pytest.raises(ControlPlaneError) as caught:
            await client.put_context({})
        assert caught.value.status_code == 502
        assert caught.value.code is None
        assert caught.value.detail is None
        assert "private-proxy-dump" not in str(caught.value)
    finally:
        await client.aclose()


async def test_transport_failures_do_not_invent_a_server_error_code():
    def respond(request):
        raise httpx2.ConnectError("unreachable")

    client = ControlPlaneClient(
        base_url="http://api.invalid/conversations/x/", token="secret", transport=httpx2.MockTransport(respond)
    )
    try:
        with pytest.raises(ControlPlaneError) as caught:
            await client.put_context({})
        assert caught.value.status_code is None
        assert caught.value.code is None
    finally:
        await client.aclose()


@pytest.mark.parametrize("trailing_slash", ["/", ""])
async def test_state_and_addons_share_conversation_root(trailing_slash: str) -> None:
    seen: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.endswith("/messages") or request.url.path.endswith("/ui-events"):
            return httpx2.Response(HTTPStatus.OK, json={"last_seq": 1})
        if request.url.path.endswith("/context"):
            return httpx2.Response(HTTPStatus.OK, json={"context_version": 1})
        if request.url.path.endswith("/checkpoint"):
            return httpx2.Response(HTTPStatus.OK, json={})
        return httpx2.Response(HTTPStatus.OK, json={"kind": "mysql", "env": {"MYSQL_HOST": "10.0.0.1"}})

    client = ControlPlaneClient(
        base_url=f"http://api.invalid/api-svc/conversations/x{trailing_slash}",
        token="secret",
        transport=httpx2.MockTransport(respond),
    )
    try:
        env = await client.ensure_addon(AddonKind.MYSQL)
        assert await client.get_addon_env(AddonKind.MYSQL) == env
        await client.append(Channel.MESSAGE, [])
        await client.append(Channel.UI_EVENT, [])
        await client.put_context({})
        await client.put_checkpoint({})
    finally:
        await client.aclose()

    assert env == {"MYSQL_HOST": "10.0.0.1"}
    assert seen[1].content == b""
    assert seen[1].headers["Authorization"] == "Bearer secret"
    assert [(req.method, req.url.path) for req in seen] == [
        ("POST", "/api-svc/conversations/x/addons/mysql/"),
        ("GET", "/api-svc/conversations/x/addons/mysql/"),
        ("POST", "/api-svc/conversations/x/state/messages"),
        ("POST", "/api-svc/conversations/x/state/ui-events"),
        ("PUT", "/api-svc/conversations/x/state/context"),
        ("PUT", "/api-svc/conversations/x/state/checkpoint"),
    ]


@pytest.mark.parametrize("payload", [{}, {"env": None}, {"env": []}, {"env": {}}])
async def test_ensure_addon_rejects_missing_invalid_or_empty_env(payload: dict[str, object]) -> None:
    client = ControlPlaneClient(
        base_url="http://api.invalid/conversations/x/",
        token="secret",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(HTTPStatus.OK, json=payload)),
    )
    try:
        with pytest.raises(ControlPlaneError, match="env must be a non-empty object"):
            await client.ensure_addon(AddonKind.MYSQL)
        with pytest.raises(ControlPlaneError, match="env must be a non-empty object"):
            await client.get_addon_env(AddonKind.MYSQL)
    finally:
        await client.aclose()

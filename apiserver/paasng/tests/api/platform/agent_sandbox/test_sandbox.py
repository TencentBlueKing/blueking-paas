# -*- coding: utf-8 -*-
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

from decimal import Decimal
from typing import Any
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from paasng.platform.agent_sandbox.constants import SandboxDeleteSource, SandboxStatus, SandboxWorkloadType
from paasng.platform.agent_sandbox.exceptions import (
    SandboxActiveCountLimitExceeded,
    SandboxAlreadyExists,
    SandboxError,
    SandboxImageValidateError,
    SandboxResourceLimitExceeded,
)
from paasng.platform.agent_sandbox.models import Sandbox

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


@pytest.mark.usefixtures("_mock_verified_app_permission")
class TestAgentSandboxViewSetList:
    """Test cases for AgentSandboxViewSet.list API."""

    def test_list_filtered(self, api_client: APIClient, bk_app: Any, sandbox_obj: Sandbox) -> None:
        """Verify list filters and response includes workload_type."""
        sandbox_obj.workload_type = SandboxWorkloadType.SANDBOX_INSTANCE.value
        sandbox_obj.status = SandboxStatus.RUNNING.value
        sandbox_obj.save(update_fields=["workload_type", "status"])

        # noise: different workload_type / status / name
        Sandbox.objects.new(
            application=bk_app,
            name="noise-default",
            snapshot="python:3.11-alpine",
            creator="test-user",
            workload_type=SandboxWorkloadType.DEFAULT.value,
        )
        err_sandbox = Sandbox.objects.new(
            application=bk_app,
            name="noise-err",
            snapshot="python:3.11-alpine",
            creator="test-user",
            workload_type=SandboxWorkloadType.SANDBOX_INSTANCE.value,
        )
        err_sandbox.status = SandboxStatus.ERR_CREATING.value
        err_sandbox.save(update_fields=["status"])

        list_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})
        resp = api_client.get(
            list_url,
            data={
                "workload_type": SandboxWorkloadType.SANDBOX_INSTANCE.value,
                "status": SandboxStatus.RUNNING.value,
                "name": sandbox_obj.name,
            },
        )

        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert len(data) == 1
        assert data[0]["uuid"] == str(sandbox_obj.uuid)
        assert data[0]["workload_type"] == SandboxWorkloadType.SANDBOX_INSTANCE.value

    def test_list_default_excludes_deleted(self, api_client: APIClient, bk_app: Any, sandbox_obj: Sandbox) -> None:
        """Without filters, all non-deleted sandboxes of the app are returned, newest first, with status."""
        newer = Sandbox.objects.new(
            application=bk_app, name="newer", snapshot="python:3.11-alpine", creator="test-user"
        )
        newer.status = SandboxStatus.RUNNING.value
        newer.save(update_fields=["status"])
        deleted = Sandbox.objects.new(
            application=bk_app, name="deleted", snapshot="python:3.11-alpine", creator="test-user"
        )
        deleted.status = SandboxStatus.DELETED.value
        deleted.deleted_at = timezone.now()
        deleted.save(update_fields=["status", "deleted_at"])

        list_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})
        resp = api_client.get(list_url)

        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert [(item["uuid"], item["status"]) for item in data] == [
            (str(newer.uuid), SandboxStatus.RUNNING.value),
            (str(sandbox_obj.uuid), sandbox_obj.status),
        ]

        resp = api_client.get(list_url, data={"status": SandboxStatus.DELETED.value})
        assert [item["uuid"] for item in resp.json()] == [str(deleted.uuid)]


@pytest.mark.usefixtures("_mock_verified_app_permission")
class TestAgentSandboxViewSetCreate:
    """Test cases for AgentSandboxViewSet.create API."""

    def test_create_sandbox_success(self, api_client: APIClient, bk_app: Any, sandbox_obj: Sandbox) -> None:
        """Verify sandbox creation API works with mocked create_sandbox.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        :param sandbox_obj: The sandbox record fixture (used as mock return value).
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox",
            return_value=sandbox_obj,
        ):
            resp = api_client.post(
                create_url,
                data={
                    "name": "test-sandbox",
                    "env_vars": {"FOO": "bar"},
                    "snapshot": "python:3.11-alpine",
                    "snapshot_entrypoint": ["python", "-m", "http.server"],
                    "workspace": "/app",
                },
                format="json",
            )

        assert resp.status_code == status.HTTP_201_CREATED
        data = resp.json()
        assert "uuid" in data
        assert "name" in data
        assert "snapshot" in data
        assert "status" in data
        assert data["workload_type"] == "default"

    def test_create_sandbox_idle_mode(self, api_client: APIClient, bk_app: Any, sandbox_obj: Sandbox) -> None:
        """Verify idle_timeout_seconds is passed through and lifetime fields are returned.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        :param sandbox_obj: The sandbox record fixture (used as mock return value).
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox",
            return_value=sandbox_obj,
        ) as mock_create:
            resp = api_client.post(create_url, data={"idle_timeout_seconds": 86400}, format="json")

        assert resp.status_code == status.HTTP_201_CREATED
        assert mock_create.call_args.kwargs["idle_timeout_seconds"] == 86400
        assert mock_create.call_args.kwargs["ttl_seconds"] is None
        assert "last_active_at" in resp.json()
        assert "idle_timeout_seconds" in resp.json()

    def test_create_sandbox_rejects_ttl_and_idle(self, api_client: APIClient, bk_app: Any) -> None:
        """Verify passing both ttl_seconds and idle_timeout_seconds is rejected.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch("paasng.platform.agent_sandbox.views.creation.create_sandbox") as mock_create:
            resp = api_client.post(create_url, data={"ttl_seconds": 600, "idle_timeout_seconds": 86400}, format="json")

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        mock_create.assert_not_called()

    def test_create_sandbox_already_exists(self, api_client: APIClient, bk_app: Any) -> None:
        """Verify sandbox creation returns proper error when sandbox already exists.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox",
            side_effect=SandboxAlreadyExists("sandbox already exists"),
        ):
            resp = api_client.post(create_url, data={"name": "existing-sandbox"}, format="json")

        assert resp.status_code == status.HTTP_409_CONFLICT
        assert resp.json()["code"] == "AGENT_SANDBOX_ALREADY_EXISTS"

    def test_create_sandbox_failed(self, api_client: APIClient, bk_app: Any) -> None:
        """Verify sandbox creation returns proper error when creation fails.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox",
            side_effect=SandboxError("failed to create sandbox"),
        ):
            resp = api_client.post(create_url, data={"name": "failed-sandbox"}, format="json")

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "AGENT_SANDBOX_CREATE_FAILED"

    def test_create_sandbox_active_count_limit_exceeded(self, api_client: APIClient, bk_app: Any) -> None:
        """Verify sandbox creation returns the dedicated error when the app hits its active sandbox limit.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox",
            side_effect=SandboxActiveCountLimitExceeded("limit reached", limit=100, current=100),
        ):
            resp = api_client.post(create_url, data={"name": "over-limit"}, format="json")

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "AGENT_SANDBOX_ACTIVE_COUNT_LIMIT_EXCEEDED"

    def test_create_sandbox_with_resources(self, api_client: APIClient, bk_app: Any, sandbox_obj: Sandbox) -> None:
        """Verify the requested cpu/memory are passed to create_sandbox."""
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox", return_value=sandbox_obj
        ) as mock_create:
            resp = api_client.post(create_url, data={"cpu": "1.5", "memory": "0.5"}, format="json")

        assert resp.status_code == status.HTTP_201_CREATED
        kwargs = mock_create.call_args.kwargs
        assert (kwargs["cpu"], kwargs["memory"]) == (Decimal("1.5"), Decimal("0.5"))

    @pytest.mark.parametrize("data", [{"cpu": "0.04"}, {"memory": "0.19"}, {"cpu": "abc"}])
    def test_create_sandbox_invalid_resources(self, api_client: APIClient, bk_app: Any, data: dict) -> None:
        """Verify cpu/memory below the sandbox Pod requests or malformed are rejected."""
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch("paasng.platform.agent_sandbox.views.creation.create_sandbox") as mock_create:
            resp = api_client.post(create_url, data=data, format="json")

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        mock_create.assert_not_called()

    def test_create_sandbox_resource_limit_exceeded(self, api_client: APIClient, bk_app: Any) -> None:
        """Verify the dedicated error is returned when the requested resources exceed the app's limits."""
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox",
            side_effect=SandboxResourceLimitExceeded("exceeded", max_cpu=Decimal(4), max_memory=Decimal(2)),
        ):
            resp = api_client.post(create_url, data={"cpu": "8"}, format="json")

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "AGENT_SANDBOX_RESOURCE_LIMIT_EXCEEDED"

    def test_create_sandbox_image_not_found(self, api_client: APIClient, bk_app: Any) -> None:
        """Verify sandbox creation returns proper error when snapshot image doesn't exist.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.creation.create_sandbox",
            side_effect=SandboxImageValidateError("image not found"),
        ):
            resp = api_client.post(
                create_url,
                data={"name": "bad-image-sandbox", "snapshot": "nonexistent:v1"},
                format="json",
            )

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "AGENT_SANDBOX_IMAGE_VALIDATE_FAILED"


@pytest.mark.usefixtures("_mock_verified_app_permission")
class TestAgentSandboxViewSetDestroy:
    """Test cases for AgentSandboxViewSet.destroy API."""

    def test_destroy_sandbox_success(self, api_client: APIClient, sandbox_obj: Sandbox) -> None:
        """Verify sandbox destruction API works with mocked delete_sandbox.

        :param api_client: The API client fixture.
        :param sandbox_obj: The sandbox record fixture.
        """
        destroy_url = reverse("agent_sandbox.destroy", kwargs={"sandbox_id": sandbox_obj.uuid.hex})

        with mock.patch("paasng.platform.agent_sandbox.views.api.delete_sandbox") as mock_delete:
            resp = api_client.delete(destroy_url)

        assert resp.status_code == status.HTTP_204_NO_CONTENT
        mock_delete.assert_called_once_with(sandbox_obj, delete_source=SandboxDeleteSource.USER)

    def test_destroy_sandbox_not_found(self, api_client: APIClient) -> None:
        """Verify sandbox destruction returns 404 when sandbox not found.

        :param api_client: The API client fixture.
        """
        destroy_url = reverse("agent_sandbox.destroy", kwargs={"sandbox_id": "00000000000000000000000000000000"})
        resp = api_client.delete(destroy_url)

        assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_destroy_sandbox_failed(self, api_client: APIClient, sandbox_obj: Sandbox) -> None:
        """Verify sandbox destruction returns proper error when deletion fails.

        :param api_client: The API client fixture.
        :param sandbox_obj: The sandbox record fixture.
        """
        destroy_url = reverse("agent_sandbox.destroy", kwargs={"sandbox_id": sandbox_obj.uuid.hex})

        with mock.patch(
            "paasng.platform.agent_sandbox.views.api.delete_sandbox",
            side_effect=SandboxError("failed to delete sandbox"),
        ):
            resp = api_client.delete(destroy_url)

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "AGENT_SANDBOX_DELETE_FAILED"


@pytest.mark.usefixtures("_mock_unverified_app_permission")
class TestAgentSandboxPermissionDenied:
    """Test cases for permission denied scenarios."""

    def test_create_sandbox_unverified_app(self, api_client: APIClient, bk_app: Any) -> None:
        """Verify sandbox creation returns 403 when request app is not verified.

        :param api_client: The API client fixture.
        :param bk_app: The application fixture.
        """
        create_url = reverse("agent_sandbox.create", kwargs={"code": bk_app.code})
        resp = api_client.post(create_url, data={"name": "test-sandbox"}, format="json")

        assert resp.status_code == status.HTTP_403_FORBIDDEN

    def test_destroy_sandbox_unverified_app(self, api_client: APIClient, sandbox_obj: Sandbox) -> None:
        """Verify sandbox destruction returns 403 when request app is not verified.

        :param api_client: The API client fixture.
        :param sandbox_obj: The sandbox record fixture.
        """
        destroy_url = reverse("agent_sandbox.destroy", kwargs={"sandbox_id": sandbox_obj.uuid.hex})
        resp = api_client.delete(destroy_url)

        assert resp.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.usefixtures("_mock_app_mismatch_permission")
class TestAgentSandboxAppMismatch:
    """Test cases for app mismatch scenarios (request app != target app)."""

    def test_destroy_sandbox_app_mismatch(self, api_client: APIClient, sandbox_obj: Sandbox) -> None:
        """Verify sandbox destruction returns 403 when request app doesn't match target app.

        :param api_client: The API client fixture.
        :param sandbox_obj: The sandbox record fixture.
        """
        destroy_url = reverse("agent_sandbox.destroy", kwargs={"sandbox_id": sandbox_obj.uuid.hex})
        resp = api_client.delete(destroy_url)

        assert resp.status_code == status.HTTP_403_FORBIDDEN

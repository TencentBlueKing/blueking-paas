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

import pytest
from pytest_django.fixtures import SettingsWrapper

from paas_wl.bk_app.cnative.specs.addresses import gen_domain_group_mapping_name
from paas_wl.infras.resources.base.kres import KIngress
from paas_wl.workloads.networking.ingress.constants import (
    ANNOT_CONFIGURATION_SNIPPET,
    AppDomainSource,
    AppSubpathSource,
)
from paas_wl.workloads.networking.ingress.models import AppDomain, AppSubpath, Domain, TxtFile
from paas_wl.workloads.networking.ingress.txt_files.sync import (
    ANNOT_INGRESS_CLASS,
    LABEL_DOMAIN_GROUP_MAPPING,
    LABEL_TXT_FILE,
    MAX_CONTENT_BYTES,
    TxtFileHostNotServed,
    delete_txt_file_ingresses,
    get_served_hosts,
    is_txt_files_supported,
    make_configuration_snippet,
    sync_txt_file_ingresses,
)
from paasng.platform.modules.constants import ExposedURLType
from tests.paas_wl.utils.release import create_release
from tests.utils.mocks.cluster import cluster_ingress_config

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

SUBDOMAINS = ["foo.example.com", "stag-dot-foo.example.com"]
CUSTOM_DOMAIN = "custom.example.com"
BACKEND = {"service": {"name": "foo--web", "port": {"name": "http"}}}


def test_make_configuration_snippet():
    snippet = make_configuration_snippet("google-site-verification: abc_1-2=3+4/5\nbye")
    assert 'return 200 "google-site-verification: abc_1-2=3+4/5\\nbye";' in snippet
    assert "default_type text/plain;" in snippet
    assert "charset utf-8;" in snippet


@pytest.mark.parametrize("content", ["", 'say "hi"', "a" * (MAX_CONTENT_BYTES + 1)])
def test_make_configuration_snippet_rejects_invalid_content(content):
    with pytest.raises(ValueError, match="Invalid txt file content"):
        make_configuration_snippet(content)


class TestIsTxtFilesSupported:
    @pytest.fixture(autouse=True)
    def _enable_txt_files(self, settings: SettingsWrapper) -> None:
        """Enable domain txt verification feature flag for support checks"""
        settings.ENABLE_DOMAIN_TXT_VERIFICATION = True

    def test_subdomain_module(self, bk_module, bk_stag_env):
        bk_module.exposed_url_type = ExposedURLType.SUBDOMAIN
        bk_module.save(update_fields=["exposed_url_type"])
        with cluster_ingress_config({"app_root_domains": [{"name": "example.com"}], "sub_path_domains": []}):
            assert is_txt_files_supported(bk_stag_env) is True

    def test_subpath_module_on_dual_mode_cluster(self, bk_module, bk_stag_env):
        bk_module.exposed_url_type = ExposedURLType.SUBPATH
        bk_module.save(update_fields=["exposed_url_type"])
        dual_config = {
            "app_root_domains": [{"name": "example.com"}],
            "sub_path_domains": [{"name": "sub.example.com"}],
        }
        with cluster_ingress_config(dual_config):
            assert is_txt_files_supported(bk_stag_env) is False
            # Prefixed custom domain does not own the root path
            Domain.objects.create(
                name="prefixed.example.com", path_prefix="/foo/", module_id=bk_module.id, environment_id=bk_stag_env.id
            )
            assert is_txt_files_supported(bk_stag_env) is False
            # Root-path custom domain enables txt verification even for a subpath module
            Domain.objects.create(
                name=CUSTOM_DOMAIN, path_prefix="/", module_id=bk_module.id, environment_id=bk_stag_env.id
            )
            assert is_txt_files_supported(bk_stag_env) is True


class TestGetServedHosts:
    @pytest.fixture(autouse=True)
    def _setup_addresses(self, bk_module, bk_stag_env, bk_stag_wl_app) -> None:
        """Create the addresses of all kinds, only the sub-domains and the custom domain
        owned from the root path can serve txt files.
        """
        for host in SUBDOMAINS:
            AppDomain.objects.create(app=bk_stag_wl_app, host=host, source=AppDomainSource.AUTO_GEN)
        AppDomain.objects.create(
            app=bk_stag_wl_app, host="grpc.example.com", source=AppDomainSource.AUTO_GEN, protocol="grpc"
        )
        AppSubpath.objects.create(app=bk_stag_wl_app, subpath="/foo/", source=AppSubpathSource.DEFAULT)
        for name, path_prefix in [(CUSTOM_DOMAIN, "/"), ("prefixed.example.com", "/foo/")]:
            Domain.objects.create(
                name=name, path_prefix=path_prefix, module_id=bk_module.id, environment_id=bk_stag_env.id
            )

    def test_not_running(self, bk_stag_env):
        assert get_served_hosts(bk_stag_env) == []

    def test_running(self, bk_user, bk_stag_env, bk_stag_wl_app):
        create_release(bk_stag_wl_app, bk_user, failed=False)
        assert get_served_hosts(bk_stag_env) == sorted([*SUBDOMAINS, CUSTOM_DOMAIN])


@pytest.mark.auto_create_ns
@pytest.mark.usefixtures("skip_if_old_k8s_version")
class TestSyncTxtFileIngresses:
    @pytest.fixture()
    def kres(self, k8s_client):
        return KIngress(k8s_client, api_version="networking.k8s.io/v1")

    @pytest.fixture(autouse=True)
    def _enable_txt_files(self, settings: SettingsWrapper):
        settings.ENABLE_DOMAIN_TXT_VERIFICATION = True

    @pytest.fixture(autouse=True)
    def _operator_ingresses(self, kres, bk_stag_wl_app):
        """Simulate the Ingresses generated by the operator: one for all sub-domains, one for a custom
        domain with its own ingress class, and one for a custom domain with path prefix.
        """
        for name, hosts, ingress_class, path in [
            ("foo-subdomain", SUBDOMAINS, "foo-nginx", "/()(.*)"),
            ("custom-foo", [CUSTOM_DOMAIN], "custom-nginx", "/()(.*)"),
            ("custom-foo-prefixed", ["prefixed.example.com"], "custom-nginx", "/(foo)/(.*)()"),
        ]:
            body = {
                "apiVersion": "networking.k8s.io/v1",
                "kind": "Ingress",
                "metadata": {
                    "name": name,
                    "labels": {LABEL_DOMAIN_GROUP_MAPPING: gen_domain_group_mapping_name(bk_stag_wl_app)},
                    "annotations": {ANNOT_INGRESS_CLASS: ingress_class},
                },
                "spec": {
                    "rules": [
                        {
                            "host": host,
                            "http": {
                                "paths": [{"path": path, "pathType": "ImplementationSpecific", "backend": BACKEND}]
                            },
                        }
                        for host in hosts
                    ]
                },
            }
            kres.create(name, body=body, namespace=bk_stag_wl_app.namespace)

    def list_txt_routes(self, kres, wl_app) -> list[tuple[str, str, str, str]]:
        """List the (host, path, ingress class, return statement) of the txt file Ingresses"""
        items = kres.ops_batch.list(labels={LABEL_TXT_FILE: "true"}, namespace=wl_app.namespace).items
        routes = []
        for item in items:
            ingress = item.to_dict()
            annotations = ingress["metadata"]["annotations"]
            rule = ingress["spec"]["rules"][0]
            path = rule["http"]["paths"][0]
            assert path["backend"] == BACKEND
            snippet_return = annotations[ANNOT_CONFIGURATION_SNIPPET].splitlines()[-1]
            routes.append((rule["host"], path["path"], annotations[ANNOT_INGRESS_CLASS], snippet_return))
        return sorted(routes)

    def test_sync(self, kres, bk_stag_env, bk_stag_wl_app):
        env_id = bk_stag_env.id
        subdomain_file = TxtFile.objects.create(environment_id=env_id, host=SUBDOMAINS[0], path="/a.txt", content="v1")
        TxtFile.objects.create(environment_id=env_id, host=CUSTOM_DOMAIN, path="/a.txt", content="c")
        # The host isn't served any more, e.g. the custom domain has been deleted
        TxtFile.objects.create(environment_id=env_id, host="gone.example.com", path="/a.txt", content="g")

        sync_txt_file_ingresses(bk_stag_env)
        assert self.list_txt_routes(kres, bk_stag_wl_app) == [
            (CUSTOM_DOMAIN, r"/a\.txt$", "custom-nginx", 'return 200 "c";'),
            (SUBDOMAINS[0], r"/a\.txt$", "foo-nginx", 'return 200 "v1";'),
        ]

        subdomain_file.content = "v2"
        subdomain_file.save()
        sync_txt_file_ingresses(bk_stag_env)
        assert self.list_txt_routes(kres, bk_stag_wl_app)[1][3] == 'return 200 "v2";'

        delete_txt_file_ingresses(bk_stag_env)
        assert self.list_txt_routes(kres, bk_stag_wl_app) == []
        # The Ingresses deleted by accident are recovered in the next sync
        sync_txt_file_ingresses(bk_stag_env)
        assert len(self.list_txt_routes(kres, bk_stag_wl_app)) == 2

        subdomain_file.delete()
        sync_txt_file_ingresses(bk_stag_env)
        assert [r[0] for r in self.list_txt_routes(kres, bk_stag_wl_app)] == [CUSTOM_DOMAIN]

    def test_sync_when_feature_disabled(self, settings: SettingsWrapper, kres, bk_stag_env, bk_stag_wl_app):
        TxtFile.objects.create(environment_id=bk_stag_env.id, host=SUBDOMAINS[0], path="/a.txt", content="v1")
        sync_txt_file_ingresses(bk_stag_env)
        assert len(self.list_txt_routes(kres, bk_stag_wl_app)) == 1

        settings.ENABLE_DOMAIN_TXT_VERIFICATION = False
        sync_txt_file_ingresses(bk_stag_env)
        assert self.list_txt_routes(kres, bk_stag_wl_app) == []

    def test_saved_file_host_not_served(self, kres, bk_stag_env, bk_stag_wl_app):
        txt_file = TxtFile.objects.create(
            environment_id=bk_stag_env.id, host=SUBDOMAINS[0], path="/a.txt", content="v1"
        )
        sync_txt_file_ingresses(bk_stag_env, txt_file)
        routes = self.list_txt_routes(kres, bk_stag_wl_app)

        # Move the file to a host which the operator hasn't generated the Ingress for
        txt_file.host = "new.example.com"
        txt_file.save()
        with pytest.raises(TxtFileHostNotServed):
            sync_txt_file_ingresses(bk_stag_env, txt_file)
        # Nothing is changed, so the cluster still matches the DB after the transaction is rolled back
        assert self.list_txt_routes(kres, bk_stag_wl_app) == routes

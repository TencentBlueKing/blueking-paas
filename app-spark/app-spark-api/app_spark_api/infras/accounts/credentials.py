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

"""Reading a user's BlueKing login off their request."""

from typing import TYPE_CHECKING

from app_spark_api.core.tenant.user import get_tenant
from app_spark_api.infras.accounts.auth import get_authenticated_user
from app_spark_api.infras.bk_access_token import UserCredential, UserCredentialType, get_access_token_backend_cls

if TYPE_CHECKING:
    from django.http import HttpRequest

# Where a proxy that has already stripped the cookie puts the same value, keyed like request.META.
_CREDENTIAL_HEADERS = {
    UserCredentialType.BK_TOKEN: "HTTP_X_USER_BK_TOKEN",
    UserCredentialType.BK_TICKET: "HTTP_X_USER_BK_TICKET",
}


def get_user_credential(request: HttpRequest) -> UserCredential | None:
    """Return the caller's BlueKing login, or None when the request does not carry one.

    :param request: Request handled by an operation guarded with login_required.
    :return: The login, tagged with the kind this site's token backend exchanges.
    :raises ValueError: When multi-tenant mode is enabled and the authenticated user has no tenant_id.
    """
    # 跟着换票 backend 取登录态，读哪个 cookie 与送去哪个签发服务只由 BKAUTH_BACKEND_TYPE 判定一次。
    credential_type = get_access_token_backend_cls().credential_type

    # 先 cookie 后请求头：cookie 是浏览器直接带来的，请求头只在代理剥掉 cookie 时才有。
    value = request.COOKIES.get(credential_type.value) or request.META.get(_CREDENTIAL_HEADERS[credential_type])

    # bk_ticket 换票要带用户名（rtx），缺了它这份登录态换不出 token，与没有登录态同等处理。
    user = get_authenticated_user(request)
    username = user.username
    if not value or not username:
        return None

    return UserCredential(type=credential_type, value=value, username=username, tenant_id=get_tenant(user).id)

"""验证真实模型根据用户表达需求时的语言撰写版本摘要。"""

import re

import pytest

from app_spark_agent.agent import build_model
from app_spark_agent.server.checkpoints import generate_summary

pytestmark = pytest.mark.live


@pytest.mark.parametrize(
    ("prompt", "expect_chinese"),
    [
        ("请把登录按钮加宽一点", True),
        ("Please make the sign-in button wider", False),
        ("帮我优化一下 src/components/UserDashboard/LoadingIndicator.vue 的加载动画", True),
    ],
)
async def test_summary_uses_the_language_of_the_request(prompt: str, expect_chinese: bool) -> None:
    summary = await generate_summary(build_model(), prompt)
    assert summary is not None

    # 措辞可以变化，只检查标题描述的语言，避免英文类型和模块名干扰判断。
    subject = summary.splitlines()[0].split(": ", 1)[1]
    assert bool(re.search(r"[\u4e00-\u9fff]", subject)) == expect_chinese, summary

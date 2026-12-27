"""W37：collect 只读区拒写守卫的独立验收用例。

覆盖八项验收里的 1/2/3：四种绕过写法抛 UsageError、拒绝发生在 mkdir 之前、
正常路径不被误拒（含 BOT2 前缀相近边界）。全部为行为级断言，不抄开发自测数字。

注意本机沙箱 ACL：pytest 的 tmp_path 位于系统临时区会被拒，故用自建仓库内
临时目录，并在用例退出时清理。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from stockgroup.cli import commands
from stockgroup.errors import UsageError

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "out_arg",
    [
        r"D:\AI文档\BOT\groups\股票投资组\trade_data",  # 绝对路径直指 trade_data
        r"D:\AI文档\BOT",  # 只读区根自身
        r"data\collect\..\..\..\BOT\xxx",  # .. 穿越
        r"d:\ai文档\bot\groups\股票投资组\trade_data",  # 大小写变体
    ],
    ids=["abs_trade_data", "root_itself", "dotdot_traversal", "case_variant"],
)
def test_readonly_out_raises_usage_error(out_arg: str) -> None:
    """四种绕过写法必须抛 UsageError，绝不能是 PermissionError。"""
    with pytest.raises(UsageError) as exc:
        commands._reject_readonly_out(Path(out_arg))
    assert "只读区" in str(exc.value)


@pytest.mark.parametrize(
    "out_arg",
    [
        r"data\xxx",  # 正常仓库内路径
        r"D:\AI文档\BOT2\xxx",  # 前缀相近但不在只读区
        r"D:\AI文档\BOT_backup\xxx",  # 前缀相近但不在只读区
    ],
    ids=["normal", "sibling_bot2", "sibling_bot_backup"],
)
def test_normal_out_is_allowed(out_arg: str) -> None:
    """正常路径与前缀相近路径不得被误拒。"""
    commands._reject_readonly_out(Path(out_arg))


def test_reject_happens_before_mkdir() -> None:
    """被拒后不得创建任何目录——守卫必须早于一切 mkdir。"""
    target = Path(os.path.realpath(r"D:\AI文档\BOT\w37_probe_should_not_exist"))
    assert not target.exists(), "探针前置：目标目录不应存在"
    try:
        with pytest.raises(UsageError):
            commands._reject_readonly_out(target)
        assert not target.exists(), "守卫不得创建目录"
    finally:
        # 若实现有副作用导致目录被建，用例失败后仍清理，避免污染只读区
        if target.exists():
            try:
                target.rmdir()
            except OSError:
                pass

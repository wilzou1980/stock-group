"""插件边界：三个策略插件只许实现 scan_candidates 与 should_exit。

功能：守住 trader-contracts.md §一「插件禁止覆盖的基类方法」。
      任何插件重写 apply_stops / calc_position_size / buy / sell / report /
      compute_fees / check_t_plus_1 / check_ban_period 即架构破坏。
参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（只反射模块属性）。

契约给了验证命令（第 21~34 行），本文件把它变成与命令等价的断言，
并额外守住「traders/ 不许 import csv 或 sqlite3」（第 303~306 行）。
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from stockgroup.traders import leftlong, right, rightlong
from stockgroup.traders.base import TraderBase

# 插件允许定义的名字（除 Python 自动补齐的元属性）
ALLOWED_PLUGIN_MEMBERS: frozenset[str] = frozenset({"scan_candidates", "should_exit"})
ALLOWED_DUNDERS: frozenset[str] = frozenset(
    {"__module__", "__qualname__", "__doc__", "_plugin_name"}
)

# 基类提供、插件不得覆盖的八个方法
PROTECTED_METHODS: tuple[str, ...] = (
    "apply_stops",
    "calc_position_size",
    "buy",
    "sell",
    "report",
    "compute_fees",
    "check_t_plus_1",
    "check_ban_period",
)

PLUGIN_MODULES = (
    ("rightlong", rightlong),
    ("leftlong", leftlong),
    ("right", right),
)


def _iter_plugin_classes(module: object) -> list[type[TraderBase]]:
    """列出模块内继承 TraderBase 的插件类（不含基类本身）。

    功能：供越权检查与类属性检查复用。
    参数：
        module: 插件模块对象。
    返回：
        插件类列表。
    异常：无。
    副作用：无。
    """
    found: list[type[TraderBase]] = []
    for obj in vars(module).values():
        if (
            inspect.isclass(obj)
            and issubclass(obj, TraderBase)
            and obj is not TraderBase
        ):
            found.append(obj)
    return found


@pytest.mark.parametrize(("plugin_name", "module"), PLUGIN_MODULES)
def test_plugin_defines_a_traderbase_subclass(plugin_name: str, module: object) -> None:
    """每个插件模块必须定义至少一个 TraderBase 子类。

    功能：契约要求三个插件各有一个策略类。
    参数：
        plugin_name: 插件名。
        module: 插件模块。
    返回：无。
    异常：一个子类都没有时断言失败。
    副作用：无。
    """
    classes = _iter_plugin_classes(module)
    assert classes, f"{plugin_name} 插件模块里找不到 TraderBase 子类"


@pytest.mark.parametrize(("plugin_name", "module"), PLUGIN_MODULES)
def test_plugin_does_not_override_protected_methods(
    plugin_name: str, module: object
) -> None:
    """插件不得覆盖基类的八个受保护方法。

    功能：逐名检查类字典里是否出现了受保护方法名。
    参数：
        plugin_name: 插件名。
        module: 插件模块。
    返回：无。
    异常：出现任一受保护方法即断言失败并点名。
    副作用：无。
    """
    for cls in _iter_plugin_classes(module):
        overridden = sorted(set(vars(cls)) & set(PROTECTED_METHODS))
        assert not overridden, (
            f"{plugin_name}.{cls.__name__} 越权覆盖了受保护方法：{overridden}"
        )


@pytest.mark.parametrize(("plugin_name", "module"), PLUGIN_MODULES)
def test_plugin_has_no_extra_members(plugin_name: str, module: object) -> None:
    """插件类的自有成员只允许 scan_candidates / should_exit。

    功能：与契约验证命令等价（第 30 行），额外成员即架构破坏。
    参数：
        plugin_name: 插件名。
        module: 插件模块。
    返回：无。
    异常：存在多余成员即断言失败并列出。
    副作用：无。
    """
    for cls in _iter_plugin_classes(module):
        extra = set(vars(cls)) - ALLOWED_PLUGIN_MEMBERS - ALLOWED_DUNDERS
        assert not extra, f"{plugin_name}.{cls.__name__} 越权成员：{sorted(extra)}"


@pytest.mark.parametrize(
    ("plugin_name", "module", "expected_id"),
    [
        ("rightlong", rightlong, "rightlong"),
        ("leftlong", leftlong, "leftlong"),
        ("right", right, "right"),
    ],
)
def test_plugin_declares_trader_id_and_display_name(
    plugin_name: str, module: object, expected_id: str
) -> None:
    """插件必须声明 trader_id 与中文 display_name。

    功能：契约 §二 要求两个类属性，报告与 CLI 都依赖它们。
    参数：
        plugin_name: 插件名。
        module: 插件模块。
        expected_id: 契约规定的 trader_id。
    返回：无。
    异常：缺失或取值不符即断言失败。
    副作用：无。
    """
    classes = _iter_plugin_classes(module)
    assert classes, f"{plugin_name} 插件模块里找不到 TraderBase 子类"
    cls = classes[0]
    assert getattr(cls, "trader_id", None) == expected_id, (
        f"{plugin_name} 的 trader_id 应为 {expected_id!r}，实得 {getattr(cls, 'trader_id', None)!r}"
    )
    display_name = getattr(cls, "display_name", None)
    assert isinstance(display_name, str) and display_name, (
        f"{plugin_name} 未声明非空 display_name"
    )
    assert re.search(r"[\u4e00-\u9fff]", display_name), (
        f"{plugin_name} 的 display_name 必须是中文名，实得 {display_name!r}"
    )


@pytest.mark.parametrize(("plugin_name", "module"), PLUGIN_MODULES)
def test_plugin_implements_scan_candidates(plugin_name: str, module: object) -> None:
    """插件必须实现 scan_candidates（抽象方法）。

    功能：未实现则无法实例化，这里显式守住。
    参数：
        plugin_name: 插件名。
        module: 插件模块。
    返回：无。
    异常：未定义即断言失败。
    副作用：无。
    """
    for cls in _iter_plugin_classes(module):
        assert "scan_candidates" in vars(cls), (
            f"{plugin_name}.{cls.__name__} 未实现 scan_candidates"
        )


def test_traders_package_does_not_import_csv_or_sqlite() -> None:
    """traders/ 下不得出现 import csv 或 import sqlite3。

    功能：契约 §四「依赖倒置」硬约束，策略只能通过 DataPort 取数。
    参数：无。
    返回：无。
    异常：命中即断言失败并给出文件名与行号。
    副作用：无（只读源码文本）。
    """
    traders_dir = Path(__file__).resolve().parents[2] / "stockgroup" / "traders"
    assert traders_dir.is_dir(), f"目录不存在：{traders_dir}"
    pattern = re.compile(
        r"^\s*(?:import\s+(?:csv|sqlite3)\b|from\s+(?:csv|sqlite3)\s+import)",
        re.MULTILINE,
    )
    offenders: list[str] = []
    for path in sorted(traders_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in pattern.finditer(text):
            line_no = text[: match.start()].count("\n") + 1
            offenders.append(f"{path.name}:{line_no} {match.group(0).strip()}")
    assert not offenders, f"traders/ 下出现 csv/sqlite3 直接导入：{offenders}"


def test_dataport_protocol_declares_eight_methods() -> None:
    """DataPort 协议必须声明契约里的八个取数方法。

    功能：契约 §四列了 8 个方法，缺一个插件就拿不到对应数据。
    参数：无。
    返回：无。
    异常：缺方法即断言失败。
    副作用：无。
    """
    expected = {
        "bars",
        "snapshot",
        "pool",
        "indicators",
        "moneyflow",
        "valuation",
        "hi_lo_52w",
        "close_on",
    }
    base_module = inspect.getmodule(TraderBase)
    assert base_module is not None
    dataport = getattr(base_module, "DataPort", None)
    assert dataport is not None, "stockgroup.traders.base 未定义 DataPort 协议"
    declared = set(dir(dataport))
    missing = expected - declared
    assert not missing, f"DataPort 缺少方法：{sorted(missing)}"

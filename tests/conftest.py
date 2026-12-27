"""测试公共入口：黄金值目录定位、加载与金额断言辅助。

本文件只依赖标准库，不导入 stockgroup 包，保证黄金值自检用例
在实现尚未落地时也能独立运行。

功能：提供 GOLDEN_DIR 常量、load_golden 加载函数与 session 级黄金值夹具。
副作用：无（只读磁盘上的 tests/golden/*.json）。
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

# 黄金值目录：tests/golden，放带日期的钉死验收值
GOLDEN_DIR: Path = Path(__file__).resolve().parent / "golden"


def load_golden(as_of: str) -> dict[str, Any]:
    """加载指定交易日的黄金值文件。

    功能：读取 tests/golden/golden_<YYYYMMDD>.json 并返回其字典内容。
    参数：
        as_of: 交易日，紧凑格式 YYYYMMDD，与文件名日期段一致。
    返回：
        黄金值字典；键名与契约一致（accounts/tier/funnel 等）。
    异常：
        FileNotFoundError: 当日黄金值文件不存在时抛出，提示补黄金值而不是放宽断言。
        ValueError: 文件名中的日期与入参不一致时抛出（防止错读邻近日期）。
    副作用：无（只读文件）。
    """
    compact = as_of.replace("-", "")
    path = GOLDEN_DIR / f"golden_{compact}.json"
    if not path.is_file():
        raise FileNotFoundError(f"缺少黄金值文件：{path}")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    recorded = str(data.get("as_of", "")).replace("-", "")
    if recorded != compact:
        raise ValueError(
            f"黄金值文件日期不符：{path} 记录 as_of={data.get('as_of')!r}，请求 {as_of!r}"
        )
    return data


def cents_to_decimal(amount_cents: int) -> Decimal:
    """把整数分换算成两位小数的 Decimal 元金额。

    功能：供断言消息展示与黄金值比对使用，全程 Decimal，不经过 float。
    参数：
        amount_cents: 整数分金额。
    返回：
        精确到两位小数的 Decimal 元金额。
    异常：
        TypeError: 入参不是 int 时抛出（float 会静默丢精度）。
    副作用：无（纯函数）。
    """
    if not isinstance(amount_cents, int):
        raise TypeError(f"分金额必须是 int，收到 {type(amount_cents).__name__}")
    return (Decimal(amount_cents) / Decimal(100)).quantize(Decimal("0.01"))


@pytest.fixture(scope="session")
def golden_1203() -> dict[str, Any]:
    """2026-12-03 黄金值（SC-001/SC-002 的验收基准）。

    功能：session 级夹具，供跨文件共用 12-03 的钉死验收值。
    参数：无。
    返回：黄金值字典。
    异常：黄金值文件缺失或日期不符时抛出。
    副作用：无（只读）。
    """
    return load_golden("20261203")


@pytest.fixture(scope="session")
def golden_1204() -> dict[str, Any]:
    """2026-12-04 黄金值（最近一日全流程的验收基准）。

    功能：session 级夹具，供跨文件共用 12-04 的钉死验收值。
    参数：无。
    返回：黄金值字典。
    异常：黄金值文件缺失或日期不符时抛出。
    副作用：无（只读）。
    """
    return load_golden("20261204")

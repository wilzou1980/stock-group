"""W278 补丁用例：`snapshot_etf` 表头放行 pct_chg/as_of（18 列新格式）。

功能：
    钉住 2026-12-20 W278 补丁：上游 2026-12-16 起把 `snapshot_etf_*.csv`
    由 16 列改为 18 列（末尾追加 `pct_chg`、`as_of`），`snapshot_etf` 的
    `HubDatasetSpec` 用 `header_extra` 登记这两列——只放行表头校验、不进
    插入语句。同时证明：旧 16 列格式仍通过、未登记的新列仍被拒。

参数：无（pytest 收集）。

返回：无。

异常：断言失败即 AssertionError。

副作用：
    只在 tmp_path 下建临时 CSV，不碰真实 `data/` 与 `data_hub/`。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from stockgroup.data import contracts, ingest_hub
from stockgroup.data.ingest_hub import ContractError, HubDatasetSpec

# 16 列旧表头（20261106~20261201 实测）
_HEADER_16: tuple[str, ...] = (
    "code",
    "name",
    "last",
    "prev_close",
    "open",
    "high",
    "low",
    "vol",
    "amount",
    "turnover_rate",
    "vol_ratio",
    "amplitude",
    "float_mv",
    "total_mv",
    "pb",
    "is_suspended",
)

# 18 列新表头（20261202 起实测）：主表 16 列 + 末尾 pct_chg、as_of
_HEADER_18: tuple[str, ...] = _HEADER_16 + ("pct_chg", "as_of")

# 一行数据：18 列时末尾两列为涨跌幅与日期
_ROW_16: str = (
    "512480,半导体ETF国联安,0.853,0.837,0.848,0.865,0.832,1542066600.0,,,,3.94,,,,0"
)
_ROW_18: str = _ROW_16 + ",1.91,2026-12-02"


def _spec() -> HubDatasetSpec:
    """取 `snapshot_etf` 的数据集规格。

    功能：按短名从模块内部的规格注册表 `_ALL_SPECS` 里找到 `snapshot_etf`，
    避免测试把规格对象重复写一份。

    参数：无。

    返回：`short == "snapshot_etf"` 的 `HubDatasetSpec`。

    异常：`LookupError`: 规格表里找不到时抛出。

    副作用：无。
    """
    for spec in ingest_hub._ALL_SPECS:
        if spec.short == "snapshot_etf":
            return spec
    raise LookupError("未找到 snapshot_etf 规格")


def test_18列新表头通过校验且pct_chg_as_of不落库(tmp_path: Path) -> None:
    """18 列（含 pct_chg/as_of）能通过表头校验，且这两列只放行、不写库。"""
    spec = _spec()
    path = tmp_path / "snapshot_etf_20261202.csv"
    path.write_text(
        ",".join(_HEADER_18) + "\n" + _ROW_18 + "\n", encoding="utf-8", newline="\n"
    )
    rows = list(ingest_hub._iter_rows(path, spec))
    assert len(rows) == 1
    assert set(rows[0]) == set(_HEADER_18)
    # 只放行表头校验：两列不在 mapping 源列里（不进插入语句）
    mapped = {src for src, _dst, _kind in spec.mapping}
    assert "pct_chg" not in mapped
    assert "as_of" not in mapped
    # 但已知列包含它们；2027-01-04 起另新增 outer_vol/inner_vol 两列（W329），也登记为已知列
    assert set(spec.known_columns) == set(_HEADER_18) | set(
        contracts.SNAPSHOT_OUTER_INNER_COLUMNS
    )
    assert set(spec.known_columns) - set(_HEADER_18) == set(
        contracts.SNAPSHOT_OUTER_INNER_COLUMNS
    )


def test_16列旧格式仍通过(tmp_path: Path) -> None:
    """16 列旧格式（20261106~20261201）仍通过表头校验。"""
    spec = _spec()
    path = tmp_path / "snapshot_etf_20261201.csv"
    path.write_text(
        ",".join(_HEADER_16) + "\n" + _ROW_16 + "\n", encoding="utf-8", newline="\n"
    )
    rows = list(ingest_hub._iter_rows(path, spec))
    assert len(rows) == 1
    assert set(rows[0]) == set(_HEADER_16)


def test_未登记的新列仍被拒(tmp_path: Path) -> None:
    """反向对照：未登记的列仍造成 ContractError（放行只针对这两列）。"""
    spec = _spec()
    path = tmp_path / "snapshot_etf_20261203.csv"
    path.write_text(
        ",".join(_HEADER_18 + ("bogus_col",)) + "\n" + _ROW_18 + ",9.9\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ContractError, match="未登记的列"):
        list(ingest_hub._iter_rows(path, spec))

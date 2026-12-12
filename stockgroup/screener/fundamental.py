"""财务判据 F1~F4：扣非净利润、单季扣非同比、ROE、现金流净利润比。

功能：
    只负责 F1~F4 四项的判定与缺失列登记。取数一律走 `DataPort.indicators()`，
    **不读 derived 文件、不建 code→row 索引**——期次由 `port_impl._latest_derived_row()`
    按 `period` 取最大者，筛选侧看不到期次，也就不可能取错期。

参数：无（本模块只定义函数）。
返回：无。
异常：无（缺数据一律 False + 记 missing，不抛）。
副作用：无（纯函数）。

依据：`screen-contracts.md` §4.1（F1~F4 判据）；
      `docs/架构/筛选模块设计_20261210.md` §4.2。
"""

from __future__ import annotations

from typing import Any

from stockgroup import config
from stockgroup.screener.types import to_decimal

# F4 要求的现金流净利润比状态取值：只有「正常」才可能通过，其余（净利润为负等）一律不通过
CF_STATUS_NORMAL: str = "正常"


def judge_fundamental(
    ind: dict[str, Any] | None,
) -> tuple[tuple[bool, bool, bool, bool], tuple[str, ...]]:
    """判定一只票的 F1~F4 四项财务判据。

    功能：
        按契约 §4.1 逐项判定，四项互不短路——即使 F1 不过也要把 F2~F4 算完，
        这样 `missing` 才是完整的「缺哪列」，而不是「第一处缺失」。

        **不返回 Decimal 或金额**：本模块只回答过与不过，金额单位（万元/元/分）
        因此在筛选侧完全不存在，避免三套口径混淆（设计文档 §4.1）。

    参数：
        ind: `DataPort.indicators()` 的返回值；为 `None` 时四项全 False。

    返回：
        `((f1, f2, f3, f4), missing)`，`missing` 为缺失列名的保序元组。

    异常：
        无。缺列按 fail-closed 判 False 并记入 `missing`。

    副作用：无（纯函数）。
    """
    # indicators() 整个缺失：四项都无法判，记一个来源名而不是四个列名
    if ind is None:
        return (False, False, False, False), ("indicators",)

    missing: list[str] = []

    # F1：扣非净利润（年初至今）为正
    np_kcf = to_decimal(ind.get("np_kcf_ytd"))
    if np_kcf is None:
        missing.append("np_kcf_ytd")
    f1 = np_kcf is not None and np_kcf > 0

    # F2：单季扣非为正 且 同比为正，两列缺任一即不通过
    deduct_q = to_decimal(ind.get("deduct_q"))
    deduct_qoq = to_decimal(ind.get("deduct_qoq"))
    if deduct_q is None:
        missing.append("deduct_q")
    if deduct_qoq is None:
        missing.append("deduct_qoq")
    f2 = (
        deduct_q is not None
        and deduct_qoq is not None
        and deduct_q > 0
        and deduct_qoq > 0
    )

    # F3：加权 ROE 不低于阈值（契约写 ≥，实现照 ≥，不保留严格大于开关）
    roe_w = to_decimal(ind.get("roe_w"))
    if roe_w is None:
        missing.append("roe_w")
    f3 = roe_w is not None and roe_w >= config.FUNDAMENTAL_ROE_MIN

    # F4：现金流净利润比状态为「正常」且比值不低于阈值
    cf_status = str(ind.get("cf_to_np_status") or "").strip()
    cf_to_np = to_decimal(ind.get("cf_to_np"))
    if not cf_status:
        missing.append("cf_to_np_status")
    if cf_to_np is None:
        missing.append("cf_to_np")
    f4 = (
        bool(cf_status)
        and cf_status == CF_STATUS_NORMAL
        and cf_to_np is not None
        and cf_to_np >= config.FUNDAMENTAL_CF_TO_NP_MIN
    )

    return (f1, f2, f3, f4), tuple(missing)


# 本模块对外导出的名字
__all__ = ["CF_STATUS_NORMAL", "judge_fundamental"]

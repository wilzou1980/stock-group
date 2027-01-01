"""筛选模块的纯数据类型与公共转换函数：三档计数、逐只判定、筛选结果。

功能：
    只声明数据结构与一个十进制转换函数，不含任何业务判断，不 import csv /
    sqlite3，不读文件、不 print。`to_decimal()` 放这里而不是某个判据组，是因为
    `fundamental.py` 与 `money_tech.py` 都要用它，放任一侧会让另一侧跨组依赖，
    破坏契约 §四 按取数路由分组的边界（设计文档 §十 已定此处置）。

参数：无（本模块只定义类型与函数）。
返回：无。
异常：无（`to_decimal` 对坏值返回 None，不抛）。
副作用：无（导入时不建连接、不读文件）。

依据：`screen-contracts.md` §二（数据结构）、§五（分档）；
      `docs/架构/筛选模块设计_20261210.md` §二与 §十。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

# 档位字面量：全模块只准用这四个常量，禁止散写 "A"/"B"/"C"/"D"
TIER_A: str = "A"
# B 档：F 全过 + M 过 2 项以上 + P 任一项
TIER_B: str = "B"
# C 档：F 全过 + M 过 2 项以上（不看 P）
TIER_C: str = "C"
# D 档：其余全部，含 M1 不可判的整只
TIER_D: str = "D"
# 四档固定顺序：计数数组、明细排序、JSON 字段都按这个顺序
TIERS: tuple[str, str, str, str] = (TIER_A, TIER_B, TIER_C, TIER_D)

# M1 三支字面量：与 config.M1_MODE_FULL/LITE/NONE 同值，这里只做本地别名
M1_FULL: str = "full"
# lite：Wind 20 日空、改用东财 20 日兜底
M1_LITE: str = "lite"
# none：20 日无源 / 停牌 / 当日或 5 日缺，M1 不可判
M1_NONE: str = "none"

# 已知板块取值：`board` 不在此集合内即计入 board_other（设计文档 §6.3）
KNOWN_BOARDS: frozenset[str] = frozenset({"沪主板", "深主板", "创业板", "科创"})


def to_decimal(raw: Any) -> Decimal | None:
    """把 CSV / 快照里的原始值转成 `Decimal`，坏值一律返回 `None`。

    功能：
        筛选侧取到的金额、比率全是字符串（`moneyflow()` 是万元字符串、
        `snapshot()` 的 `vol_ratio`/`turnover_rate` 是比率字符串）。本函数是
        全模块**唯一**的转换入口，避免各处各写一套 `float()` 或 `Decimal()`
        造成精度与空值语义不一致。

        **永不返回 `Decimal(0)`**：空串、`None`、`'--'`、非数字文本全部返回
        `None`，由调用方显式 `is not None` 判断。这条是契约 §二 明令禁止
        `fillna(0)` 的落实——把「没有数据」静默当 0 会让判据把「缺数据」
        与「值为零」混为一谈。

    参数：
        raw: 原始值，可能是 `str`、`int`、`Decimal` 或 `None`。

    返回：
        `Decimal`；无法解析为有限十进制数时返回 `None`。

    异常：
        无。`InvalidOperation` 与 `ValueError` 在内部捕获后转成 `None`。

    副作用：无（纯函数）。
    """
    if raw is None:
        return None
    # 先转 str 再 strip：CSV 读出来的空串与空白都必须按「无值」处理
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    # 非有限数（NaN / Infinity）对判据毫无意义，按无值处理
    if not value.is_finite():
        return None
    return value


@dataclass(slots=True)
class TierCount:
    """一套口径的四档计数。

    功能：
        `main` 与 `east` 两套口径**共用**这个类，字段名完全相同，从结构上消除
        「两套口径字段不一致」的可能（契约 S-7 因此是构造性成立）。

    参数：见下列字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    # A 档只数：F 全过 + M 全过 3 项 + (P1 or P2)
    tier_a: int
    # B 档只数：F 全过 + M 过 2 项以上 + P 任一项
    tier_b: int
    # C 档只数：F 全过 + M 过 2 项以上
    tier_c: int
    # D 档只数：其余全部，含 M1 不可判的整只
    tier_d: int

    @property
    def total(self) -> int:
        """四档合计。

        功能：真加四个字段，不取最后一次赋值，也不另存一份合计（避免两个数不一致）。
        参数：无。
        返回：四档只数之和。
        异常：无。
        副作用：无。
        """
        return self.tier_a + self.tier_b + self.tier_c + self.tier_d

    def as_dict(self) -> dict[str, int]:
        """转成 `cli-contracts.md` 命令 7 期望的 `{"A","B","C","D","sum"}`。

        功能：给 `screen_<d>.json` 与 stdout 提供同一份计数视图。
        参数：无。
        返回：五个键的字典，`sum` 由 `total` 派生。
        异常：无。
        副作用：无。
        """
        return {
            TIER_A: self.tier_a,
            TIER_B: self.tier_b,
            TIER_C: self.tier_c,
            TIER_D: self.tier_d,
            "sum": self.total,
        }


@dataclass(slots=True)
class StockJudgement:
    """一只票的十判据结果与两套档位。

    功能：
        `m1` 与 `m1_east` 是**三态**（`bool | None`）：`None` 表示「该项没有可判值」，
        与「判为 False（有值但不满足）」是两件事，直接影响能否进 A/B/C。
        其余八个判据都是二元，缺数据即 `False` + 记入 `missing`。

    参数：见下列字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    # 6 位股票代码
    code: str
    # 股票名称，取自可交易池行
    name: str
    # 板块：沪主板 / 深主板 / 创业板 / 科创 / 其他
    board: str
    # 当日收盘价（分），取 snapshot 的 last_cents；与涨跌停判定同源
    close_cents: int | None
    # F1：扣非净利润为正
    f1: bool
    # F2：单季扣非为正且同比为正
    f2: bool
    # F3：加权 ROE 不低于阈值
    f3: bool
    # F4：现金流净利润比正常且不低于阈值
    f4: bool
    # M1：当日与 5 日与 20 日主力净额同为正；None 表示不可判
    m1: bool | None
    # M2：量比不低于 1
    m2: bool
    # M3：换手率落在闭区间内
    m3: bool
    # P1：收盘价高于 20 日均线
    p1: bool
    # P2：收盘价高于 60 日均线
    p2: bool
    # P3：距 52 周最高价的跌幅不超过阈值
    p3: bool
    # M1 的 20 日取源结果：full / lite / none
    m1_mode: str
    # 对照口径的 M1（固定东财 20 日）；None 表示不可判
    m1_east: bool | None
    # 主口径档位
    tier_main: str
    # 对照口径档位
    tier_east: str
    # 当日是否涨停（只记不改档）
    is_limit_up: bool
    # 当日是否跌停（只记不改档）
    is_limit_down: bool
    # 缺失列名，保序去重；空元组表示十判据都有可判值
    missing: tuple[str, ...] = ()

    @property
    def f_all(self) -> bool:
        """F1~F4 是否全过（契约 §五 的 `fAll`）。

        功能：分档的第一道门，四项全过才可能进 A/B/C。
        参数：无。
        返回：四项的合取。
        异常：无。
        副作用：无。
        """
        return self.f1 and self.f2 and self.f3 and self.f4

    @property
    def m_pass(self) -> int:
        """主口径 M1~M3 过几项（0~3）。

        功能：
            `m1 is None` 按 0 计入（fail-closed）。**注意**：`m_pass == 2` 因此可能是
            「M2+M3 过、M1 无数据」，这种票必须靠 `m1_known` 拦在 A/B/C 之外——
            `m_pass` 单独看不出这件事。

        参数：无。
        返回：0 到 3 的整数。
        异常：无。
        副作用：无。
        """
        return int(self.m1 is True) + int(self.m2) + int(self.m3)

    @property
    def m_pass_east(self) -> int:
        """对照口径 M1~M3 过几项。

        功能：与 `m_pass` 同构，只把 M1 换成东财口径的 `m1_east`。
        参数：无。
        返回：0 到 3 的整数。
        异常：无。
        副作用：无。
        """
        return int(self.m1_east is True) + int(self.m2) + int(self.m3)

    @property
    def p_any(self) -> bool:
        """P1~P3 任一项（契约 §五 的 `pAny`），供 B 档使用。

        功能：B 档要求技术面至少有一项成立，三项任一即可。
        参数：无。
        返回：三项的析取。
        异常：无。
        副作用：无。
        """
        return self.p1 or self.p2 or self.p3

    @property
    def p_short(self) -> bool:
        """P1 或 P2（契约 §五 A 档的 `(P1 or P2)`）。

        功能：
            A 档**只看 P1/P2**，不含 P3。用户 2026-12-11 拍板、契约 §五 已固化：
            `300908 中炬食品` 这类 `m_pass==3` 但 `P1/P2/P3 = F/F/T` 的票黄金档是 B，
            用 `p_any` 会错升 A。

        参数：无。
        返回：P1 与 P2 的析取。
        异常：无。
        副作用：无。
        """
        return self.p1 or self.p2

    @property
    def m1_known(self) -> bool:
        """主口径 M1 是否有可判值。

        功能：
            正确写法是 `self.m1 is not None`——直接看判据本身有没有值。
            **不是** `m1_mode != M1_NONE`：`m1_mode` 记的是「20 日该用哪一源」，
            而 12-07~12-11 东财 20/60 日整列空、脚本走 `lite_no20src` 时，
            `m1_mode` 仍记 `lite` 但 M1 一个可用源都没有（实测 366/295/426/6/455 只）。

        参数：无。
        返回：`m1` 非 None 时为 True。
        异常：无。
        副作用：无。
        """
        return self.m1 is not None

    @property
    def m1_east_known(self) -> bool:
        """对照口径 M1 是否有可判值。

        功能：
            闸门是「东财 20 日非空」且当日与 5 日两列也要有值（M1 是三列同时 > 0）。
            与 `m1_mode` 无关——`main` 口径看 Wind 优先，`east` 口径不看 Wind。

        参数：无。
        返回：`m1_east` 非 None 时为 True。
        异常：无。
        副作用：无。
        """
        return self.m1_east is not None


@dataclass(slots=True)
class ScreenResult:
    """一次筛选的完整结果。

    功能：
        `rows` 是逐只明细的唯一天然来源，四档计数与 `m1_mode` 三段计数都可由它
        反查；`pool` 只有一个字段，两套口径共用，从结构上排除「两套 pool 不同」。

    参数：见下列字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    # 截止日，'YYYY-MM-DD'
    as_of: str
    # 可交易池只数（tradable==1 过滤后）
    pool: int
    # 主口径四档计数
    main: TierCount
    # 对照口径四档计数
    east: TierCount
    # m1_mode=full 的只数
    m1_mode_full: int
    # m1_mode=lite 的只数（2026-12-31 起无 lite 支，字段保留只为旧 JSON 兼容、恒 0）
    m1_mode_lite: int
    # m1_mode=none 的只数（两成因之和）
    m1_mode_none: int
    # none 成因①：停牌
    m1_mode_none_suspended: int
    # none 成因②：两源 20 日皆空
    m1_mode_none_no_source: int
    # board 不在四个已知板块内的只数（可交易池内）
    board_other: int
    # 逐只明细，长度必须等于 pool
    rows: list[StockJudgement]
    # 当日是否 Wind 缺失期（口径 B；2026-12-31 起新增，只供自检与落盘说明用）
    wind_missing: bool = False

    @property
    def m1_mode_total(self) -> int:
        """M1 两支合计，S-3 用它比 pool。

        功能：`full + lite + none` 必须等于 `pool`，否则取数或计数有 bug。
        2026-12-31 起 `lite` 恒 0，等价于契约 S-3 的 `full + none == pool`。
        参数：无。
        返回：三支只数之和。
        异常：无。
        副作用：无。
        """
        return self.m1_mode_full + self.m1_mode_lite + self.m1_mode_none

    @property
    def m1_mode_none_split_total(self) -> int:
        """none **两**成因合计，必须等于 `m1_mode_none`。

        功能：
            两成因（停牌 / 两源 20 日皆空）的处置完全不同：前者当天本来就不能买，
            后者是数据缺口、要补齐 20 日主力净额。契约 §二 登记的就是这两个计数字段，
            且 §4.2 已明文驳回第三个成因字段（2026-12-11 裁决），故本属性只加两项。

        参数：无。
        返回：两成因只数之和。
        异常：无。
        副作用：无。
        """
        return self.m1_mode_none_suspended + self.m1_mode_none_no_source


# 本模块对外导出的名字
__all__ = [
    "KNOWN_BOARDS",
    "M1_FULL",
    "M1_LITE",
    "M1_NONE",
    "TIERS",
    "TIER_A",
    "TIER_B",
    "TIER_C",
    "TIER_D",
    "ScreenResult",
    "StockJudgement",
    "TierCount",
    "to_decimal",
]

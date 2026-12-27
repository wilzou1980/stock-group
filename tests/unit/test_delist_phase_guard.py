"""退市整理标记守卫：delist_phase 是标记列，不是布尔列。

功能：守住 `spec.md` FR-010 / FR-069 与 `contracts/csv-contracts.md:60` 的剔除口径。
      `delist_phase` 取值是**字符串标记**，`'0'` 表示「未进入退市整理」，`'1'` 表示
      「已进入退市整理」。**字符串 `'0'` 在 Python 里是真值**，所以
      `if str(item.get("delist_phase", "") or "").strip(): continue` 这种「判真值」
      写法会把 4,604 只正常票与 2 只退市整理股一起剔光，候选池归零且不报错。
      本组用例把这个语义钉死，并用 2026-12-04 的真实池分布做前置守卫。

参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：无（全部内存构造，不读 CSV、不碰 data/stockgroup.db）。

契约行号索引（本文件所有「契约 :NNN」均指
specs/001-stockgroup-pipeline/contracts/trader-contracts.md）：
  :461   R_S 剔除行：`delist_phase == 1` 或名称以「退」结尾
data-model.md:362   可交易池 6 列含 delist_phase
data-model.md:395   12-04 实测：rows 4606、delist_phase_count 2、codes ["002731","301139"]
csv-contracts.md:60 universe.csv 只有 5 列，delist_phase 只在 data_hub 版本
spec.md:126        FR-010 可交易池 = 全部 − st=1 − delist_phase=1
spec.md:201        FR-069 池构建顺序：剔前缀 → 剔 st → 剔 delist_phase

数据来源说明：12-04 的真实 universe CSV 不在本仓库（`data_hub/` 未入库，
`D:\\AI文档\\BOT` 只读且不读），因此第④条按 `data-model.md:395` 记载的实测分布
（4,606 行、`delist_phase_count 2`、代码 `002731` 与 `301139`）合成等价样本，
断言的是「过完 delist 门之后剩 4,604 只」这一契约结论，不是复刻文件字节。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from stockgroup.traders.leftlong import LeftLongTrader
from stockgroup.traders.rightlong import RightLongTrader

# 复盘日：12-04 是周五，与契约验收日一致
AS_OF: date = date(2026, 12, 4)

# 12-04 真实池的三个实测数字（data-model.md:395）
UNIVERSE_ROWS: int = 4606
DELIST_PHASE_CODES: tuple[str, ...] = ("002731", "301139")
EXPECTED_SURVIVORS: int = UNIVERSE_ROWS - len(DELIST_PHASE_CODES)

# 右长需要的最少根数（config.RIGHTLONG_MIN_BARS = 130）
RIGHTLONG_BARS: int = 130

# 价格刻度（分）：全部构造价都用整数分，避免 float
_PRICE: int = 1000
_HIGH: int = 1010
_LOW: int = 990
_VOL: int = 100


class PoolData:
    """可配置可交易池的数据端口：只为选股的池过滤段提供输入。

    功能：实现 `DataPort` 的八个方法，其中 `pool()` 返回用例给定的池行、
          `bars()` / `hi_lo_52w()` / `valuation()` 返回「能过全部后续门」的构造数据，
          使候选数量直接反映池过滤（含 delist_phase 门）的结果。
    参数：
        rows: 可交易池行，每行含 code/name/st/delist_phase。
        bars_by_code: 代码到日 K 的映射（缺省时用共享样本）。
    返回：无。
    异常：无。
    副作用：无（全内存）。
    """

    def __init__(
        self,
        rows: list[dict[str, Any]],
        bars_by_code: dict[str, list[dict[str, Any]]] | None = None,
        hi_lo: tuple[int, int] | None = None,
        valuation: dict[str, Any] | None = None,
    ) -> None:
        """保存池行与各门需要的构造数据。

        功能：记录用例给的数据，供后续方法返回。
        参数：
            rows: 池行。
            bars_by_code: 代码到日 K 的映射；给 None 时所有代码共用同一份样本。
            hi_lo: 52 周高低价（分）；给 None 时用共享样本推得。
            valuation: 估值字典；给 None 时用默认的低分位样本。
        返回：无。
        异常：无。
        副作用：无。
        """
        self._rows = rows
        self._bars_by_code = bars_by_code or {}
        self._hi_lo = hi_lo
        self._valuation = valuation if valuation is not None else {"pe_pct_5y": "10"}

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """返回可交易池行。

        功能：按契约 DataPort.pool 语义返回当日池。
        参数：
            as_of: 复盘日（未使用）。
        返回：
            池行列表。
        异常：无。
        副作用：无。
        """
        return self._rows

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """返回该代码的日 K。

        功能：默认返回共享的 130 根样本；`bars_by_code` 给了该代码时优先用它。
        参数：
            code: 股票代码。
            as_of: 截止日（未使用）。
            count: 请求根数（未使用，直接返回全量）。
        返回：
            日 K 列表（升序，末根为当日）。
        异常：无。
        副作用：无。
        """
        if code in self._bars_by_code:
            return self._bars_by_code[code]
        return _shared_bars()

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """返回 52 周最高最低价。

        功能：默认返回 (1000, 900)，使 `dist = last/hi − 1 == 0` 通过右长 L5 门。
        参数：
            code: 股票代码。
            as_of: 复盘日（未使用）。
        返回：
            (最高价, 最低价) 分。
        异常：无。
        副作用：无。
        """
        return self._hi_lo if self._hi_lo is not None else (_PRICE, 900)

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """返回估值分位。

        功能：默认返回 PE 5 年分位 10%，通过左长①门（≤15%）。
        参数：
            code: 股票代码。
            as_of: 复盘日（未使用）。
        返回：
            估值字典。
        异常：无。
        副作用：无。
        """
        return self._valuation

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：选股段不消费快照。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """返回构造的正数 PE(TTM)。

        功能：右长池过滤链含「剔 PE 缺失或 PE ≤ 0」（FR-069），本假端口
              返回正数 `pe_ttm`，使候选数量只反映池过滤的结果。
        参数：
            code: 股票代码。
            as_of: 复盘日（未使用）。
        返回：
            含 `pe_ttm` 的指标字典。
        异常：无。
        副作用：无。
        """
        return {"pe_ttm": "10"}

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """假实现：选股段不消费资金流。

        功能：满足协议。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None

    def industry(self, code: str, as_of: str) -> str | None:
        """假实现：不提供行业归属。

        功能：满足 `DataPort` 协议（同板块判据按「无行业」处理）。
        参数：
            code: 股票代码。
            as_of: 复盘日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        del code, as_of
        return None

    def close_on(self, code: str, day: str) -> int | None:
        """假实现：选股段不消费历史收盘。

        功能：满足协议。
        参数：
            code: 股票代码。
            day: 交易日。
        返回：
            None。
        异常：无。
        副作用：无。
        """
        return None


# 共享的右长样本：130 根定幅日 K，能通过右长全部五道门（含 W269 ③ 量能关）。
# 突破首日由 `_volume_ratio` 的口径反推：倒推 `high >= brk` 一直走到
# `floor_index = 130 − 60 = 70` 为止，故首日恒为下标 71；该根量能必须 ≥ 130
# （_VOL × 1.3），取 200 使量比 = 200/100 = 2.00，稳过 ③ 关。
# ②⑤ 因 last(=1000) >= hi_lo_52w(=1000) 记为「已创 52 周新高」而豁免，
# ④ above5 = (1000/1010 − 1)×100 = −0.99 个百分点，未超 5.0。
_RIGHTLONG_BREAKOUT_INDEX: int = RIGHTLONG_BARS - 59
_RIGHTLONG_BREAKOUT_VOL: int = 200
_RIGHTLONG_SAMPLE: list[dict[str, Any]] = [
    {
        "open_cents": _PRICE,
        "high_cents": _HIGH,
        "low_cents": _LOW,
        "close_cents": _PRICE,
        "vol": _RIGHTLONG_BREAKOUT_VOL if _index == _RIGHTLONG_BREAKOUT_INDEX else _VOL,
    }
    for _index in range(RIGHTLONG_BARS)
]


def _shared_bars() -> list[dict[str, Any]]:
    """返回 130 根右长样本日 K。

    功能：所有代码共用同一份样本，避免 4,606 只各造一份。
    参数：无。
    返回：
        日 K 列表。
    异常：无。
    副作用：无。
    """
    return _RIGHTLONG_SAMPLE


def _leftlong_bars() -> list[dict[str, Any]]:
    """构造能通过左长五门的 60 根日 K。

    功能：
        峰值在第 21 根（下标 20，收盘 1000 分），其后一路下行到 550 分、
        当日收到 600 分（回撤 −40%）；峰值前 20 根量能 500 手、
        最后 30 根缩到 100 手，两套缩量比都远大于 0.40；当日收盘与最低价
        双双突破前 10 个交易日的最低价低点。日期每根跨 3 个自然日，
        保证「距最高收盘日 ≥ 90 个自然日」成立。

    参数：无。
    返回：
        日 K 列表（升序，末根为当日）。
    异常：无。
    副作用：无。
    """
    start = date(2026, 6, 1)
    bars: list[dict[str, Any]] = []
    bar: dict[str, Any]
    for index in range(60):
        day = (start + timedelta(days=index * 3)).isoformat()
        if index < 20:
            bar = {
                "open_cents": 900,
                "high_cents": 905,
                "low_cents": 895,
                "close_cents": 900,
            }
            vol = 500
        elif index == 20:
            bar = {
                "open_cents": 1000,
                "high_cents": 1005,
                "low_cents": 995,
                "close_cents": 1000,
            }
            vol = 500
        elif index < 30:
            bar = {
                "open_cents": 900,
                "high_cents": 905,
                "low_cents": 895,
                "close_cents": 900,
            }
            vol = 500
        elif index < 59:
            bar = {
                "open_cents": 550,
                "high_cents": 555,
                "low_cents": 540,
                "close_cents": 550,
            }
            vol = 100
        else:
            # 当日：收盘与最低价双双突破前 10 日低点
            bar = {
                "open_cents": 595,
                "high_cents": 605,
                "low_cents": 595,
                "close_cents": 600,
            }
            vol = 100
        bar["trade_date"] = day
        bar["vol"] = vol
        bars.append(bar)
    return bars


def _row(code: str, delist_phase: str, st: int = 0) -> dict[str, Any]:
    """构造一行池数据。

    功能：把用例关心的三个字段显式写出，其余字段给中性值。
    参数：
        code: 6 位股票代码。
        delist_phase: 退市整理标记，`'0'` / `'1'` / `''`。
        st: ST 标记，0 或 1。
    返回：
        池行字典。
    异常：无。
    副作用：无。
    """
    return {
        "code": code,
        "name": f"样本{code}",
        "market": "深市",
        "board": "深主板",
        "st": st,
        "delist_phase": delist_phase,
    }


def _rightlong_codes(rows: list[dict[str, Any]]) -> list[str]:
    """跑右长选股并返回候选代码集合。

    功能：把「候选数量」这一可观测结果作为 delist_phase 门的判据。
    参数：
        rows: 池行。
    返回：
        候选代码列表。
    异常：无。
    副作用：无。
    """
    trader = RightLongTrader()
    return [item.code for item in trader.scan_candidates(AS_OF, PoolData(rows))]


def _leftlong_codes(rows: list[dict[str, Any]]) -> list[str]:
    """跑左长选股并返回候选代码集合。

    功能：与 `_rightlong_codes` 同口径，用于左长侧的 delist_phase 门。
    参数：
        rows: 池行。
    返回：
        候选代码列表。
    异常：无。
    副作用：无。
    """
    trader = LeftLongTrader()
    # 左长需要逐只的日 K：所有代码共用同一份样本实例，避免 4,606 只各造一份
    sample = _leftlong_bars()
    data = PoolData(rows, bars_by_code={str(row["code"]): sample for row in rows})
    return [item.code for item in trader.scan_candidates(AS_OF, data)]


@pytest.mark.parametrize("plugin", [RightLongTrader, LeftLongTrader])
@pytest.mark.parametrize("flag", ["0", ""])
def test_delist_phase_zero_and_blank_are_kept(plugin: type, flag: str) -> None:
    """`delist_phase` 为 `'0'` 或 `''` 时必须保留，不得当作退市整理股剔除。

    功能：
        契约口径是「`delist_phase == 1` 才剔」（契约 :461、spec.md:126）。
        `'0'` 与 `''` 都表示未进入退市整理，必须通过。这一条直接钉住
        「字符串 `'0'` 是真值」这个陷阱：判真值的写法会把它剔掉。

    参数：
        plugin: 被测插件类。
        flag: 池里的 delist_phase 取值。
    """
    rows = [_row("600036", flag)]
    codes = (
        _leftlong_codes(rows) if plugin is LeftLongTrader else _rightlong_codes(rows)
    )
    assert codes == ["600036"], (
        f"delist_phase={flag!r} 应被保留（契约 :461 只剔 delist_phase == 1），"
        f"实际候选={codes}——判真值的写法会把 '0' 也剔掉"
    )


@pytest.mark.parametrize("plugin", [RightLongTrader, LeftLongTrader])
def test_delist_phase_one_is_removed(plugin: type) -> None:
    """`delist_phase` 为 `'1'` 时必须剔除（已进入退市整理）。

    功能：反向守卫，证明过滤没有退化成「一律保留」。
    参数：
        plugin: 被测插件类。
    """
    rows = [_row("600036", "1")]
    codes = (
        _leftlong_codes(rows) if plugin is LeftLongTrader else _rightlong_codes(rows)
    )
    assert codes == [], f"delist_phase='1' 必须剔除（契约 :461），实际候选={codes}"


@pytest.mark.parametrize("plugin", [RightLongTrader, LeftLongTrader])
def test_candidate_pool_is_not_emptied_by_delist_phase(plugin: type) -> None:
    """前置守卫：12-04 真实池过完 delist_phase 门必须剩 4,604 只，不是 0 只。

    功能：
        这是本组用例的核心。`data-model.md:395` 记载 12-04 实测
        `rows 4606`、`delist_phase_count 2`、`delist_phase_codes ["002731","301139"]`。
        若实现把 `'0'` 判成真值，4,604 只会被整池剔光、候选池归零且**不报错**，
        下游只会看到「今天没票」，属于最难发现的一类静默失败。
        因此这里断言候选池 `> 0` 且恰好等于 4,604。

    参数：
        plugin: 被测插件类。
    """
    rows = [_row(f"6{index:05d}", "0") for index in range(UNIVERSE_ROWS - 2)]
    rows.extend(_row(code, "1") for code in DELIST_PHASE_CODES)
    assert len(rows) == UNIVERSE_ROWS, "构造的池行数必须等于 12-04 实测的 4,606"

    codes = (
        _leftlong_codes(rows) if plugin is LeftLongTrader else _rightlong_codes(rows)
    )
    survivors = set(codes)
    for code in DELIST_PHASE_CODES:
        assert code not in survivors, (
            f"退市整理股 {code} 必须被剔除（契约 :461），实际出现在候选里"
        )
    assert len(codes) > 0, (
        "候选池被 delist_phase 门整池剔光（实际 0 只）——"
        "字符串 '0' 被判成了真值，这就是 2026-12-06 修掉的那个缺陷的复发形态"
    )
    assert len(codes) == EXPECTED_SURVIVORS, (
        f"12-04 过完 delist_phase 门应剩 {EXPECTED_SURVIVORS} 只，实际 {len(codes)} 只"
    )

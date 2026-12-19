"""交易员只读数据端口（`DataPort` 协议）。

功能：
    把插件可用的取数能力收在一个 `Protocol` 里，插件一律通过它取数，
    **不许直接摸数据库或 CSV**；这样 `traders/` 下没有任何
    `import csv` / `import sqlite3`，`test_plugin_boundary.py` 的静态扫描才能通过。
    具体实现（读 SQLite / 读 CSV）属 `data/` 层，本模块只声明形状。

参数：无。
返回：无。
异常：无。
副作用：由具体实现决定，本协议只约定形状。

依据：`trader-contracts.md` §四（`DataPort` 九方法，第 9 方法 `industry` 为 W269 新增）。
"""

from __future__ import annotations

from typing import Any, Protocol


class DataPort(Protocol):
    """交易员只读数据端口（九方法）。

    功能：
        插件一律通过本协议取数，**不许直接摸数据库或 CSV**；
        这样 `traders/` 下没有任何 `import csv` / `import sqlite3`，
        `test_plugin_boundary.py` 的静态扫描才能通过。

    参数：无。
    返回：无。
    异常：无。
    副作用：由具体实现决定，本协议只约定形状。
    """

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """取某只股票截至 `as_of` 的最近 `count` 根日 K。

        功能：按 trade_date 升序返回，末根为 `as_of` 当日或之前最近一根。

        参数：
            code: 6 位股票代码。
            as_of: 截止日 `'YYYY-MM-DD'`。
            count: 需要的根数。

        返回：日 K 列表，每项含 trade_date/open_cents/high_cents/low_cents/close_cents/vol。

        异常：无（数据缺失时返回空列表）。

        副作用：无（只读）。
        """
        ...

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票当日快照。

        功能：返回 turnover_rate / vol_ratio / float_mv / total_mv / pb 等字段。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：快照字典；当日无快照返回 None。

        异常：无。

        副作用：无（只读）。
        """
        ...

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """取当日可交易池。

        功能：返回 tradable=1 的股票，含 code/name/board/st 等。

        参数：
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：池内股票列表。

        异常：无。

        副作用：无（只读）。
        """
        ...

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票最新财务指标。

        功能：返回 pe_ttm / roe_w / np_yoy 等字段。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：指标字典；无数据返回 None。

        异常：无。

        副作用：无（只读）。
        """
        ...

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票当日资金流。

        功能：M1 三窗口判据所需的 main_net 系列字段。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：资金流字典；无数据返回 None。

        异常：无。

        副作用：无（只读）。
        """
        ...

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票的估值分位。

        功能：左长①所需的 pe_pct_5y / pb_pct_5y / ps_pct_5y 三列。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：估值字典；无数据返回 None。

        异常：无。

        副作用：无（只读）。
        """
        ...

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """取某只股票 52 周最高/最低价。

        功能：右长 `dist` 与 P3 判据所需的区间极值。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：(最高价分, 最低价分)；数据不足返回 None。

        异常：无。

        副作用：无（只读）。
        """
        ...

    def close_on(self, code: str, day: str) -> int | None:
        """取某只股票某日的收盘价。

        功能：用于前一日总资产、T+1 校验等处。

        参数：
            code: 6 位股票代码。
            day: 日期 `'YYYY-MM-DD'`。

        返回：收盘价（分）；当日无行情返回 None。

        异常：无。

        副作用：无（只读）。
        """
        ...

    def industry(self, code: str, as_of: str) -> str | None:
        """取某只股票当日 f10 的行业归属原值。

        功能：右长同板块 ≤2 判据用；只读 `as_of` 当日份 f10，不做行业映射或归并。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：行业原值（去首尾空白）；当日份缺失、该 code 不在表内、行业为空串三者均返回 None。

        异常：无（上述三种缺失情形均按 None 处理，不抛异常）。

        副作用：无（只读）。
        """
        ...


# 本模块对外导出的名字
__all__ = ["DataPort"]

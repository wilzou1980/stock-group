"""派生层入档模块：把 `data_hub/` 的 23 类 CSV 按日期份灌进 SQLite。

功能：
    只做一件事：把外部只读目录 `data_hub/` 下的各数据集历史份读出来、按
    `data-model.md` §2.9 定稿的表结构写进库。**不做任何重算、不回填缺失日、
    不用后一日覆盖前一日**——这三条是 12-03 报告污染事故的直接教训，写在这里
    是为了让下一个改本模块的人先看到它们。

    两类日期轴严格分开（`data-model.md` §2.9.10）：
    ①**交易日轴** 17 类，文件名是 `YYYYMMDD`，落库分区键 `as_of`；
    ②**报告期轴** 6 类，文件名是 `YYYY-MM-DD` 或 `YYYYQn`，落库主键 `report_date`。
    两轴不许混用：交易日轴每一份代表「那天看到的截面」，报告期轴代表「那个
    报告期算出来的数」，混了就会出现「用 Q3 数据冒充 11-20 的当日值」。

为什么按列名映射而不是按列位置读：
    实测同一数据集在区间内存在多套表头——`moneyflow` 有 11/13/15/21 四种、
    `pct_watchlist` 有 9/13/15 三种、`universe` 有 5/6 两种、`connect` 有 8/16
    两种。按位置读会在遇到新列时把后面的值整体错位，且错得悄无声息（值都是
    非负数字，不看列名根本发现不了）。所以本模块一律「取表头 + 按列名取字段」，
    允许「已知列的真子集」（缺列写 NULL），出现完全未知的列名直接抛
    `ContractError`——那意味着上游换了口径，必须先确认再灌。

为什么金额一律经 `money.py`：
    规范 1.6 要求金额存整数分，规范 3.2-11 禁止 float 参与金额运算。本模块
    只做「源单位 → 分」的分发，换算本身全部交给 `money.py` 的三个入口，
    不在本地写任何 `int(x * 100)`。

为什么写入一律「先删该片再整片插」：
    五张事件表（`event_lhb`/`event_block`/`event_audit`/`event_bank`/
    `event_connect`）没有唯一索引，重复跑会累加行；`f10_board` 虽有唯一键，
    但概念集合可能变小，旧概念会残留。统一按「该份的键删掉旧行 → 整片插」
    处理，重跑幂等的证明就变成「删掉的是同一片、插入的是同一片」，不依赖
    任何 UPSERT 冲突分支。

参数：无（模块级只定义常量与函数）。
返回：无。
异常：`ContractError`（数据在但结构/口径不对，退出码 2）、`DataMissingError`
      （区间内一个源份都没有，退出码 3）。
副作用：只读 `data_hub/` 下的 CSV 与 meta；写库由调用方传入的连接承担。

依据：`specs/001-stockgroup-pipeline/data-model.md` §2.9（W139 定稿）、
      `contracts/cli-contracts.md` 命令 4（`ingest-hub` 验收锚点）、
      `docs/决策/裁定_20261211_W139七条未决项.md`（用户 2026-12-11 拍板的七条）。
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING

from stockgroup import config
from stockgroup.data import csvio, db
from stockgroup.data.money import wan_to_cents, yi_to_cents, yuan_to_cents
from stockgroup.data.store import utc_now_text
from stockgroup.errors import ContractError, DataMissingError

if TYPE_CHECKING:  # 类型检查期才需要，运行时零开销
    import sqlite3
    from collections.abc import Iterator

# ===== 转换标记 =====
# 每个字段映射的第三项取下列之一，决定「源字符串 → 落库值」怎么转。
# 前五种是类型转换，后三种是单位换算（一律交给 money.py）。

# 文本原样存，只剥首尾空白
_KIND_TEXT: str = "text"
# 日期列，取前 10 位并校验 `YYYY-MM-DD`（报表的 NOTICE_DATE 带 ` 00:00:00`）
_KIND_DAY: str = "day"
# 整数字段（成交量、天数、样本数），小数位非零即报错
_KIND_INT: str = "int"
# 整数字段，但允许源值带小数并按 ROUND_HALF_UP 归整。
# 只有 `event_block.vol` 用它：实测区间内 5 行可转债（`128138`/`127045`）的
# 成交量是 `13838.2` 这类带一位小数的值，而 DDL 的 `vol` 是 INTEGER。既不
# 想把 5 行丢掉（会让 event_block 的份行数对不上），也不愿在 INTEGER 列里塞
# REAL，故按 ROUND_HALF_UP 归整——这与 `money.py` 对金额的取整规则同源，
# 不用内置 round()（那是银行家舍入）。回执里作为实现口径决定写明。
_KIND_INT_ROUND: str = "int_round"
# 比率字段（PE、PB、换手率、涨跌幅），保留 REAL
_KIND_REAL: str = "real"
# 布尔字段，库里存 0/1
_KIND_BOOL: str = "bool"
# 源单位「元」，×100 转分
_KIND_YUAN: str = "yuan"
# 源单位「万元」，×1e6 转分
_KIND_WAN: str = "wan"
# 源单位「亿元」，×1e10 转分
_KIND_YI: str = "yi"

# ===== 轴标记 =====

# 交易日轴：文件名日期是紧凑 8 位，落库分区键 as_of
_AXIS_TRADING: str = "trading"
# 报告期轴：文件名是带横线日期或季度标签，落库主键 report_date
_AXIS_REPORT: str = "report"

# ===== 判定集合（契约锚点，不许改） =====
# 11 类进 `days_all_tables` 与 `gaps_written` 判定，顺序即 stdout 输出顺序。
# 依据 cli-contracts.md:136 与 data-model.md §2.9.12；口径变更属用户拍板范围
JUDGE_DATASETS: tuple[str, ...] = (
    "universe",
    "snapshot",
    "moneyflow",
    "price_index",
    "valuation",
    "indicators",
    "pct_watchlist",
    "pct_local",
    "f10",
    "lhb",
    "policy",
)

# 4 张核心表进 `days_core_only` 判定；它们在任何口径下都 21 天全齐
CORE_DATASETS: tuple[str, ...] = ("universe", "snapshot", "moneyflow", "price_index")

# 缺口原因二值：本模块只产出这两种。`failed` 由 meta 校验阶段整体拦下并退 2，
# 故不会落进 ingest_gap；三值的 CHECK 约束在迁移 014 里，这里不改约束
_GAP_NO_SOURCE: str = "no_source"
_GAP_NOT_GENERATED: str = "not_generated"

# 缺口的数据来源标注：本模块只按「磁盘上有没有该日文件」判缺口
_DETECTED_BY_FILE: str = "hub_file"

# 季度标签到报告期末日的映射，供 financial_derived 归一 report_date
_QUARTER_END_MONTH_DAY: dict[str, str] = {
    "Q1": "03-31",
    "Q2": "06-30",
    "Q3": "09-30",
    "Q4": "12-31",
}

# 空值判定：CSV 里除了空串，还会出现上游脚本写出的这几种「假空值」。
# 不把它们当空会让 `Decimal('nan')` 一路算到 SQLite 才炸，报错位置离病根很远
_NULL_TOKENS: frozenset[str] = frozenset({"", "nan", "null", "none", "nat", "--"})

# 日期列的标准长度；超出的取前 10 位（报表 NOTICE_DATE 带 ` 00:00:00`）
_DAY_LENGTH: int = 10


@dataclass(frozen=True, slots=True)
class HubDatasetSpec:
    """一类数据集的读取与落库规格。

    功能：
        把「源文件怎么找、列怎么映射、写到哪张表、算不算判定集合」四件事收在
        一个不可变对象里。17 类交易日轴数据集与 6 类报告期轴数据集共用同一套
        读取与写入代码，差异全部由本对象的字段表达。

    参数：
        见字段注释（构造时 `judge`/`required`/`header_extra`/`special` 有缺省）。

    返回：无。

    异常：无。

    副作用：无（纯数据）。
    """

    # 短名，等于 `datasets` 对象键与 `ingest_gap.dataset` 的取值
    short: str
    # 日期轴，取 _AXIS_TRADING / _AXIS_REPORT
    axis: str
    # `data_hub/` 下的子目录名（中文）
    subdir: str
    # 文件名前缀，如 'universe_'
    prefix: str
    # 目标表名（长名，与表名对照表一致）
    table: str
    # 清片键列，如 ('as_of',) 或 ('report_date',)
    key_cols: tuple[str, ...]
    # 字段映射三元组：(源列名, 目标列名, 转换标记)
    mapping: tuple[tuple[str, str, str], ...]
    # 是否进 11 类判定集合
    judge: bool = False
    # 表头必须出现的源列；缺一列就报契约错，不许靠 NULL 兜过去
    required: tuple[str, ...] = ("code", "name")
    # 只参与表头校验、不写进插入语句的源列（如 REPORT_DATE，其值作清片键）
    header_extra: tuple[str, ...] = ()
    # 显式的插入列清单（不含 created_at/updated_at）；为空则按 key_cols + mapping 推
    columns: tuple[str, ...] = ()
    # 特例构建器标记：'' = 通用映射；'universe'/'pool'/'snapshot'/'audit'/'f10' = 专用
    special: str = ""

    @property
    def known_columns(self) -> tuple[str, ...]:
        """列出本数据集允许出现的全部源列名。

        功能：
            表头校验用。允许「已知列的真子集」（上游某天少给一列），
            但出现不在这里的列名就是口径变了，必须停下问人。

        参数：无。

        返回：
            源列名元组，顺序即 mapping 的声明顺序，末尾接 `header_extra`。

        异常：无。

        副作用：无。
        """
        columns = [src for src, _dst, _kind in self.mapping]
        columns.extend(self.header_extra)
        return tuple(columns)


# `f10_board` 的写入规格：与 `f10` 共用一份 CSV，但落另一张表。
# 单独定义是为了复用 `_insert_sql` 与 `_clear_slice`，不必在写入层写第二套 SQL。
_F10_BOARD_SPEC: HubDatasetSpec = HubDatasetSpec(
    short="f10_board",
    axis=_AXIS_TRADING,
    subdir="基础资料",
    prefix="f10_",
    table="f10_board",
    key_cols=("as_of",),
    mapping=(
        ("code", "code", _KIND_TEXT),
        ("board_name", "board_name", _KIND_TEXT),
    ),
    required=("code",),
)


# ===== 交易日轴 17 类数据集的规格 =====

_TRADING_SPECS: tuple[HubDatasetSpec, ...] = (
    HubDatasetSpec(
        short="universe",
        axis=_AXIS_TRADING,
        subdir="标的池",
        prefix="universe_",
        table="universe",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("market", "market", _KIND_TEXT),
            ("board", "board", _KIND_TEXT),
            ("st", "is_st", _KIND_BOOL),
            ("delist_phase", "is_delist_phase", _KIND_BOOL),
        ),
        judge=True,
        required=("code", "name", "market", "board", "st"),
        # is_tradable 在源文件里没有、由 _build_universe 现算，故必须显式列出，
        # 不能靠 key_cols + mapping 推
        columns=(
            "as_of",
            "code",
            "name",
            "market",
            "board",
            "is_st",
            "is_delist_phase",
            "is_tradable",
        ),
        special="universe",
    ),
    HubDatasetSpec(
        short="tradable_pool",
        axis=_AXIS_TRADING,
        subdir="标的池",
        prefix="可交易池_",
        table="tradable_pool",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("market", "market", _KIND_TEXT),
            ("board", "board", _KIND_TEXT),
            ("st", "is_st", _KIND_BOOL),
            ("delist_phase", "is_delist_phase", _KIND_BOOL),
            ("tradable", "is_tradable", _KIND_BOOL),
        ),
        required=("code", "name", "market", "board", "st", "delist_phase", "tradable"),
        special="pool",
    ),
    HubDatasetSpec(
        short="snapshot",
        axis=_AXIS_TRADING,
        subdir="收盘快照",
        prefix="snapshot_",
        table="snapshot",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("last", "last_cents", _KIND_YUAN),
            ("prev_close", "prev_close_cents", _KIND_YUAN),
            ("open", "open_cents", _KIND_YUAN),
            ("high", "high_cents", _KIND_YUAN),
            ("low", "low_cents", _KIND_YUAN),
            ("vol", "vol", _KIND_INT),
            ("amount", "amount_cents", _KIND_WAN),
            ("turnover_rate", "turnover_rate", _KIND_REAL),
            ("vol_ratio", "vol_ratio", _KIND_REAL),
            ("amplitude", "amplitude", _KIND_REAL),
            ("float_mv", "float_mv_cents", _KIND_YI),
            ("total_mv", "total_mv_cents", _KIND_YI),
            ("pb", "pb", _KIND_REAL),
            ("is_suspended", "is_suspended", _KIND_BOOL),
            # 2027-01-04 起收盘快照末尾新增外盘/内盘两列（单位股，历史份为空 → NULL）
            ("outer_vol", "outer_vol", _KIND_INT),
            ("inner_vol", "inner_vol", _KIND_INT),
        ),
        judge=True,
        required=("code", "name", "last", "prev_close", "is_suspended"),
        special="snapshot",
    ),
    HubDatasetSpec(
        short="snapshot_etf",
        axis=_AXIS_TRADING,
        subdir="收盘快照",
        prefix="snapshot_etf_",
        table="snapshot_etf",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("last", "last_cents", _KIND_YUAN),
            ("prev_close", "prev_close_cents", _KIND_YUAN),
            ("open", "open_cents", _KIND_YUAN),
            ("high", "high_cents", _KIND_YUAN),
            ("low", "low_cents", _KIND_YUAN),
            ("vol", "vol", _KIND_INT),
            ("amount", "amount_cents", _KIND_WAN),
            ("turnover_rate", "turnover_rate", _KIND_REAL),
            ("vol_ratio", "vol_ratio", _KIND_REAL),
            ("amplitude", "amplitude", _KIND_REAL),
            ("float_mv", "float_mv_cents", _KIND_YI),
            ("total_mv", "total_mv_cents", _KIND_YI),
            ("pb", "pb", _KIND_REAL),
            ("is_suspended", "is_suspended", _KIND_BOOL),
            # 2027-01-04 起末尾新增外盘/内盘两列（单位股，历史份为空 → NULL）
            ("outer_vol", "outer_vol", _KIND_INT),
            ("inner_vol", "inner_vol", _KIND_INT),
        ),
        required=("code", "name", "last", "prev_close", "is_suspended"),
        # 上游 2026-12-16 起日更并入两列（用户拍板口径）：18 列 = 主表 16 列 +
        # pct_chg + as_of。这两列只登记为「已知但不落库」——DDL 里没有对应列，
        # 也不做 as_of 与文件名日期的一致性校验，只放行表头校验。
        header_extra=("pct_chg", "as_of"),
        special="snapshot",
    ),
    HubDatasetSpec(
        short="moneyflow",
        axis=_AXIS_TRADING,
        subdir="资金流",
        prefix="moneyflow_",
        table="moneyflow",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("flow_last_date", "flow_last_date", _KIND_TEXT),
            ("main_net", "main_net_cents", _KIND_WAN),
            ("main_net_status", "main_net_status", _KIND_TEXT),
            ("main_net_5d", "main_net_5d_cents", _KIND_WAN),
            ("main_net_5d_status", "main_net_5d_status", _KIND_TEXT),
            ("main_net_20d", "main_net_20d_cents", _KIND_WAN),
            ("main_net_20d_pct", "main_net_20d_pct", _KIND_REAL),
            ("days_20d", "days_20d", _KIND_INT),
            ("main_net_60d", "main_net_60d_cents", _KIND_WAN),
            ("main_net_60d_pct", "main_net_60d_pct", _KIND_REAL),
            ("days_60d", "days_60d", _KIND_INT),
            ("d1_tx", "d1_tx_cents", _KIND_WAN),
            ("d5_tx", "d5_tx_cents", _KIND_WAN),
            ("wind_main_net_20d", "wind_main_net_20d_cents", _KIND_WAN),
            ("wind_main_net_20d_pct", "wind_main_net_20d_pct", _KIND_REAL),
            ("wind_days_20d", "wind_days_20d", _KIND_INT),
            ("wind_main_net_60d", "wind_main_net_60d_cents", _KIND_WAN),
            ("wind_main_net_60d_pct", "wind_main_net_60d_pct", _KIND_REAL),
            ("wind_days_60d", "wind_days_60d", _KIND_INT),
        ),
        judge=True,
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="price_index",
        axis=_AXIS_TRADING,
        subdir="行情索引",
        prefix="price_index_",
        table="price_index",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("rows", "bar_rows", _KIND_INT),
            ("first_day", "first_day", _KIND_DAY),
            ("last_day", "last_day", _KIND_DAY),
            ("last_close", "last_close_cents", _KIND_YUAN),
        ),
        judge=True,
        required=("code", "name", "rows", "last_close"),
    ),
    HubDatasetSpec(
        short="valuation",
        axis=_AXIS_TRADING,
        subdir="估值",
        prefix="valuation_",
        table="valuation",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("pe_ttm", "pe_ttm", _KIND_REAL),
            ("pe_pct", "pe_pct", _KIND_REAL),
            ("pb", "pb", _KIND_REAL),
            ("pb_pct", "pb_pct", _KIND_REAL),
            ("ps_ttm", "ps_ttm", _KIND_REAL),
            ("ps_pct", "ps_pct", _KIND_REAL),
            ("dv_ratio", "dv_ratio", _KIND_REAL),
            ("as_of_date", "as_of_date", _KIND_DAY),
            ("src", "src", _KIND_TEXT),
        ),
        judge=True,
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="pct_local",
        axis=_AXIS_TRADING,
        subdir="估值",
        prefix="pct_local_",
        table="valuation_percentile",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("pe_ttm", "pe_ttm", _KIND_REAL),
            ("pe_pct_5y", "pe_pct_5y", _KIND_REAL),
            ("pe_n", "pe_n", _KIND_INT),
            ("pe_reliable", "is_pe_reliable", _KIND_BOOL),
            ("as_of_date", "as_of_date", _KIND_DAY),
            ("src", "src", _KIND_TEXT),
            ("note", "note", _KIND_TEXT),
        ),
        judge=True,
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="pct_watchlist",
        axis=_AXIS_TRADING,
        subdir="估值",
        prefix="pct_watchlist_",
        table="valuation_watchlist",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("pe_pct_5y", "pe_pct_5y", _KIND_REAL),
            ("pb_pct_5y", "pb_pct_5y", _KIND_REAL),
            ("ps_pct_5y", "ps_pct_5y", _KIND_REAL),
            ("dv_ratio", "dv_ratio", _KIND_REAL),
            ("as_of", "src_as_of", _KIND_DAY),
            ("src", "src", _KIND_TEXT),
            ("window", "window_label", _KIND_TEXT),
            ("pe_ttm", "pe_ttm", _KIND_REAL),
            ("pb", "pb", _KIND_REAL),
            ("ps_ttm", "ps_ttm", _KIND_REAL),
            ("pe_window_days", "pe_window_days", _KIND_INT),
            ("pb_window_days", "pb_window_days", _KIND_INT),
            ("ps_window_days", "ps_window_days", _KIND_INT),
        ),
        judge=True,
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="f10",
        axis=_AXIS_TRADING,
        subdir="基础资料",
        prefix="f10_",
        table="f10",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("industry", "industry", _KIND_TEXT),
            ("boards", "boards_raw", _KIND_TEXT),
            ("listing_date", "listing_date", _KIND_DAY),
            ("province", "province", _KIND_TEXT),
        ),
        judge=True,
        required=("code", "name"),
        # board/region 由 _build_f10 从 boards 复合串拆出来、源文件里没有单列，
        # 直接显式列出，避免插入列数与构建器返回值错位
        columns=(
            "as_of",
            "code",
            "name",
            "industry",
            "board",
            "region",
            "boards_raw",
            "listing_date",
            "province",
        ),
        special="f10",
    ),
    HubDatasetSpec(
        short="indicators",
        axis=_AXIS_TRADING,
        subdir="财务/indicators",
        prefix="indicators_",
        table="financial_indicator",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("report_date", "report_date", _KIND_DAY),
            ("report_name", "report_name", _KIND_TEXT),
            ("eps", "eps", _KIND_REAL),
            ("eps_ly", "eps_ly", _KIND_REAL),
            ("eps_ttm", "eps_ttm", _KIND_REAL),
            ("eps_kcf", "eps_kcf", _KIND_REAL),
            ("bps", "bps", _KIND_REAL),
            ("np_ytd", "np_ytd_cents", _KIND_YI),
            ("np_ly", "np_ly_cents", _KIND_YI),
            ("np_ttm", "np_ttm_cents", _KIND_YI),
            ("np_kcf_ytd", "np_kcf_ytd_cents", _KIND_YI),
            ("np_kcf_ttm", "np_kcf_ttm_cents", _KIND_YI),
            ("rev_ytd", "rev_ytd_cents", _KIND_YI),
            ("rev_ly", "rev_ly_cents", _KIND_YI),
            ("rev_ttm", "rev_ttm_cents", _KIND_YI),
            ("rev_yoy", "rev_yoy", _KIND_REAL),
            ("np_yoy", "np_yoy", _KIND_REAL),
            ("kcf_yoy", "kcf_yoy", _KIND_REAL),
            ("roe_w", "roe_w", _KIND_REAL),
            ("roe_kcf", "roe_kcf", _KIND_REAL),
            ("net_margin", "net_margin", _KIND_REAL),
            ("gross_margin", "gross_margin", _KIND_REAL),
            ("debt_ratio", "debt_ratio", _KIND_REAL),
            ("cfps", "cfps", _KIND_REAL),
            ("close", "close_cents", _KIND_YUAN),
            ("pb", "pb", _KIND_REAL),
            ("pe_ttm", "pe_ttm", _KIND_REAL),
            ("pe_status", "pe_status", _KIND_TEXT),
            ("np_total", "np_total_cents", _KIND_YI),
            ("cf_to_np", "cf_to_np", _KIND_REAL),
            ("cf_to_np_status", "cf_to_np_status", _KIND_TEXT),
        ),
        judge=True,
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="lhb",
        axis=_AXIS_TRADING,
        subdir="事件",
        prefix="lhb_",
        table="event_lhb",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("date", "event_date", _KIND_DAY),
            ("reason", "reason", _KIND_TEXT),
            ("buy_amt", "buy_amt_cents", _KIND_WAN),
            ("sell_amt", "sell_amt_cents", _KIND_WAN),
            ("net_amt", "net_amt_cents", _KIND_WAN),
            ("deal_amt", "deal_amt_cents", _KIND_WAN),
            ("change_pct", "change_pct", _KIND_REAL),
            ("turnover_rate", "turnover_rate", _KIND_REAL),
        ),
        judge=True,
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="block",
        axis=_AXIS_TRADING,
        subdir="事件",
        prefix="block_",
        table="event_block",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("date", "event_date", _KIND_DAY),
            ("price", "price_cents", _KIND_YUAN),
            # 可转债成交量实测带一位小数（5 行），DDL 是 INTEGER，按 ROUND_HALF_UP 归整
            ("vol", "vol", _KIND_INT_ROUND),
            ("amount", "amount_cents", _KIND_WAN),
            ("premium_pct", "premium_pct", _KIND_REAL),
            ("buyer", "buyer", _KIND_TEXT),
            ("seller", "seller", _KIND_TEXT),
            ("close", "close_cents", _KIND_YUAN),
            ("change_pct", "change_pct", _KIND_REAL),
        ),
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="audit",
        axis=_AXIS_TRADING,
        subdir="事件",
        prefix="audit_",
        table="event_audit",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("audit_type", "audit_type", _KIND_TEXT),
            ("audit_firm", "audit_firm", _KIND_TEXT),
            ("report_date", "report_date", _KIND_DAY),
        ),
        # audit 只校验 code：name 由 audit_a 按 code 兜底、入库层再兜一次，
        # 审计三列可空（缺了记 gap）
        special="audit",
        required=("code",),
    ),
    HubDatasetSpec(
        short="bank",
        axis=_AXIS_TRADING,
        subdir="事件",
        prefix="bank_",
        table="event_bank",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("nim", "nim", _KIND_REAL),
            ("npl_ratio", "npl_ratio", _KIND_REAL),
            ("provision_cov", "provision_cov", _KIND_REAL),
            ("report_date", "report_date", _KIND_DAY),
        ),
        required=("code", "name"),
    ),
    HubDatasetSpec(
        short="connect",
        axis=_AXIS_TRADING,
        subdir="事件",
        prefix="connect_",
        table="event_connect",
        key_cols=("as_of",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("date", "event_date", _KIND_DAY),
            ("hold_shares", "hold_shares", _KIND_INT),
            ("hold_ratio", "hold_ratio", _KIND_REAL),
            ("a_share_ratio", "a_share_ratio", _KIND_REAL),
            # 裁定 ⑥ 已实证单位为「元」，但 DDL 现为 REAL 原样存，本次不改列
            ("hold_market_cap", "hold_market_cap", _KIND_REAL),
            ("hold_shares_qoq_change", "hold_shares_qoq_change", _KIND_INT),
        ),
        required=("code", "name"),
        # 上游 20261127 单份实验性加了 8 个 wind_ 列，DDL 里没有对应列
        # （data-model.md §2.9.7 的 event_connect 只有这 8 列）。这些列登记为
        # 「已知但不落库」：不落是因为没有目标列，且只有 1 份、不构成口径变更；
        # 若不登记，这一份会整份被拒不灌，event_connect 的 19 份锚点就挂了。
        # 是否给这 8 列建列属用户拍板范围，已写进回执未决项。
        header_extra=(
            "wind_date",
            "wind_hold_shares",
            "wind_hold_ratio",
            "wind_prev_shares",
            "wind_prev_ratio",
            "wind_qoq_shares",
            "wind_qoq_ratio",
            "wind_src",
        ),
    ),
    HubDatasetSpec(
        short="policy",
        axis=_AXIS_TRADING,
        subdir="政策",
        prefix="policy_",
        table="policy",
        key_cols=("as_of",),
        mapping=(
            ("title", "title", _KIND_TEXT),
            ("issuer", "issuer", _KIND_TEXT),
            ("doc_no", "doc_no", _KIND_TEXT),
            ("pub_date", "pub_date", _KIND_DAY),
            ("url", "url", _KIND_TEXT),
            ("grade", "grade", _KIND_TEXT),
            ("beneficiary", "beneficiary", _KIND_TEXT),
            ("note", "note", _KIND_TEXT),
        ),
        judge=True,
        required=("title",),
    ),
)

# ===== 报告期轴 6 类数据集的规格（不入交易日判定集合） =====
# 报表四张的 REPORT_DATE 只作表头必需列与清片键，不写进 mapping——否则
# `key_cols` 与 mapping 会拼出两个 report_date 列，INSERT 直接语法错。

_REPORT_SPECS: tuple[HubDatasetSpec, ...] = (
    HubDatasetSpec(
        short="balance",
        axis=_AXIS_REPORT,
        subdir="财务/statements",
        prefix="balance_",
        table="financial_statement_balance",
        key_cols=("report_date",),
        mapping=(
            ("SECURITY_CODE", "code", _KIND_TEXT),
            ("SECURITY_NAME_ABBR", "name", _KIND_TEXT),
            ("REPORT_TYPE_CODE", "report_type", _KIND_TEXT),
            ("NOTICE_DATE", "notice_date", _KIND_DAY),
            ("MONETARYFUNDS", "monetary_funds_cents", _KIND_YUAN),
            ("ACCOUNTS_RECE", "accounts_rece_cents", _KIND_YUAN),
            ("NOTE_ACCOUNTS_RECE", "note_accounts_rece_cents", _KIND_YUAN),
            ("INVENTORY", "inventory_cents", _KIND_YUAN),
            ("TOTAL_CURRENT_ASSETS", "total_current_assets_cents", _KIND_YUAN),
            ("FIXED_ASSET", "fixed_asset_cents", _KIND_YUAN),
            ("TOTAL_ASSETS", "total_assets_cents", _KIND_YUAN),
            ("SHORT_LOAN", "short_loan_cents", _KIND_YUAN),
            ("NONCURRENT_LIAB_1YEAR", "noncurrent_liab_1year_cents", _KIND_YUAN),
            ("LONG_LOAN", "long_loan_cents", _KIND_YUAN),
            ("BOND_PAYABLE", "bond_payable_cents", _KIND_YUAN),
            ("LEASE_LIAB", "lease_liab_cents", _KIND_YUAN),
            ("ACCOUNTS_PAYABLE", "accounts_payable_cents", _KIND_YUAN),
            ("NOTE_ACCOUNTS_PAYABLE", "note_accounts_payable_cents", _KIND_YUAN),
            ("TOTAL_CURRENT_LIAB", "total_current_liab_cents", _KIND_YUAN),
            ("TOTAL_LIABILITIES", "total_liabilities_cents", _KIND_YUAN),
            ("TOTAL_EQUITY", "total_equity_cents", _KIND_YUAN),
        ),
        required=("SECURITY_CODE", "SECURITY_NAME_ABBR", "REPORT_DATE"),
        header_extra=("REPORT_DATE",),
    ),
    HubDatasetSpec(
        short="balance_fin",
        axis=_AXIS_REPORT,
        subdir="财务/statements",
        prefix="balance_fin_",
        table="financial_statement_balance_fin",
        key_cols=("report_date",),
        mapping=(
            ("SECURITY_CODE", "code", _KIND_TEXT),
            ("SECURITY_NAME_ABBR", "name", _KIND_TEXT),
            ("NOTICE_DATE", "notice_date", _KIND_DAY),
            ("template", "template", _KIND_TEXT),
            ("ACCEPT_DEPOSIT", "accept_deposit_cents", _KIND_YUAN),
            ("LOAN_ADVANCE", "loan_advance_cents", _KIND_YUAN),
            ("MONETARYFUNDS", "monetary_funds_cents", _KIND_YUAN),
            ("TOTAL_ASSETS", "total_assets_cents", _KIND_YUAN),
            ("TOTAL_LIABILITIES", "total_liabilities_cents", _KIND_YUAN),
            ("TOTAL_EQUITY", "total_equity_cents", _KIND_YUAN),
        ),
        required=("SECURITY_CODE", "SECURITY_NAME_ABBR", "REPORT_DATE"),
        header_extra=("REPORT_DATE",),
    ),
    HubDatasetSpec(
        short="cashflow",
        axis=_AXIS_REPORT,
        subdir="财务/statements",
        prefix="cashflow_",
        table="financial_statement_cashflow",
        key_cols=("report_date",),
        mapping=(
            ("SECURITY_CODE", "code", _KIND_TEXT),
            ("SECURITY_NAME_ABBR", "name", _KIND_TEXT),
            ("REPORT_TYPE_CODE", "report_type", _KIND_TEXT),
            ("NETCASH_OPERATE", "netcash_operate_cents", _KIND_YUAN),
            ("NOTICE_DATE", "notice_date", _KIND_DAY),
        ),
        required=("SECURITY_CODE", "SECURITY_NAME_ABBR", "REPORT_DATE"),
        header_extra=("REPORT_DATE",),
    ),
    HubDatasetSpec(
        short="income",
        axis=_AXIS_REPORT,
        subdir="财务/statements",
        prefix="income_",
        table="financial_statement_income",
        key_cols=("report_date",),
        mapping=(
            ("SECURITY_CODE", "code", _KIND_TEXT),
            ("SECURITY_NAME_ABBR", "name", _KIND_TEXT),
            ("REPORT_TYPE_CODE", "report_type", _KIND_TEXT),
            ("PARENT_NETPROFIT", "parent_netprofit_cents", _KIND_YUAN),
            ("DEDUCT_PARENT_NETPROFIT", "deduct_parent_netprofit_cents", _KIND_YUAN),
            ("TOTAL_OPERATE_INCOME", "total_operate_income_cents", _KIND_YUAN),
            ("TOTAL_OPERATE_COST", "total_operate_cost_cents", _KIND_YUAN),
            ("OPERATE_COST", "operate_cost_cents", _KIND_YUAN),
            ("OPERATE_PROFIT", "operate_profit_cents", _KIND_YUAN),
            ("TOTAL_PROFIT", "total_profit_cents", _KIND_YUAN),
            ("INCOME_TAX", "income_tax_cents", _KIND_YUAN),
            ("NOTICE_DATE", "notice_date", _KIND_DAY),
        ),
        required=("SECURITY_CODE", "SECURITY_NAME_ABBR", "REPORT_DATE"),
        header_extra=("REPORT_DATE",),
    ),
    HubDatasetSpec(
        short="derived",
        axis=_AXIS_REPORT,
        subdir="财务/derived",
        prefix="derived_",
        table="financial_derived",
        key_cols=("report_date",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("period", "period", _KIND_TEXT),
            ("rev_q", "rev_q_cents", _KIND_YUAN),
            ("cost_q", "cost_q_cents", _KIND_YUAN),
            ("np_parent_q", "np_parent_q_cents", _KIND_YUAN),
            ("deduct_q", "deduct_q_cents", _KIND_YUAN),
            ("kcf_q", "kcf_q_cents", _KIND_YUAN),
            ("gross_margin_q", "gross_margin_q", _KIND_REAL),
            ("rev_ytd", "rev_ytd_cents", _KIND_YUAN),
            ("np_parent_ytd", "np_parent_ytd_cents", _KIND_YUAN),
            ("deduct_ytd", "deduct_ytd_cents", _KIND_YUAN),
            ("kcf_ytd", "kcf_ytd_cents", _KIND_YUAN),
            ("np_qoq", "np_qoq", _KIND_REAL),
            ("deduct_qoq", "deduct_qoq", _KIND_REAL),
            ("rev_qoq", "rev_qoq", _KIND_REAL),
        ),
        required=("code", "name", "period"),
    ),
    HubDatasetSpec(
        short="working_capital",
        axis=_AXIS_REPORT,
        subdir="财务/derived",
        prefix="working_capital_",
        table="financial_working_capital",
        key_cols=("report_date",),
        mapping=(
            ("code", "code", _KIND_TEXT),
            ("name", "name", _KIND_TEXT),
            ("inventory", "inventory_cents", _KIND_YUAN),
            ("accounts_rece", "accounts_rece_cents", _KIND_YUAN),
            ("accounts_payable", "accounts_payable_cents", _KIND_YUAN),
            ("interest_bearing_debt", "interest_bearing_debt_cents", _KIND_YUAN),
            ("net_working_capital", "net_working_capital_cents", _KIND_YUAN),
            ("current_ratio", "current_ratio", _KIND_REAL),
            ("inventory_to_assets", "inventory_to_assets", _KIND_REAL),
            ("total_assets", "total_assets_cents", _KIND_YUAN),
            ("debt_asset_ratio", "debt_asset_ratio", _KIND_REAL),
            ("unit", "unit_label", _KIND_TEXT),
        ),
        required=("code", "name", "report_date"),
        header_extra=("report_date",),
    ),
)

# 全部规格，交易日轴在前：扫描与缺口判定都按这个顺序走，输出才可复现
_ALL_SPECS: tuple[HubDatasetSpec, ...] = _TRADING_SPECS + _REPORT_SPECS


@dataclass(slots=True)
class HubIngestStat:
    """一次 `ingest-hub` 的统计结果。

    功能：
        承载「每类入档份数、每类行数、缺口条数、覆盖度天数」四类计数，供
        `cmd_ingest_hub` 拼两行输出与判退出码。全部现场数出来，不写死锚点值
        （规范 §3.6：判据型数字不许在代码里写字面量）。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无。
    """

    # 短名 → 区间内实际入档的日期份数
    counts: dict[str, int] = field(default_factory=dict)
    # 短名 → 区间内实际入档的行数
    rows: dict[str, int] = field(default_factory=dict)
    # 短名 → 有份的日期集合，算覆盖度用
    present: dict[str, set[str]] = field(default_factory=dict)
    # 进入 11 类判定集合的缺口条数，等于 stdout 的 gaps_written
    gaps_judged: int = 0
    # 写进 ingest_gap 的缺口总条数（含 6 类不参与判定的数据集）
    gaps_total: int = 0
    # 11 类全齐的交易日数
    days_all_tables: int = 0
    # 4 张核心表全齐的交易日数
    days_core_only: int = 0
    # 扫到的源文件份数（交易日轴 + 报告期轴，含区间外）
    files: int = 0
    # 区间内实际入档的源文件份数（交易日轴只数日历内的份，报告期轴全数入档）
    ingested: int = 0


def _dotted(compact_day: str) -> str:
    """把紧凑日期 `YYYYMMDD` 转成库内的 `YYYY-MM-DD`。

    功能：
        `as_of` 列统一存 `YYYY-MM-DD`（规范 1.6），而文件名与日历用紧凑格式。
        只做字符串切分，不走 `datetime` 的格式化——那需要先解析，而日历里的值
        已在扫描阶段校验过合法性。

    参数：
        compact_day: 8 位紧凑日期，如 `'20261204'`。

    返回：
        带横线的日期，如 `'2026-12-04'`。

    异常：
        `ContractError`: 长度或数字形状不符。

    副作用：无。
    """
    if len(compact_day) != 8 or not compact_day.isdigit():
        raise ContractError(f"紧凑日期必须是 8 位数字，收到 {compact_day!r}")
    return f"{compact_day[:4]}-{compact_day[4:6]}-{compact_day[6:]}"


def _compact(value: date) -> str:
    """把 `date` 转成紧凑日期 `YYYYMMDD`。

    功能：
        与 `_dotted()` 互逆，供区间边界拼 SQL 参数与比较用。

    参数：
        value: 日期对象。

    返回：
        8 位紧凑日期。

    异常：无。

    副作用：无。
    """
    return value.strftime(config.DATE_FORMAT_COMPACT)


def _is_compact_date(text: str) -> bool:
    """判断一个字符串是不是合法的紧凑日期。

    功能：
        文件名尾部识别用。只认 8 位纯数字，且年月日真实存在（排除 `20261399`
        这类形状对但日期不存在的串）。

    参数：
        text: 待判字符串。

    返回：
        True 表示是合法紧凑日期。

    异常：无。

    副作用：无。
    """
    if len(text) != 8 or not text.isdigit():
        return False
    try:
        date(int(text[:4]), int(text[4:6]), int(text[6:]))
    except ValueError:
        return False
    return True


def _is_dashed_date(text: str) -> bool:
    """判断一个字符串是不是合法的带横线日期。

    功能：
        报表文件名尾部识别用（如 `balance_2026-09-30.csv`）。必须严格 10 位，
        否则 `balance_latest` 之类也会被误当日期份。

    参数：
        text: 待判字符串。

    返回：
        True 表示是合法 `YYYY-MM-DD`。

    异常：无。

    副作用：无。
    """
    if len(text) != _DAY_LENGTH:
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _is_period_label(text: str) -> bool:
    """判断一个字符串是不是季度标签 `YYYYQn`。

    功能：
        `derived_<期>.csv` 与 `working_capital_<期>.csv` 的文件名尾部识别。

    参数：
        text: 待判字符串。

    返回：
        True 表示形如 `2026Q3`。

    异常：无。

    副作用：无。
    """
    return len(text) == 6 and text[:4].isdigit() and text[4:] in _QUARTER_END_MONTH_DAY


def _normalize_period(period: str) -> str:
    """把季度标签归一成该报告期的期末日期。

    功能：
        `financial_derived` 的唯一键是 `(period, code)`，但同表另有 `report_date`
        列。两列必须同源，否则「拿 period 查、拿 report_date 排」会得到不同集合。
        这里给出唯一的归一规则：Q1→03-31、Q2→06-30、Q3→09-30、Q4→12-31。

    参数：
        period: 季度标签，如 `'2026Q3'`。

    返回：
        报告期末日期，如 `'2026-09-30'`。

    异常：
        `ContractError`: 形状不是 `YYYYQn`。

    副作用：无。
    """
    if not _is_period_label(period):
        raise ContractError(f"报告期标签必须形如 2026Q3，收到 {period!r}")
    return f"{period[:4]}-{_QUARTER_END_MONTH_DAY[period[4:]]}"


def _scan_files(spec: HubDatasetSpec, root: Path) -> dict[str, Path]:
    """列出一类数据集在磁盘上的全部日期份。

    功能：
        按前缀 glob 出 `.csv`，再按「前缀之后的尾部」判断是不是一份日期份：
        交易日轴认 8 位紧凑日期，报告期轴认 10 位带横线日期或 `YYYYQn`。
        不是日期份的一律跳过——包括 `*_latest.csv`（镜像，不是独立份）、
        `moneyflow_20261111_sina参考_20日60日.csv` 这类带后缀的人工文件、
        以及 `snapshot_etf_*` 在 `snapshot_` 前缀下的误命中。

        **不限区间**：缺口判定的 `no_source` 需要知道「该数据集最早一份是什么
        时候」，只扫区间会把它误判成 `no_source`。

    参数：
        spec: 数据集规格。
        root: `data_hub/` 根目录。

    返回：
        键为该份的日期标识（交易日轴是紧凑日期，报告期轴是横线日期或季度标签），
        值为源文件路径；按键升序。

    异常：
        `ContractError`: 目录里出现同一日期标识的两份文件（命名冲突）。

    副作用：
        只读目录项，不打开文件。
    """
    folder = root / spec.subdir
    if not folder.is_dir():
        return {}
    found: dict[str, Path] = {}
    for path in sorted(folder.glob(f"{spec.prefix}*.csv")):
        stem = path.stem
        if not stem.startswith(spec.prefix):
            continue
        tail = stem[len(spec.prefix) :]
        if spec.axis == _AXIS_TRADING:
            if not _is_compact_date(tail):
                continue
        elif not (_is_dashed_date(tail) or _is_period_label(tail)):
            continue
        if tail in found:
            raise ContractError(
                f"{spec.short} 出现重复日期份 {tail}：{found[tail]} 与 {path}"
            )
        found[tail] = path
    return found


def _validate_header(spec: HubDatasetSpec, path: Path, header: tuple[str, ...]) -> None:
    """校验一份 CSV 的表头是否符合本数据集的已知列。

    功能：
        三条规则：①必需的源列必须都在（缺 `code`/`name` 会让分区键错位）；
        ②表头里不许出现未登记的新列（那意味着上游换了口径）；③列名不许重复
        （重复会让「按列名取值」静默丢掉一列）。允许「已知列的真子集」是刻意
        的：实测 `moneyflow` 从 11 列长到 21 列、`universe` 从 5 列长到 6 列，
        历史上确实有过少列的日子。

    参数：
        spec: 数据集规格。
        path: 源文件路径，仅用于异常消息。
        header: CSV 首行切出的列名。

    返回：无。

    异常：
        `ContractError`: 缺必需列、有多余未知列、或出现重复列名。

    副作用：无。
    """
    seen: set[str] = set()
    duplicated: list[str] = []
    for name in header:
        if name in seen:
            duplicated.append(name)
        seen.add(name)
    if duplicated:
        raise ContractError(f"{path.name} 表头有重复列名：{duplicated}")
    known = set(spec.known_columns)
    unknown = sorted(set(header) - known)
    if unknown:
        raise ContractError(
            f"{path.name} 出现未登记的列 {unknown}；上游口径可能已变，"
            f"已知列见 ingest_hub 里 {spec.short} 的 mapping，确认后再放行"
        )
    missing = [name for name in spec.required if name not in header]
    if missing:
        raise ContractError(f"{path.name} 缺少必需列 {missing}")


def _iter_rows(path: Path, spec: HubDatasetSpec) -> Iterator[dict[str, str]]:
    """按列名映射逐行产出一份 CSV 的数据行。

    功能：
        读表头 → 校验 → 逐行产出 `{列名: 原值}` 字典。**不做任何类型转换**：
        转换放在构建器里做，这样「读」与「转」的失败原因不会混在一起。
        字段数不符的行立即报错——上游截断一列时，靠 `zip` 静默丢列会让后面
        所有值错位，那是最难查的一类问题。

    参数：
        path: 源文件路径。
        spec: 数据集规格，用于表头校验。

    返回：
        迭代器，每项一行字典。

    异常：
        `ContractError`: 空文件、表头不符、某行字段数与表头不符。

    副作用：
        打开并读取一个文件；生成器结束或关闭时文件随之关闭。
    """
    with path.open("r", encoding=csvio.CSV_ENCODING, newline="") as handle:
        reader = csv.reader(handle)
        try:
            header = tuple(next(reader))
        except StopIteration as err:
            raise ContractError(f"{path.name} 是空文件，连表头都没有") from err
        _validate_header(spec, path, header)
        width = len(header)
        for fields in reader:
            if not fields:
                continue
            if len(fields) != width:
                raise ContractError(
                    f"{path.name} 有数据行字段数 {len(fields)} 与表头 {width} 不符"
                )
            yield dict(zip(header, fields))


def _clean(value: str | None) -> str | None:
    """剥掉首尾空白并把「假空值」归一成 None。

    功能：
        上游脚本写出的空值不止空串一种，还有 `nan`/`NULL`/`--` 等。若只判空串，
        `Decimal('nan')` 会一路算到 SQLite 才炸，报错位置离病根很远。

    参数：
        value: CSV 原始字段值或 None。

    返回：
        去空白后的字符串；落在 `_NULL_TOKENS` 里时返回 None。

    异常：无。

    副作用：无。
    """
    if value is None:
        return None
    text = value.strip()
    if text.lower() in _NULL_TOKENS:
        return None
    return text


def _as_int(text: str) -> int:
    """把源字段转成整数。

    功能：
        走 `Decimal` 判是否真是整数：`'153325500.0'` 这类带 `.0` 的写法要接受
        （实测 `snapshot.vol` 就是这种），但 `'3.5'` 必须报错——有真小数说明
        上游换了单位，静默截断会把口径问题埋进库里。

    参数：
        text: 已去过空白的源字段。

    返回：
        整数。

    异常：
        `ContractError`: 无法解析、非有限数、或带非零小数位。

    副作用：无。
    """
    amount = _parse_decimal(text, "整数字段")
    if amount != amount.to_integral_value():
        raise ContractError(
            f"整数字段收到小数 {text!r}；可能是上游换了单位，需先确认口径"
        )
    return int(amount)


def _as_int_rounded(text: str) -> int:
    """把允许带小数的源字段按 ROUND_HALF_UP 归整成整数。

    功能：
        只给「DDL 是 INTEGER、源侧确实会写出小数」的列用（当前仅
        `event_block.vol`）。取整规则与 `money.py` 一致：`ROUND_HALF_UP`，
        不用内置 `round()`——后者是银行家舍入，`0.5` 会往偶数位走，同一份数据
        在不同位置得到不同结果，且这种偏差极难复查。

        `.0` 与真小数都接受，但非有限数仍要拦住（`NaN` 归整没有意义）。

    参数：
        text: 已去过空白的源字段。

    返回：
        归整后的整数。

    异常：
        `ContractError`: 无法解析或非有限数。

    副作用：无。
    """
    amount = _parse_decimal(text, "可归整整数字段")
    return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _parse_decimal(text: str, field_label: str) -> Decimal:
    """把源字段解析成有限 `Decimal`。

    功能：
        `_as_int` 与 `_as_int_rounded` 共用的解析段：先 `Decimal` 再判有限性。
        两个错误消息必须能分辨「不是数字」与「是数字但不是有限数」，否则
        `NaN` 与 `abc` 会被报成同一句话，排查时会走错方向。

    参数：
        text: 已去过空白的源字段。
        field_label: 出错时用于说明是什么类型的字段。

    返回：
        有限的 `Decimal`。

    异常：
        `ContractError`: 无法解析或非有限数。

    副作用：无。
    """
    try:
        amount = Decimal(text)
    except InvalidOperation as err:
        raise ContractError(f"{field_label}无法解析为数字：{text!r}") from err
    if not amount.is_finite():
        raise ContractError(f"{field_label}必须是有限数：{text!r}")
    return amount


def _as_real(text: str) -> float:
    """把源字段转成浮点数（比率专用）。

    功能：
        先 `Decimal` 解析再转 `float`，比直接 `float(text)` 好在两点：`'nan'`
        会被 `is_finite()` 拦住给出中文报错；带千分位的脏值也会在这里暴露。
        比率不是金额，规范 1.6 允许 REAL，故此处用 float 是规格要求，不是偷懒。

    参数：
        text: 已去过空白的源字段。

    返回：
        浮点数。

    异常：
        `ContractError`: 无法解析或非有限数。

    副作用：无。
    """
    try:
        amount = Decimal(text)
    except InvalidOperation as err:
        raise ContractError(f"比率字段无法解析为数字：{text!r}") from err
    if not amount.is_finite():
        raise ContractError(f"比率字段必须是有限数：{text!r}")
    return float(amount)


def _as_bool(text: str) -> int:
    """把源字段转成 0/1 布尔标志。

    功能：
        接受 `1/0`、`true/false`、`是/否` 三种写法，其余一律报错——布尔列一旦
        被当成别的含义（比如 `st` 列写进了 `*ST` 简写），库里的可交易判定会整体
        反转，这是不能靠默认值兜过去的错误。

    参数：
        text: 已去过空白的源字段。

    返回：
        `1` 或 `0`。

    异常：
        `ContractError`: 取值不在可接受集合内。

    副作用：无。
    """
    lowered = text.lower()
    if lowered in {"1", "true", "t", "是", "y", "yes"}:
        return 1
    if lowered in {"0", "false", "f", "否", "n", "no"}:
        return 0
    raise ContractError(f"布尔字段只接受 1/0，收到 {text!r}")


def _as_day(text: str) -> str:
    """把源日期字段规范化成 `YYYY-MM-DD`。

    功能：
        报表的 `REPORT_DATE`/`NOTICE_DATE` 有两种写法（`2026-09-30` 与带
        ` 00:00:00`），统一取前 10 位并校验是合法日期。**不转时区、不补零**：
        该列原样承载上游口径，本模块只做形状归一。

    参数：
        text: 已去过空白的源字段。

    返回：
        10 位带横线日期。

    异常：
        `ContractError`: 前 10 位不是合法 `YYYY-MM-DD`。

    副作用：无。
    """
    day = text[:_DAY_LENGTH]
    if not _is_dashed_date(day):
        raise ContractError(f"日期字段不是 YYYY-MM-DD：{text!r}")
    return day


def _as_cents(text: str, kind: str) -> int:
    """把源金额按单位换算成整数分。

    功能：
        三种单位分别交给 `money.py` 的三个入口，本函数只做分发，不自己乘数。
        规范 3.2-11 要求金额一律 `Decimal` + `ROUND_HALF_UP`，禁 float、禁内置
        `round()`——这个约束的落实点就在 `money.py`，任何本地乘法都会绕过它。

    参数：
        text: 已去过空白的源字段。
        kind: 单位标记，取 `_KIND_YUAN` / `_KIND_WAN` / `_KIND_YI`。

    返回：
        整数分。

    异常：
        `ContractError`: 无法解析或非有限数（由 `money.py` 抛出后包装）。

    副作用：无。
    """
    try:
        if kind == _KIND_WAN:
            return wan_to_cents(text)
        if kind == _KIND_YI:
            return yi_to_cents(text)
        return yuan_to_cents(text)
    except (ValueError, ArithmeticError) as err:
        raise ContractError(f"金额无法换算为整数分：{text!r}（{err}）") from err


def _convert(value: str | None, kind: str) -> object:
    """把源字段按转换标记转成落库值。

    功能：
        空值一律返回 None（由 SQLite 的可空列接住）；非空按标记分发。NOT NULL
        列的空值不在这里兜，由各构建器显式检查后报错——把「必填却空」与
        「可选为空」在代码层分开，才不会有「空值悄悄变成 0」的那类事故。

    参数：
        value: CSV 原始字段值或 None。
        kind: 转换标记。

    返回：
        落库值（str / int / float / None）。

    异常：
        `ContractError`: 取值无法按标记转换。

    副作用：无。
    """
    text = _clean(value)
    if text is None:
        return None
    if kind == _KIND_TEXT:
        return text
    if kind == _KIND_DAY:
        return _as_day(text)
    if kind == _KIND_INT:
        return _as_int(text)
    if kind == _KIND_INT_ROUND:
        return _as_int_rounded(text)
    if kind == _KIND_REAL:
        return _as_real(text)
    if kind == _KIND_BOOL:
        return _as_bool(text)
    return _as_cents(text, kind)


def _flag(value: object | None, default: int = 0) -> int:
    """把转换结果收成 0/1 整数。

    功能：
        `_convert` 的返回类型是 `object`，布尔列经它出来是 int 或 None。
        本函数统一成 `int`，缺列（如 `20261106` 那份没有 `delist_phase`）按
        `default` 处理——这条缺列是实测事实，不是数据错误。

    参数：
        value: 布尔转换结果。
        default: 值为 None 时的取值，缺省 0。

    返回：
        `0` 或 `1`。

    异常：无。

    副作用：无。
    """
    return default if value is None else int(str(value))


def _required(row: dict[str, str], column: str, path: Path) -> str:
    """取出一个必填文本字段，空值立即报错。

    功能：
        只用于 NOT NULL 的文本列。返回原值（不 trim 内部空格）——实测简称里有
        `万  科Ａ` 这种全角双空格，trim 会把证券简称改掉。

    参数：
        row: 一行源数据。
        column: 源列名。
        path: 源文件路径，仅用于异常消息。

    返回：
        去首尾空白后的非空字符串。

    异常：
        `ContractError`: 该列缺失或为空。

    副作用：无。
    """
    value = _clean(row.get(column))
    if value is None:
        raise ContractError(f"{path.name} 的必填列 {column} 为空")
    return value


def _build_generic(
    spec: HubDatasetSpec,
    row: dict[str, str],
    key_text: str,
    now: str,
    path: Path,
) -> tuple[object, ...]:
    """按 mapping 通用地把一行源数据拼成插入参数。

    功能：
        列序固定为 `key_cols(一个) + 各目标列 + created_at + updated_at`。
        必填文本列（`required` 里的）在此显式判空，其余走 `_convert`。

    参数：
        spec: 数据集规格。
        row: 一行源数据。
        key_text: 本份的键值（交易日轴是 `YYYY-MM-DD`，报告期轴是报告期日）。
        now: UTC 时间文本，`created_at`/`updated_at` 同取此值。
        path: 源文件路径，仅用于异常消息。

    返回：
        可直接交给 `executemany` 的参数元组。

    异常：
        `ContractError`: 必填列为空或取值无法转换。

    副作用：无。
    """
    values: list[object] = [key_text]
    for src, _dst, kind in spec.mapping:
        if src in spec.required and kind == _KIND_TEXT:
            values.append(_required(row, src, path))
        else:
            values.append(_convert(row.get(src), kind))
    values.extend((now, now))
    return tuple(values)


def _build_universe(
    row: dict[str, str],
    key_text: str,
    now: str,
    path: Path,
) -> tuple[object, ...]:
    """构建 `universe` 表的一行，并现算 `is_tradable`。

    功能：
        `universe` 的 `is_tradable` 在源文件里没有（源只有 `st` 与
        `delist_phase`），必须现算：`not st and not delist_phase`。
        **不许读可交易池文件**——两张表在库里并存正是为了互相校验，一张抄
        另一张就失去校验意义（`data-model.md` §2.9.2）。

    参数：
        row: 一行源数据。
        key_text: 本份日期。
        now: UTC 时间文本。
        path: 源文件路径，仅用于异常消息。

    返回：
        插入参数元组。

    异常：
        `ContractError`: 必填列为空或布尔值非法。

    副作用：无。
    """
    flag_st = _flag(_convert(row.get("st"), _KIND_BOOL))
    flag_delist = _flag(_convert(row.get("delist_phase"), _KIND_BOOL))
    is_tradable = 0 if (flag_st or flag_delist) else 1
    return (
        key_text,
        _required(row, "code", path),
        _required(row, "name", path),
        _required(row, "market", path),
        _required(row, "board", path),
        flag_st,
        flag_delist,
        is_tradable,
        now,
        now,
    )


def _build_pool(
    row: dict[str, str],
    key_text: str,
    now: str,
    path: Path,
) -> tuple[object, ...]:
    """构建 `tradable_pool` 表的一行。

    功能：
        与 `universe` 不同，本表的可交易标记直接取自源文件的 `tradable` 列，
        不现算——这张表本身就是「上游算好的池子」，重算就等于用自己的结论去
        校验自己的结论。三个布尔列都必需，缺一列就报错。

    参数：
        row: 一行源数据。
        key_text: 本份日期。
        now: UTC 时间文本。
        path: 源文件路径，仅用于异常消息。

    返回：
        插入参数元组。

    异常：
        `ContractError`: 必填列为空或布尔值非法。

    副作用：无。
    """
    return (
        key_text,
        _required(row, "code", path),
        _required(row, "name", path),
        _required(row, "market", path),
        _required(row, "board", path),
        _flag(_convert(row.get("st"), _KIND_BOOL)),
        _flag(_convert(row.get("delist_phase"), _KIND_BOOL)),
        _flag(_convert(row.get("tradable"), _KIND_BOOL)),
        now,
        now,
    )


def _build_snapshot(
    row: dict[str, str],
    key_text: str,
    now: str,
    path: Path,
) -> tuple[object, ...]:
    """构建 `snapshot` / `snapshot_etf` 表的一行，并处理停牌缺价。

    功能：
        `open`/`high`/`low`/`vol`/`amount` 五列在库内是 NOT NULL，但实测停牌股
        这五列全空（区间内 14 行，`is_suspended=1`）。两种选择：丢行或兜底。
        **丢行会让「份齐=行齐」的对账失效**（个股单份恒 4,606 行是重要核对点），
        所以选择兜底：开/高/低取当日 `last`，成交量与成交额补 0，并在回执里
        写明这是实现口径决定，不是源数据补全。

    参数：
        row: 一行源数据。
        key_text: 本份日期。
        now: UTC 时间文本。
        path: 源文件路径，仅用于异常消息。

    返回：
        插入参数元组。

    异常：
        `ContractError`: `code`/`name`/`last`/`prev_close` 为空。

    副作用：无。
    """
    code = _required(row, "code", path)
    name = _required(row, "name", path)
    last = _convert(row.get("last"), _KIND_YUAN)
    prev_close = _convert(row.get("prev_close"), _KIND_YUAN)
    if last is None or prev_close is None:
        raise ContractError(f"{path.name} 的 {code} 缺 last 或 prev_close，无法入档")
    # 停牌兜底：开高低无值时用最新价顶替，量额为 0；不丢行
    open_cents = _convert(row.get("open"), _KIND_YUAN) or last
    high_cents = _convert(row.get("high"), _KIND_YUAN) or last
    low_cents = _convert(row.get("low"), _KIND_YUAN) or last
    vol = _convert(row.get("vol"), _KIND_INT) or 0
    amount = _convert(row.get("amount"), _KIND_WAN) or 0
    return (
        key_text,
        code,
        name,
        last,
        prev_close,
        open_cents,
        high_cents,
        low_cents,
        vol,
        amount,
        _convert(row.get("turnover_rate"), _KIND_REAL),
        _convert(row.get("vol_ratio"), _KIND_REAL),
        _convert(row.get("amplitude"), _KIND_REAL),
        _convert(row.get("float_mv"), _KIND_YI),
        _convert(row.get("total_mv"), _KIND_YI),
        _convert(row.get("pb"), _KIND_REAL),
        _flag(_convert(row.get("is_suspended"), _KIND_BOOL)),
        # 外盘/内盘两列：单位股（源侧已 ×100）；旧份没有这两列 → None（库内 NULL）
        _convert(row.get("outer_vol"), _KIND_INT),
        _convert(row.get("inner_vol"), _KIND_INT),
        now,
        now,
    )


def _build_f10(
    row: dict[str, str],
    key_text: str,
    now: str,
    path: Path,
) -> tuple[tuple[object, ...], list[tuple[object, ...]]]:
    """构建 `f10` 主表一行与对应的 `f10_board` 概念行。

    功能：
        `boards` 是 `|` 与 `,` 混用的复合串，实测形如
        `深主板|广东|广东自贸区,跨境支付,区块链,互联网金融,深圳特区`：
        第 1 段是上市板 → `board`，第 2 段是省份 → `region`，第 3 段起是概念
        列表，按 `,` 拆开写进 `f10_board`（同份内去重，靠唯一键兜底）。
        原文整串另存 `boards_raw` 供追溯（不参与任何判定）。
        规范 1.6 禁止用逗号串存多值，这就是拆表的落实点。

    参数：
        row: 一行源数据。
        key_text: 本份日期。
        now: UTC 时间文本。
        path: 源文件路径，仅用于异常消息。

    返回：
        `(主表参数元组, 概念行列表)`。

    异常：
        `ContractError`: `code`/`name` 为空。

    副作用：无。
    """
    code = _required(row, "code", path)
    name = _required(row, "name", path)
    raw = _clean(row.get("boards"))
    board: str | None = None
    region: str | None = None
    board_rows: list[tuple[object, ...]] = []
    if raw is not None:
        segments = raw.split("|")
        if segments:
            board = segments[0].strip() or None
        if len(segments) > 1:
            region = segments[1].strip() or None
        names: list[str] = []
        for segment in segments[2:]:
            for token in segment.split(","):
                label = token.strip()
                if label and label not in names:
                    names.append(label)
        board_rows = [(key_text, code, label, now, now) for label in names]
    main_row = (
        key_text,
        code,
        name,
        _clean(row.get("industry")),
        board,
        region,
        raw,
        _convert(row.get("listing_date"), _KIND_DAY),
        _clean(row.get("province")),
        now,
        now,
    )
    return main_row, board_rows


def _build_audit(
    row: dict[str, str],
    key_text: str,
    now: str,
    path: Path,
) -> tuple[object, ...]:
    """构建 `event_audit` 表的一行，`name` 为空时按 `code` 兜底。

    功能：
        `event_audit.name` 是 NOT NULL，而上游 audit CSV 允许 `name` 为空（由
        `audit_a` 按 universe/历史表补名称，仍补不到的行 name 可能缺失）。这里
        对 `name` 单独兜底：去空白后为空就用 `code`，绝不把 NULL 送进 NOT NULL
        列；其余四列仍走通用转换（审计三列可空，缺了有 gap 记录）。

    参数：
        row: 一行源数据。
        key_text: 本份日期。
        now: UTC 时间文本。
        path: 源文件路径，仅用于异常消息。

    返回：
        插入参数元组，列序与 `audit` 的 mapping 一致。

    异常：
        `ContractError`: `code` 为空或取值无法转换。

    副作用：无。
    """
    code = _required(row, "code", path)
    name = _clean(row.get("name")) or code
    return (
        key_text,
        code,
        name,
        _convert(row.get("audit_type"), _KIND_TEXT),
        _convert(row.get("audit_firm"), _KIND_TEXT),
        _convert(row.get("report_date"), _KIND_DAY),
        now,
        now,
    )


def _build_row(
    spec: HubDatasetSpec,
    row: dict[str, str],
    key_text: str,
    now: str,
    path: Path,
) -> tuple[object, ...]:
    """按 spec 的 `special` 标记选择构建器。

    功能：
        把「哪类需要专用逻辑」集中在一处判断，写入层就不必知道具体是
        `universe` 还是 `snapshot`，只认 spec。`f10` 因为要产出两张表，
        走单独的 `_build_f10`，本函数不对它生效。

    参数：
        spec: 数据集规格。
        row: 一行源数据。
        key_text: 本份日期。
        now: UTC 时间文本。
        path: 源文件路径，仅用于异常消息。

    返回：
        插入参数元组。

    异常：
        `ContractError`: 必填列为空或取值非法。

    副作用：无。
    """
    if spec.special == "universe":
        return _build_universe(row, key_text, now, path)
    if spec.special == "pool":
        return _build_pool(row, key_text, now, path)
    if spec.special == "snapshot":
        return _build_snapshot(row, key_text, now, path)
    if spec.special == "audit":
        return _build_audit(row, key_text, now, path)
    return _build_generic(spec, row, key_text, now, path)


def _insert_sql(spec: HubDatasetSpec) -> str:
    """拼出一类数据集的整行 INSERT 语句。

    功能：
        列序与构建器产出的元组顺序严格一致：`columns + created_at + updated_at`。
        `columns` 显式给出时用它——`universe` 的 `is_tradable` 与 `f10` 的
        `board`/`region` 都是代码现算的，源文件里没有对应列，靠
        `key_cols + mapping` 推会漏掉它们，插入列数与参数元组对不上。
        表名与列名全部来自模块内的常量 spec，不含任何外部输入，故 f-string
        拼接是安全的（规范 3.2 禁的是把外部值拼进 SQL）。

    参数：
        spec: 数据集规格。

    返回：
        带 `?` 占位符的 INSERT 语句。

    异常：无。

    副作用：无。
    """
    if spec.columns:
        columns = list(spec.columns)
    else:
        columns = list(spec.key_cols) + [dst for _src, dst, _kind in spec.mapping]
    columns.extend(("created_at", "updated_at"))
    placeholders = ", ".join("?" for _ in columns)
    return f"INSERT INTO {spec.table} ({', '.join(columns)}) VALUES ({placeholders})"


def _clear_slice(conn: sqlite3.Connection, spec: HubDatasetSpec, key_value: str) -> int:
    """删掉某一份数据在目标表里的旧行。

    功能：
        重跑幂等的关键一步：先按该份的键删掉整片，再整片插入，得到的库与首次
        跑完完全相同——不依赖任何 UPSERT 冲突分支，也不怕源侧某天少给了行
        （稀疏事件表要是走累加，重跑一次就多一份）。

        **只删该片**，不 `DELETE` 整表：区间重跑（比如只补 12-04 那三天）不能
        把区间外的历史一起抹掉。

    参数：
        conn: 已处在事务中的连接。
        spec: 数据集规格。
        key_value: 该份的键值（交易日轴是 `YYYY-MM-DD`，报告期轴是报告期日）。

    返回：
        删除的行数。

    异常：
        sqlite3.Error: 语句执行失败时抛出（事务由调用方回滚）。

    副作用：
        删除目标表中该键的全部行。
    """
    clause = " AND ".join(f"{column} = ?" for column in spec.key_cols)
    params = tuple(key_value for _ in spec.key_cols)
    cursor = conn.execute(f"DELETE FROM {spec.table} WHERE {clause}", params)
    return cursor.rowcount


def _write_rows(
    conn: sqlite3.Connection,
    spec: HubDatasetSpec,
    rows: list[tuple[object, ...]],
    key_value: str,
) -> int:
    """把一批参数元组整片替换进目标表。

    功能：
        「清片 → 插入」两段式，两步都在调用方的事务里，中间失败会整体回滚，
        不会出现「删掉了没补上」的缺口（与 `store.ingest_since` 的 `--full`
        同一条设计）。

    参数：
        conn: 已处在事务中的连接。
        spec: 数据集规格。
        rows: 该份的全部参数元组。
        key_value: 该份的键值。

    返回：
        插入的行数。

    异常：
        sqlite3.Error: 语句执行失败时抛出。

    副作用：
        删并写目标表。
    """
    _clear_slice(conn, spec, key_value)
    if not rows:
        return 0
    conn.executemany(_insert_sql(spec), rows)
    return len(rows)


def _gap_reason(all_dates: dict[str, Path], day: str) -> tuple[str, str]:
    """判定某个缺失日该记哪种缺口原因。

    功能：
        按 `data-model.md` §2.9.8 的三值定义：
        ①`no_source` —— 该数据集在磁盘上**从未有过**当日或之前的任何一份文件；
        ②`not_generated` —— 此前有过份，只是当日没生成；
        ③`failed` —— 当日份存在但 meta 的 `as_of` 与文件名不符（在
           `_validate_metas` 阶段整体拦下并退 2，故本函数不产出它）。
        判定「此前」时比对的是**全盘**日期份（不限区间），否则区间首日的缺口
        会被误判成 `no_source`。

    参数：
        all_dates: 该数据集的全盘日期份（键为日期标识）。
        day: 缺失的交易日（紧凑格式）。

    返回：
        `(缺口原因, 补充说明)`。

    异常：无。

    副作用：无。
    """
    earliest = min(all_dates) if all_dates else None
    if earliest is not None and earliest <= day:
        return _GAP_NOT_GENERATED, f"当日无采集份；该数据集此前份最早 {earliest}"
    return _GAP_NO_SOURCE, f"磁盘上无该日及之前的任何一份；该数据集首份为 {earliest}"


def _insert_gap(
    conn: sqlite3.Connection,
    day: str,
    spec: HubDatasetSpec,
    reason: str,
    detail: str,
    now: str,
) -> None:
    """往 `ingest_gap` 写一条缺口。

    功能：
        按 `(as_of, dataset)` 唯一键写入，重跑覆盖而不是累加。`detail` 里带该
        数据集最早份的信息，便于事后分辨「从来没有」与「中途断了」。

    参数：
        conn: 已处在事务中的连接。
        day: 缺失的交易日（紧凑格式）。
        spec: 数据集规格。
        reason: 缺口原因，取 `no_source` / `not_generated`。
        detail: 补充说明。
        now: UTC 时间文本。

    返回：无。

    异常：
        sqlite3.Error: 写入失败时抛出（唯一键冲突或 CHECK 不满足）。

    副作用：
        写 `ingest_gap`。
    """
    conn.execute(
        """
        INSERT INTO ingest_gap
            (as_of, dataset, missing_reason, detail, detected_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (_dotted(day), spec.short, reason, detail, _DETECTED_BY_FILE, now, now),
    )


def _validate_metas(
    files: dict[str, dict[str, Path]], calendar: list[str]
) -> list[str]:
    """校验区间内每一份的 meta `as_of` 与文件名日期是否一致。

    功能：
        契约命令 4 把「某数据集 meta 的 `as_of` 与文件名日期不一致」定为退出码 2
        的触发条件。本函数在**任何写入之前**跑完，有问题的清单一次交回，调用方
        直接抛 `ContractError`，整批不落库——不会出现「灌了一半才发现某份是错的」。

        两条刻意的宽松（都是实测逼出来的，写进回执）：
        ①**没有 meta 的份不算不符**：实测 `lhb`/`block` 的 20261106/09/12 与
          `bank`/`connect` 的 20261108 无 meta，若算不符会凭空多 6 条 `failed`，
          与 `gaps_written=47` 锚点冲突；
        ②**只校验交易日历内的份**：`pct_watchlist_20261108`、`policy_20261108/21`
          的 meta 与文件名不符，但这三份都在非交易日（周日/周六），本就不入档，
          校验它们只会把一个与本区间无关的历史问题变成退出码 2。

    参数：
        files: 短名 → 日期份 → 路径。
        calendar: 区间内的交易日（紧凑格式）。

    返回：
        不符清单，每项形如 `'<短名> <日期> meta=... 文件名=...'`；空列表表示全过。

    异常：
        `ContractError`: meta 文件存在但不是合法 JSON。

    副作用：
        只读 meta 文件。
    """
    problems: list[str] = []
    for spec in _TRADING_SPECS:
        dated = files[spec.short]
        for day in calendar:
            path = dated.get(day)
            if path is None:
                continue
            meta_path = path.with_suffix(".meta.json")
            if not meta_path.is_file():
                continue
            try:
                payload = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as err:
                raise ContractError(f"{meta_path.name} 不是合法 JSON：{err}") from err
            declared = str(payload.get("as_of", ""))
            expected = _dotted(day)
            if declared and declared != expected:
                problems.append(f"{spec.short} {day} meta={declared} 文件名={expected}")
    return problems


def _build_calendar(
    files: dict[str, dict[str, Path]],
    date_from: date,
    date_to: date,
) -> list[str]:
    """由 `universe ∪ snapshot` 的日期份推出区间内的交易日历。

    功能：
        交易日历不写死、也不读外部日历文件——它必须由数据自己说明。两张核心表
        区间内各 21 份且都全齐，取并集就得到 21 个交易日，与 `data-model.md`
        §2.9.1 的实测日历逐日相同。

    参数：
        files: 短名 → 日期份 → 路径。
        date_from: 区间起日（含）。
        date_to: 区间止日（含）。

    返回：
        排序后的紧凑日期列表；一个都没有时返回空列表（由调用方判退 3）。

    异常：无。

    副作用：无。
    """
    from_text = _compact(date_from)
    to_text = _compact(date_to)
    days: set[str] = set()
    for short in ("universe", "snapshot"):
        days.update(files.get(short, {}))
    return sorted(day for day in days if from_text <= day <= to_text)


def _ingest_trading_dataset(
    conn: sqlite3.Connection,
    spec: HubDatasetSpec,
    dated: dict[str, Path],
    calendar: list[str],
    now: str,
    stat: HubIngestStat,
) -> None:
    """把一类交易日轴数据集在区间内的全部份灌进库，并记缺口。

    功能：
        逐日走日历：有份就整片替换入档，没份就写一条缺口。行数、份数、有份日期
        集合全部就地累加进 `stat`，供 `cmd_ingest_hub` 输出与算覆盖度。

        `f10` 是唯一要写两张表的（主表 + `f10_board`），其余都只写一张。

    参数：
        conn: 已处在事务中的连接。
        spec: 数据集规格。
        dated: 该数据集的全盘日期份。
        calendar: 区间内的交易日。
        now: UTC 时间文本。
        stat: 就地累加的统计对象。

    返回：无。

    异常：
        `ContractError`: 表头不符、字段数不符、必填列为空或取值非法。
        sqlite3.Error: 写入失败。

    副作用：
        写目标表与 `ingest_gap`；修改入参 `stat`。
    """
    present: set[str] = set()
    row_total = 0
    for day in calendar:
        path = dated.get(day)
        if path is None:
            reason, detail = _gap_reason(dated, day)
            _insert_gap(conn, day, spec, reason, detail, now)
            stat.gaps_total += 1
            if spec.judge:
                stat.gaps_judged += 1
            continue
        as_of_text = _dotted(day)
        if spec.special == "f10":
            main_rows: list[tuple[object, ...]] = []
            board_rows: list[tuple[object, ...]] = []
            for row in _iter_rows(path, spec):
                main_row, concepts = _build_f10(row, as_of_text, now, path)
                main_rows.append(main_row)
                board_rows.extend(concepts)
            row_total += _write_rows(conn, spec, main_rows, as_of_text)
            _clear_slice(conn, _F10_BOARD_SPEC, as_of_text)
            if board_rows:
                conn.executemany(_insert_sql(_F10_BOARD_SPEC), board_rows)
        else:
            rows = [
                _build_row(spec, row, as_of_text, now, path)
                for row in _iter_rows(path, spec)
            ]
            row_total += _write_rows(conn, spec, rows, as_of_text)
        present.add(day)
    stat.counts[spec.short] = len(present)
    stat.rows[spec.short] = row_total
    stat.present[spec.short] = present
    stat.ingested += len(present)


def _report_key(spec: HubDatasetSpec, row: dict[str, str], path: Path) -> str:
    """取出一行在报告期轴上的清片键值。

    功能：
        四张报表的行内 `REPORT_DATE` 有两种写法（`2026-09-30` 与带
        ` 00:00:00`），统一取前 10 位。`financial_derived` 的行内只有 `period`
        （`2026Q1`），归一成报告期末日，保证「`period` 与 `report_date` 同源」。

    参数：
        spec: 数据集规格。
        row: 一行源数据。
        path: 源文件路径，仅用于异常消息。

    返回：
        报告期日期，`YYYY-MM-DD`。

    异常：
        `ContractError`: 报告期字段缺失或形状不对。

    副作用：无。
    """
    if spec.short == "derived":
        return _normalize_period(_required(row, "period", path))
    raw = _required(
        row, "report_date" if spec.short == "working_capital" else "REPORT_DATE", path
    )
    day = raw[:_DAY_LENGTH]
    if not _is_dashed_date(day):
        raise ContractError(f"{path.name} 的报告期不是 YYYY-MM-DD：{raw!r}")
    return day


def _ingest_report_dataset(
    conn: sqlite3.Connection,
    spec: HubDatasetSpec,
    dated: dict[str, Path],
    now: str,
    stat: HubIngestStat,
) -> None:
    """把一类报告期轴数据集的全部份灌进库。

    功能：
        报告期轴不参与交易日判定，也不记交易日缺口（它本来就不是一日一份）。
        清片键取**行内**报告期而不是文件名：`derived_2026Q3.csv` 一份里含
        Q1/Q2/Q3 三期，按文件名清片会漏掉另外两期，重跑就变成累加。
        故先把整份按报告期分组，再逐组整片替换。

    参数：
        conn: 已处在事务中的连接。
        spec: 数据集规格。
        dated: 该数据集的全盘报告期份。
        now: UTC 时间文本。
        stat: 就地累加的统计对象。

    返回：无。

    异常：
        `ContractError`: 表头不符或必填列为空。
        sqlite3.Error: 写入失败。

    副作用：
        写目标表；修改入参 `stat`。
    """
    present: set[str] = set()
    row_total = 0
    for label, path in sorted(dated.items()):
        grouped: dict[str, list[tuple[object, ...]]] = {}
        for row in _iter_rows(path, spec):
            key = _report_key(spec, row, path)
            grouped.setdefault(key, []).append(
                _build_generic(spec, row, key, now, path)
            )
        for key, rows in sorted(grouped.items()):
            row_total += _write_rows(conn, spec, rows, key)
        present.add(label)
    stat.counts[spec.short] = len(present)
    stat.rows[spec.short] = row_total
    stat.present[spec.short] = present
    # 报告期轴没有区间过滤，扫到的每一份都入档，故与 files 的贡献逐份相等
    stat.ingested += len(present)


def _compute_coverage(stat: HubIngestStat, calendar: list[str]) -> None:
    """算两个覆盖度指标。

    功能：
        `days_all_tables` = 11 类判定集合全齐的交易日数；
        `days_core_only` = 4 张核心表全齐的交易日数。
        两者都在任何口径下可解释：前者随数据齐备度变化，后者恒等于日历天数
        （核心表若缺，说明采集链路断了，是另一个量级的问题）。
        数字一律由 `stat.present` 现算，不写死锚点。

    参数：
        stat: 就地累加的统计对象（已含各类有份日期集合）。
        calendar: 区间内的交易日。

    返回：无。

    异常：无。

    副作用：
        修改入参 `stat` 的两个天数计数。
    """
    for day in calendar:
        if all(day in stat.present.get(short, set()) for short in JUDGE_DATASETS):
            stat.days_all_tables += 1
        if all(day in stat.present.get(short, set()) for short in CORE_DATASETS):
            stat.days_core_only += 1


def ingest_range(
    conn: sqlite3.Connection,
    date_from: date,
    date_to: date,
    hub_root: Path | None = None,
) -> HubIngestStat:
    """把派生层某个区间的全部数据灌进库。

    功能：
        全流程：①扫全部 23 类的日期份 → ②由 `universe ∪ snapshot` 推交易日历
        → ③校验区间内 meta（不符整体退 2）→ ④单事务内逐类整片替换写入
        → ⑤逐日写缺口 → ⑥算覆盖度。
        整个写入在一个 `BEGIN IMMEDIATE` 事务里，中途任何异常整体回滚，不会留下
        「灌了一半」的库。

        缺口表在写入前**先清区间内的旧记录**再重写：数据补齐后重跑，旧缺口必须
        消失，否则「缺口数」会变成历史累计值而不是当前事实。清理范围严格限定在
        本次请求区间内，区间外的缺口不动。

    参数：
        conn: 已连接的库连接（外键已开、隐式事务已关）。
        date_from: 区间起日（含）。
        date_to: 区间止日（含）。
        hub_root: 派生层根目录；None 时用 `config.hub_root()`（按 hub 开关裁决
            legacy=BOT 只读区 / program=自产 `data/hub`）。

    返回：
        统计结果。

    异常：
        `DataMissingError`: 区间内一个交易日都没有（连 `universe` 与 `snapshot`
            的份都找不到），对应退出码 3。
        `ContractError`: meta 与文件名不符（退出码 2）、表头/字段数/取值不符。

    副作用：
        单事务写 24 张目标表与 `ingest_gap`。
    """
    now = utc_now_text()
    root = config.hub_root() if hub_root is None else hub_root
    files = {spec.short: _scan_files(spec, root) for spec in _ALL_SPECS}
    stat = HubIngestStat()
    stat.files = sum(len(dated) for dated in files.values())

    calendar = _build_calendar(files, date_from, date_to)
    if not calendar:
        raise DataMissingError(
            f"{root} 在 {date_from.isoformat()} ~ {date_to.isoformat()} 区间内"
            f"找不到任何 universe / snapshot 日期份，无法确定交易日历"
        )

    problems = _validate_metas(files, calendar)
    if problems:
        raise ContractError(
            "以下份的 meta.as_of 与文件名日期不一致，按契约退出码 2 拒绝入档："
            + "；".join(problems)
        )

    with db.transaction(conn):
        conn.execute(
            "DELETE FROM ingest_gap WHERE as_of BETWEEN ? AND ?",
            (_dotted(_compact(date_from)), _dotted(_compact(date_to))),
        )
        for spec in _TRADING_SPECS:
            _ingest_trading_dataset(conn, spec, files[spec.short], calendar, now, stat)
        for spec in _REPORT_SPECS:
            _ingest_report_dataset(conn, spec, files[spec.short], now, stat)
        _compute_coverage(stat, calendar)
    return stat

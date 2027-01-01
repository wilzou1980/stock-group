"""数据契约：CSV 列顺序、meta.json 必填字段与涨跌停价的唯一实现。

功能：
    把 `data-model.md` §3.1 / §3.3 与 `spec.md` FR-119~FR-121 里「写死的规矩」
    变成可 import 的常量与函数，避免各模块各抄一份列名、各算一遍涨跌停价：

    ①`CSV_COLUMNS` —— 16 个数据集的**真实列名与列数**（2026-12-04 实测表头；
      2026-12-24 补 snapshot_etf / lhb / block 三组，依据 BOT data_hub 12-22 份实测；
      2026-12-31 补 audit 五列，依据 csv-contracts §3.6.2）。
      列数契约「只增不减」（原 `check_daily.py` 的 5.14 条），少一列即 FAIL。
    ②`META_REQUIRED_FIELDS` —— `meta.json` 五个必填字段，缺一即 FAIL。
    ③`limit_prices()` —— 涨跌停价的唯一实现。必须 `Decimal` + `ROUND_HALF_UP`，
      禁用内置 `round()`：后者是银行家舍入，`10.05×1.1=11.055` 会被舍成 `11.05`
      而交易所口径是 `11.06`，直接导致涨停判定错、买卖被误判为失效。

    本模块只放**契约数据与纯函数**，不读文件、不碰数据库、不 import 上层模块。
    读取 CSV 一律走 `data/csvio.py`，它负责 `utf-8-sig` 与 BOM 差异；
    本模块只声明「应该有哪些列」。

参数：无。
返回：无。
异常：
    `limit_prices()` 在前收盘价或幅度无法转成 `Decimal` 时抛 `ValueError`。
副作用：无（纯数据与纯函数）。

依据：`data-model.md` §3.1 第 355~374 行、§3.2 第 375~382 行、§3.3 第 383~397 行；
      `spec.md` FR-119~FR-121；`data-model.md` §五「涨跌停价」；
      `contracts/csv-contracts.md` 各数据集小节。
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from stockgroup import config

# 涨跌停价换算后的小数位：交易所价格精确到分，即 0.01
_PRICE_STEP: Decimal = Decimal("0.01")

# 乘法用的单位 1，与 ratio 相加得到 1+pct、相减得到 1-pct
_ONE: Decimal = Decimal(1)


def limit_prices(prev_close: str, pct: str) -> tuple[Decimal, Decimal]:
    """按交易所口径计算涨停价与跌停价。

    功能：
        `涨停价 = prev_close × (1 + pct)`、`跌停价 = prev_close × (1 - pct)`，
        两者都 `quantize` 到 `0.01` 并采用 **`ROUND_HALF_UP`**（四舍五入）。

        **禁止用内置 `round()`**：它是银行家舍入（round-half-even），
        `round(11.055, 2)` 得 `11.05`，而交易所口径是 `11.06`；同理
        `round(9.225, 2)` 得 `9.22` 而非 `9.23`。一分之差会让「收盘价 == 涨停价」
        这条判定整体失效。也禁止 float 中间量：`float("10.05") * 1.1` 已经是
        `11.050000000000001`，再舍入的边界行为不可控。

    参数：
        prev_close: 前收盘价，字符串（保持十进制精度），如 `'10.05'`。
        pct: 板块涨跌幅幅度，字符串，主板 `'0.10'`、创业板/科创板 `'0.20'`。

    返回：
        `(涨停价, 跌停价)`，都是 `Decimal` 且为 `0.01` 的整数倍。

    异常：
        ValueError: `prev_close` 或 `pct` 无法解析为有限十进制数时抛出，
            消息里带原始入参，避免上层只看到裸 `InvalidOperation`。

    副作用：无（纯函数）。
    """
    try:
        prev = Decimal(str(prev_close))
        ratio = Decimal(str(pct))
    except (InvalidOperation, ValueError) as err:
        raise ValueError(
            f"涨跌停价入参无法解析：prev_close={prev_close!r} pct={pct!r}"
        ) from err
    if not prev.is_finite() or not ratio.is_finite():
        raise ValueError(
            f"涨跌停价入参必须是有限数：prev_close={prev_close!r} pct={pct!r}"
        )

    # 分别放大与压缩，再统一按 HALF_UP 收到分，两条线口径必须完全一致
    up = (prev * (_ONE + ratio)).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
    down = (prev * (_ONE - ratio)).quantize(_PRICE_STEP, rounding=ROUND_HALF_UP)
    return up, down


def board_price_limit_pct(board: str) -> str:
    """把可交易池的 `board` 列映射成涨跌幅幅度字符串。

    功能：
        `data-model.md` §五与 `spec.md` FR-121 要求板块幅度取 `board` 列：
        创业板与科创板 20%，其余（沪主板 / 深主板 / 北交所）10%。
        返回**字符串**而不是 `Decimal`，是为了让它能直接喂给 `limit_prices()` 的
        第二个参数，保持「入参即字符串」的单一约定，避免调用侧再做一次转换。

    参数：
        board: 可交易池 CSV 的 `board` 列取值，如 `'沪主板'` / `'创业板'`。

    返回：
            `'0.20'`（创业板、科创板）或 `'0.10'`（其它）。

    异常：
        无。未知板块一律按 10% 处理——这是保守口径：把 20% 的票当 10% 算会让
        涨停判定偏松（误判为涨停），反之偏紧，宁紧不松。

    副作用：无（纯函数）。
    """
    normalized = str(board).strip()
    if "创业板" in normalized or "科创" in normalized:
        return str(config.PRICE_LIMIT_GEM)
    return str(config.PRICE_LIMIT_MAIN)


# ===== CSV 列契约（data-model.md §3.1 实测表头，逐字照抄，不许改顺序）=====

# 标的池基础清单，**只有 5 列、没有 delist_phase**；它是冻结清单，不许用来判 ST
UNIVERSE_COLUMNS: tuple[str, ...] = ("code", "name", "market", "board", "st")

# 行情层即时快照，9 列；供 quotes 校验与「当日价」兜底
QUOTES_LATEST_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "last",
    "prev_close",
    "open",
    "high",
    "low",
    "vol",
    "amplitude",
)

# 派生层标的池当日份，6 列；比 universe.csv 多 delist_phase
UNIVERSE_DAILY_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "market",
    "board",
    "st",
    "delist_phase",
)

# 可交易池当日份，7 列；比上一张多 tradable，12-04 实测 4,423 行
TRADABLE_POOL_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "market",
    "board",
    "st",
    "delist_phase",
    "tradable",
)

# 收盘快照当日份，旧形态 16 列；2026-12-04 起前五列价格改由 Wind 首发（口径变更 snapshot_price_cols）
# 2027-01-04 起写盘改新形态 SNAPSHOT_COLUMNS_EXTENDED（18 列），旧常量保留供读历史份与按日裁决
SNAPSHOT_COLUMNS: tuple[str, ...] = (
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

# ETF 收盘快照当日份，18 列；= SNAPSHOT_COLUMNS 16 列 + pct_chg + as_of（Q-12 拍板）
# 实测依据：BOT data_hub/收盘快照/snapshot_etf_20261222.csv 表头 18 列（2026-12-24 开发经理核对）
SNAPSHOT_ETF_COLUMNS: tuple[str, ...] = (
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
    "pct_chg",
    "as_of",
)

# 2027-01-04 起收盘快照末尾追加的两列（外盘/内盘，单位股），顺序固定
SNAPSHOT_OUTER_INNER_COLUMNS: tuple[str, ...] = ("outer_vol", "inner_vol")

# 外盘/内盘两列的生效日（含当日）：目标日 >= 该日写 18/20 列，之前仍写 16/18 列
SNAPSHOT_OUTER_INNER_EFFECTIVE_DATE: str = "2027-01-04"

# 收盘快照新形态，18 列 = 旧 16 列 + 末尾 outer_vol、inner_vol
SNAPSHOT_COLUMNS_EXTENDED: tuple[str, ...] = (
    SNAPSHOT_COLUMNS + SNAPSHOT_OUTER_INNER_COLUMNS
)

# ETF 收盘快照新形态，20 列 = 旧 18 列 + 末尾 outer_vol、inner_vol
SNAPSHOT_ETF_COLUMNS_EXTENDED: tuple[str, ...] = (
    SNAPSHOT_ETF_COLUMNS + SNAPSHOT_OUTER_INNER_COLUMNS
)

# 读取侧接受的两种形态：历史份 16/18 列与新份 18/20 列都放行，未知列与列序错仍报错
SNAPSHOT_COLUMN_VARIANTS: tuple[tuple[str, ...], ...] = (
    SNAPSHOT_COLUMNS,
    SNAPSHOT_COLUMNS_EXTENDED,
)
SNAPSHOT_ETF_COLUMN_VARIANTS: tuple[tuple[str, ...], ...] = (
    SNAPSHOT_ETF_COLUMNS,
    SNAPSHOT_ETF_COLUMNS_EXTENDED,
)

# 龙虎榜当日份，10 列；实测 BOT data_hub/事件/lhb_20261222.csv 表头 10 列（设计 §3.1 写 14 列，以实测为准）
LHB_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "date",
    "reason",
    "buy_amt",
    "sell_amt",
    "net_amt",
    "deal_amt",
    "change_pct",
    "turnover_rate",
)

# 大宗交易当日份，11 列；实测 BOT data_hub/事件/block_20261222.csv 表头 11 列（设计 §3.1 写 15 列，以实测为准）
BLOCK_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "date",
    "price",
    "vol",
    "amount",
    "premium_pct",
    "buyer",
    "seller",
    "close",
    "change_pct",
)

# 资金流当日份，21 列；四窗口各带 status，Wind 与东财两套 20/60 日并列
MONEYFLOW_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "flow_last_date",
    "main_net",
    "main_net_status",
    "main_net_5d",
    "main_net_5d_status",
    "main_net_20d",
    "main_net_20d_pct",
    "days_20d",
    "main_net_60d",
    "main_net_60d_pct",
    "days_60d",
    "d1_tx",
    "d5_tx",
    "wind_main_net_20d",
    "wind_main_net_20d_pct",
    "wind_days_20d",
    "wind_main_net_60d",
    "wind_main_net_60d_pct",
    "wind_days_60d",
)

# 估值表（第一套）当日份，11 列；注意 pe_pct 实测整列为空，必须进 gaps
VALUATION_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "pe_ttm",
    "pe_pct",
    "pb",
    "pb_pct",
    "ps_ttm",
    "ps_pct",
    "dv_ratio",
    "as_of_date",
    "src",
)

# 估值分位表（第二套，本地算），9 列；真正的 5 年分位在 pe_pct_5y
PCT_LOCAL_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "pe_ttm",
    "pe_pct_5y",
    "pe_n",
    "pe_reliable",
    "as_of_date",
    "src",
    "note",
)

# 自选名单分位表（第三套），15 列；12-04 实测 35 行，上限 40（拍板 Q-08）
PCT_WATCHLIST_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "pe_pct_5y",
    "pb_pct_5y",
    "ps_pct_5y",
    "dv_ratio",
    "as_of",
    "src",
    "window",
    "pe_ttm",
    "pb",
    "ps_ttm",
    "pe_window_days",
    "pb_window_days",
    "ps_window_days",
)

# 年报审计意见表，5 列（csv-contracts §3.6.2；report_date 固定 2025-12-31 年报口径）
AUDIT_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "audit_type",
    "audit_firm",
    "report_date",
)

# 财务指标当日份，33 列；七条基本面判据的数据来源
INDICATORS_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "report_date",
    "report_name",
    "eps",
    "eps_ly",
    "eps_ttm",
    "eps_kcf",
    "bps",
    "np_ytd",
    "np_ly",
    "np_ttm",
    "np_kcf_ytd",
    "np_kcf_ttm",
    "rev_ytd",
    "rev_ly",
    "rev_ttm",
    "rev_yoy",
    "np_yoy",
    "kcf_yoy",
    "roe_w",
    "roe_kcf",
    "net_margin",
    "gross_margin",
    "debt_ratio",
    "cfps",
    "close",
    "pb",
    "pe_ttm",
    "pe_status",
    "np_total",
    "cf_to_np",
    "cf_to_np_status",
)

# 基础资料当日份，6 列；行业与板块标签
F10_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "industry",
    "boards",
    "listing_date",
    "province",
)

# 行情索引当日份，6 列；价对账的另一侧（snapshot.last vs last_close）
PRICE_INDEX_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "rows",
    "first_day",
    "last_day",
    "last_close",
)

# 数据集名 → 列契约；键与 data_hub 下子目录名对应，供 check 与 ingest-hub 共用
CSV_COLUMNS: dict[str, tuple[str, ...]] = {
    "universe": UNIVERSE_COLUMNS,
    "quotes_latest": QUOTES_LATEST_COLUMNS,
    "universe_daily": UNIVERSE_DAILY_COLUMNS,
    "tradable_pool": TRADABLE_POOL_COLUMNS,
    "snapshot": SNAPSHOT_COLUMNS_EXTENDED,
    "snapshot_etf": SNAPSHOT_ETF_COLUMNS_EXTENDED,
    "moneyflow": MONEYFLOW_COLUMNS,
    "valuation": VALUATION_COLUMNS,
    "pct_local": PCT_LOCAL_COLUMNS,
    "pct_watchlist": PCT_WATCHLIST_COLUMNS,
    "audit": AUDIT_COLUMNS,
    "indicators": INDICATORS_COLUMNS,
    "f10": F10_COLUMNS,
    "price_index": PRICE_INDEX_COLUMNS,
    "lhb": LHB_COLUMNS,
    "block": BLOCK_COLUMNS,
}


def outer_inner_effective(day: date) -> bool:
    """判断目标日是否已到外盘/内盘两列的生效日。

    功能：按目标日裁决——`day >= 2027-01-04` 为真（写 18/20 列），
        之前为假（仍写 16/18 列）；历史份不追改。
        日期比较用 ISO 文本（`YYYY-MM-DD` 字典序即时间序），不依赖 locale。

    参数：
        day: 目标交易日。

    返回：
        True 表示新形态生效。

    异常：无。

    副作用：无（纯函数）。
    """
    return day.isoformat() >= SNAPSHOT_OUTER_INNER_EFFECTIVE_DATE


def snapshot_columns_for(day: date) -> tuple[str, ...]:
    """按目标日给出收盘快照当日份的输出列契约。

    功能：`day >= 2027-01-04` 给新形态 18 列（末尾 outer_vol、inner_vol），
        之前给旧形态 16 列。

    参数：
        day: 目标交易日。

    返回：
        该目标日应写的列名元组。

    异常：无。

    副作用：无（纯函数）。
    """
    if outer_inner_effective(day):
        return SNAPSHOT_COLUMNS_EXTENDED
    return SNAPSHOT_COLUMNS


def snapshot_etf_columns_for(day: date) -> tuple[str, ...]:
    """按目标日给出 ETF 收盘快照当日份的输出列契约。

    功能：`day >= 2027-01-04` 给新形态 20 列（末尾 outer_vol、inner_vol），
        之前给旧形态 18 列。

    参数：
        day: 目标交易日。

    返回：
        该目标日应写的列名元组。

    异常：无。

    副作用：无（纯函数）。
    """
    if outer_inner_effective(day):
        return SNAPSHOT_ETF_COLUMNS_EXTENDED
    return SNAPSHOT_ETF_COLUMNS


# ===== 可选数据集 =====
# 事件层与政策层是稀疏数据（最新只到 20261201），**不可断言当日必有**；
# 断言它们存在会让 12-04 这类日子整轮 FAIL，而缺它们不影响任何判据
OPTIONAL_DATASETS: frozenset[str] = frozenset({"lhb", "policy"})

# ===== meta.json 必填字段（data-model.md §3.3）=====

# 五个必填字段，缺一即 FAIL；顺序即报错时的展示顺序
META_REQUIRED_FIELDS: tuple[str, ...] = (
    "as_of",
    "generated_at",
    "rows",
    "source",
    "gaps",
)

# grep 复核命令（写进报错消息，便于当场定位漏读的文件）
CSV_READ_GREP: str = 'grep -rn "open(.*\\.csv" stockgroup/'

# ===== moneyflow 状态枚举（csv-contracts.md 实测三值全集）=====

# 三个合法状态值；出现第四值即 FAIL，不许静默归类
MONEYFLOW_STATUS_VALUES: frozenset[str] = frozenset(
    {"real", "zero_unverified", "missing"}
)

# ===== m1_mode 三态（csv-contracts.md 第 133~142 行，唯一合法实现）=====

# 完整口径：Wind 20 日有值
M1_MODE_FULL: str = "full"

# 降级口径：Wind 20 日空且非停牌，改用东财 20 日兜底
M1_MODE_LITE: str = "lite"

# 不可判：停牌或当日/5 日基础列缺失
M1_MODE_NONE: str = "none"

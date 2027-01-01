"""报告中间结构：报告要显示的每个数先在这里定好结构，渲染层只负责排版。

功能：
    定义十一个只读数据载体（`HoldingLine` … `Attachment` / `ReportModel`）与四个取数原语。
    `brief` / `wechat` / `mail` 三个渲染出口全部只读 `ReportModel`，这样做的直接好处
    是**一个数只算一次**：团队合计、仓位比例、收益率这些派生量集中在一处，
    四个出口不可能出现三套口径（`plan.md:197`）。

    另外两条硬约束落在这里：
    ①**金额一律整数分**：结构里所有金额字段都以 `_cents` 结尾、类型是 `int`，
      元只在渲染时才换算，且换算统一走 `account/ledger.py:cents_to_yuan`，
      本模块不写第二套除法（规范 3.2-11：禁 float、禁内置 `round()`）；
    ②**不连库不读 CSV**：`plan.md:212` 的硬规则是本包不得导入 `sqlite3` 与 `csv`
      两个模块（`grep` 自检见 `cli-contracts.md` §8.1）。
      取数归 `cli/report_run.py`，本模块只做纯数据变换。

    本文件只装「结构 + 取数原语」。装配函数（`build_account` 等）与两条自检判据
    在 `report/model_build.py`，文本渲染在 `report/text.py`。这样拆是为了守
    规范 Q-23 的单文件 600 行上限——九个 dataclass 的 docstring 是规范 §2.3/§2.4
    的强制内容，压掉即违反 D-07/D-08，所以只能拆文件（`cli-contracts.md` §8.1）。

参数：无（模块级只定义结构与纯函数）。
返回：无（无模块级状态）。
异常：
    `TypeError`: 入参类型不是整数分 / 十进制数时抛出（`bool` 与 `float` 一律不放行）。
    `ValueError`: 载荷缺必需键、或无法转成十进制数时抛出。
    报告宁可当场炸掉，也不出一份数字来路不明的简报。
副作用：无（本模块不读写任何外部资源）。

依据：`contracts/cli-contracts.md` 命令 8 与 §8.1 职责表、
      `contracts/csv-contracts.md:186-193`（十节标题与四份产物结构）、
      `plan.md:197/212`、`spec.md` FR-135/FR-155。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

# 十节标题，逐字取自 `csv-contracts.md:188`。单列成常量而不是散在渲染代码里，
# 是为了让「十节齐备」这条自检能靠一份清单去核，而不是靠人去数渲染函数里写了几个标题
BRIEF_SECTION_TITLES: tuple[str, ...] = (
    "一、当日结论",
    "二、逐人四段",
    "三、团队合计",
    "四、次日交易计划汇总",
    "五、筛选摘要",
    "六、数据与口径变更",
    "七、待用户拍板",
    "八、附件清单",
    "九、Chief 独立复核记录",
    "十、收尾记录与跳过标记",
)

# 九类禁写内容（`csv-contracts.md:189` 逐条），微信 txt 里一个字都不许出现。
# 这份清单是 `wechat.py` 的机器化判据，CLI 落盘后再扫一遍（双保险）
WECHAT_FORBIDDEN_KEYWORDS: tuple[str, ...] = (
    "筛选第一层",
    "七条基本面",
    "指数涨跌",
    "A/B/C/D",
    "十判据",
    "资金四象限",
    "数据刷新",
    "口径变更",
    "成交明细",
)

# 比率保留四位小数的刻度：与 `ledger` 同口径，避免三处各写一个数。
# 公开而不是私有，是因为 `model_build.py` 与 `text.py` 都要用它做量化——
# 让每个文件各写一份 `Decimal("0.0001")` 才是真正的隐患
RATIO_STEP: Decimal = Decimal("0.0001")

# 百分比的基数，写成具名常量避免各处散落魔法数 100
PERCENT_BASE: Decimal = Decimal(100)


@dataclass(frozen=True, slots=True)
class HoldingLine:
    """一行持仓（简报第二段持仓表 / 微信「持仓情况」的一只）。

    功能：承载单只持仓的展示字段。`last_cents` 取不到时为 `None`——
        **不允许用 0 占位**，0 是真实价格（`cli-contracts.md` D.4）。

    参数：
        code: 6 位股票代码。
        name: 证券简称。
        qty: 持有股数（股，不是手）。
        cost_px_cents: 含费成本价（分/股）。
        last_cents: 当日收盘价（分）；无数据为 `None`。
        market_value_cents: 当日市值（分）；无收盘价时为 `None`。
        stop_price_cents: 止损价（分）；0 表示该线不参与判定。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    code: str  # 6 位股票代码
    name: str  # 证券简称
    qty: int  # 持有股数（股）
    cost_px_cents: int  # 含费成本价（分/股）
    last_cents: int | None  # 当日收盘价（分），无数据为 None
    market_value_cents: int | None  # 当日市值（分），无收盘价为 None
    stop_price_cents: int  # 止损价（分），0 表示无该线


@dataclass(frozen=True, slots=True)
class OrderLine:
    """一行次日挂单计划（简报第四节 / 微信「次日交易计划」的一条）。

    功能：`price_cents` 为 `None` 表示「按次日开盘价成交」（甲类三条结构线触发
        后的市价清仓），渲染层据此写「开盘市价」，**不许写成 0.00 元**。

    参数：
        code: 6 位股票代码。
        name: 证券简称；载荷里的挂单不带头寸名称，由装配层按代码回查，查不到为空串。
        qty: 卖出股数；`0` 表示载荷未给数量，渲染时写未知。
        side: 方向，本批恒为 `卖出`。
        source: 防线来源（如 `甲-颈线` / `乙-5%线`）。
        op_type: 操作类型（`止损` / `止盈`）。
        price_cents: 触发价（分）；`None` 表示按次日开盘价成交。
        deferred: 是否顺延到下一交易日。
        close_reason: 清仓原因。
        reason: 判定说明。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    code: str  # 6 位股票代码
    name: str  # 证券简称，查不到为空串
    qty: int  # 卖出股数，0 表示未给
    side: str  # 方向，本批恒为卖出
    source: str  # 防线来源
    op_type: str  # 操作类型：止损 / 止盈
    price_cents: int | None  # 触发价（分），None 表示次日开盘价成交
    deferred: bool  # 是否顺延到下一交易日
    close_reason: str  # 清仓原因
    reason: str  # 判定说明


@dataclass(frozen=True, slots=True)
class MonitorLine:
    """一行次日条件监控（简报第四节账户段「条件监控（次日）」表的一行）。

    功能：对应 `trader` 载荷的 `monitors` 键（2026-12-31 起逐线分行，每持仓
        0–4 行，来源见 `cli/monitors.py::monitors_payload`）。它不进 `orders`、不参与
        `settle-orders` 成交判定，只是把每条线的「甲/乙」触发规则摆出来。

    参数：
        code: 6 位股票代码。
        name: 证券简称，查不到为空串。
        side: 方向，本批恒为 `卖出`。
        line_cents: 本行线价（分）；线价 ≤ 0 的行不出现在此表。
        line_type: 线名（`止损价` / `颈线` / `吊灯` / `5%线`）。
        five_line_cents: 5% 硬止损线价（分），即 `Holding.hard_stop_line_cents()`。
        qty: 全仓监控股数（股）。
        trigger_rule: 触发规则固定文本，逐字取自契约 §2.1。
        trigger_status: 触发状态（`已触发` / `未触发`），逐字取自载荷。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    code: str  # 6 位股票代码
    name: str  # 证券简称
    side: str  # 方向：恒为卖出
    line_cents: int  # 本行线价（分）
    line_type: str  # 线名：止损价 / 颈线 / 吊灯 / 5%线
    five_line_cents: int  # 5% 硬止损线价（分）
    qty: int  # 全仓监控股数（股）
    trigger_rule: str  # 触发规则固定文本
    trigger_status: str  # 触发状态：已触发 / 未触发


@dataclass(frozen=True, slots=True)
class TradeLine:
    """一行当日成交（简报第二段「今日交易」表的一行）。

    功能：只用于简报 md。微信 txt 按白名单**不列成交明细**（九类禁写之一）。

    参数：
        code / name: 代码与简称。
        side: 方向（买入 / 卖出）。
        qty: 成交股数。
        price_cents: 成交价（分）。
        fee_cents: 手续费（分）。
        tax_cents: 印花税（分）。
        op_type: 操作类型。
        reason: 成交原因。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    code: str  # 6 位股票代码
    name: str  # 证券简称
    side: str  # 方向：买入 / 卖出
    qty: int  # 成交股数
    price_cents: int  # 成交价（分）
    fee_cents: int  # 手续费（分）
    tax_cents: int  # 印花税（分）
    op_type: str  # 操作类型
    reason: str  # 成交原因


@dataclass(frozen=True, slots=True)
class AccountSummary:
    """单个交易员账户的当日全貌（简报一段、微信一节、邮件一块）。

    功能：把 `trader` 载荷里分散的数字收成具名字段，并补两个载荷里没有的派生量：
        仓位比例（见 `position_ratio`）与前一交易日总资产（团队当日收益率的公共分母）。

    参数：
        trader_id: 账户标识（`rightlong` / `leftlong` / `right`）。
        trader_name: 中文名，取 `config.ACCOUNT_TRADER_NAMES`。
        total_asset_cents: 总资产（分）。
        principal_cents: 本金（分）。
        profit_cum_cents: 累计盈亏（分）。
        profit_cum_pct: 累计收益率（百分点，4 位小数）。
        profit_day_cents: 当日盈亏（分）。
        profit_day_pct: 当日收益率（百分点，4 位小数）。
        cash_cents: 可用资金（分）。
        market_value_cents: 持仓市值（分）。
        prev_total_cents: 前一交易日总资产（分）；首日无前一日为 `None`。
        holdings: 在手持仓明细。
        orders: 次日挂单计划。
        monitors: 次日条件监控（可为空元组；空账户如实为空，不占位）。
        trades: 当日成交明细。
        candidate_count: 当日候选只数。
        leftlong_gate_note: Wind 缺失期左长 ① 不可判的报告说明行（其余为空串）。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    trader_id: str  # 账户标识
    trader_name: str  # 中文名
    total_asset_cents: int  # 总资产（分）
    principal_cents: int  # 本金（分）
    profit_cum_cents: int  # 累计盈亏（分）
    profit_cum_pct: Decimal  # 累计收益率（百分点）
    profit_day_cents: int  # 当日盈亏（分）
    profit_day_pct: Decimal  # 当日收益率（百分点）
    cash_cents: int  # 可用资金（分）
    market_value_cents: int  # 持仓市值（分）
    prev_total_cents: int | None  # 前一交易日总资产（分）
    holdings: tuple[HoldingLine, ...]  # 在手持仓明细
    orders: tuple[OrderLine, ...]  # 次日挂单计划
    monitors: tuple[MonitorLine, ...]  # 次日条件监控（可为空元组）
    trades: tuple[TradeLine, ...]  # 当日成交明细
    candidate_count: int  # 当日候选只数
    leftlong_gate_note: str = ""  # Wind 缺失期左长①不可判说明行（其余为空串）

    @property
    def position_ratio(self) -> Decimal:
        """算该账户仓位百分点（持仓市值 ÷ 总资产 × 100）。

        功能：总资产非正时返回 0（不抛除零错、不返回 NaN）——那种情况只可能是
            账户数据被改坏，`check_team_balance()` 会先一步拦住不平的账。

        参数：无（读自身字段）。

        返回：仓位百分点，保留 4 位小数（如满仓 `100.0000`、半仓 `50.0000`、
            空仓 `0.0000`）；与 `ratio_text` 的百分点口径一致，渲染层不加不乘。

        异常：无。
        副作用：无。
        """
        return ratio(self.market_value_cents, self.total_asset_cents)


@dataclass(frozen=True, slots=True)
class TeamSummary:
    """三人合计（简报第三节的「团队合计」列）。

    功能：逐列求和，并另算两个比率——累计收益率分母恒为**三份本金之和**；
        当日收益率分母是**前一交易日团队总资产**，不是当日总资产
        （与 `ledger.daily_return_pct` 同口径）。前值不可得时当日收益率按 0 处理、
        `prev_total_cents` 为 `None`，渲染层据此写说明而不是编一个数。

    参数：
        total_asset_cents: 三账户总资产之和（分）。
        cash_cents: 三账户可用资金之和（分）。
        market_value_cents: 三账户持仓市值之和（分）。
        profit_cum_cents: 三账户累计盈亏之和（分）。
        profit_cum_pct: 累计收益率（百分点，分母为三份本金之和）。
        profit_day_cents: 三账户当日盈亏之和（分）。
        profit_day_pct: 当日收益率（百分点，分母为团队前一日总资产）。
        prev_total_cents: 团队前一交易日总资产（分）；不可得为 `None`。
        principal_cents: 三份本金之和（分）。
        holding_count: 三账户持仓只数之和。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    total_asset_cents: int  # 总资产合计（分）
    cash_cents: int  # 可用资金合计（分）
    market_value_cents: int  # 持仓市值合计（分）
    profit_cum_cents: int  # 累计盈亏合计（分）
    profit_cum_pct: Decimal  # 累计收益率（百分点）
    profit_day_cents: int  # 当日盈亏合计（分）
    profit_day_pct: Decimal  # 当日收益率（百分点）
    prev_total_cents: int | None  # 团队前一交易日总资产（分）
    principal_cents: int  # 三份本金之和（分）
    holding_count: int  # 持仓只数合计

    @property
    def position_ratio(self) -> Decimal:
        """算团队仓位百分点（市值合计 ÷ 总资产合计 × 100）。

        功能：与单账户同口径，分母非正时返回 0。

        参数：无（读自身字段）。

        返回：仓位百分点，保留 4 位小数（与单账户同口径）。

        异常：无。
        副作用：无。
        """
        return ratio(self.market_value_cents, self.total_asset_cents)


@dataclass(frozen=True, slots=True)
class TierCounts:
    """一套筛选口径的四档只数。

    功能：`total` 由四档相加得到，不单独入参——「`total == pool`」这条自洽判据
        由装配层校验，本结构只承载数字。

    参数：
        tier_a / tier_b / tier_c / tier_d: A~D 各档只数。
        pool: 该口径的对照池只数（可交易池）。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    tier_a: int  # A 档只数
    tier_b: int  # B 档只数
    tier_c: int  # C 档只数
    tier_d: int  # D 档只数
    pool: int  # 对照池只数

    @property
    def total(self) -> int:
        """返回四档合计只数。

        功能：四档相加，供「`total == pool`」自洽判据使用。

        参数：无（读自身字段）。

        返回：四档之和。

        异常：无。
        副作用：无。
        """
        return self.tier_a + self.tier_b + self.tier_c + self.tier_d


@dataclass(frozen=True, slots=True)
class ScreenSummary:
    """筛选摘录（简报第五节的数据底）。

    功能：只承载对外要展示的少数几项。明细行不进本结构——`全量明细_<d>.csv`
        由 `screen` 自行落盘，report 只做自证不复写（`cli-contracts.md:302`）。

    参数：
        main: 主口径（Wind20 + 东财兜底）四档。
        east: 第二套全东财 20 日口径四档。
        m1_mode_full / lite / none: M1 三段口径只数。
        board_other: 板块无法归类只数。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    main: TierCounts  # 主口径四档
    east: TierCounts  # 第二套全东财口径四档
    m1_mode_full: int  # M1 full 段只数
    m1_mode_lite: int  # M1 lite 段只数
    m1_mode_none: int  # M1 none 段只数
    board_other: int  # 板块无法归类只数


@dataclass(frozen=True, slots=True)
class FunnelStat:
    """右交漏斗的分级计数（自检 `funnel` 项的输入）。

    功能：键名与 `traders/right.py:scan_shape_pool` 的 `stat` 逐字对齐。闭合判据是
        `qual − no_data − too_short − pool_out − no_shape == graded`；
        `no_break` 是「有多少只确认突破」的诊断量，**不进减项**。

    参数：
        total: 剔 ST 与退市整理后的池（漏斗第 1 项，不是全池 4,606）。
        qual: 过亏损过滤后的资格池。
        no_data / too_short / pool_out / no_shape: 四个减项。
        graded: 形态池（漏斗末尾，等于 A+B+C+D）。
        no_break: 未确认突破只数（诊断量）。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    total: int  # 剔 ST 与退市后的池
    qual: int  # 资格池
    no_data: int  # 无数据减项
    too_short: int  # K 线不足减项
    pool_out: int  # 出池减项
    no_shape: int  # 无形态减项
    graded: int  # 形态池
    no_break: int  # 未确认突破只数（诊断量）


@dataclass(frozen=True, slots=True)
class CaliberChange:
    """一条口径变更（简报第六节 / 第七节的原料）。

    功能：对应 `caliber` 表一行。第七节只列**当日新增**的口径变更，不自己编
        没有来源的待拍板项。

    参数：
        effective_date: 该口径生效日 `YYYY-MM-DD`。
        item: 口径项（小写蛇形）。
        value: 取值。
        reason: 为什么改。
        affected_count: 影响只数；无法量化时为 `None`。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    effective_date: str  # 生效日
    item: str  # 口径项
    value: str  # 取值
    reason: str  # 为什么改
    affected_count: int | None  # 影响只数，无法量化时 None


@dataclass(frozen=True, slots=True)
class DataMeta:
    """数据层元信息（简报头部与第六节的原料）。

    功能：全部由调用方读盘后传入，本模块不打开任何文件。取不到某项就传 `None`，
        渲染层写「未知」——**不许多填一个看起来正常的数**。

    参数：
        last_day: 行情层 `meta.json` 的 `last_day`。
        stocks: 行情层股票只数。
        fail: 行情层失败只数。
        mismatch: 行情层四组同码校验不一致数。
        gaps_count: 派生层当日 gaps 条数。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    last_day: str | None  # 行情层最后交易日
    stocks: int | None  # 行情层股票只数
    fail: int | None  # 行情层失败只数
    mismatch: int | None  # 行情层校验不一致数
    gaps_count: int | None  # 派生层 gaps 条数


@dataclass(frozen=True, slots=True)
class Attachment:
    """简报第八节「附件清单」的一行。

    功能：承载一份附件的名字、位置与指纹。`bytes` 与 `md5` 由 `cli/report_run.py`
        读盘算出后传入——本模块不碰文件。指纹取不到时记 `None`，渲染写「未取到」。

    参数：
        name: 附件中文名（如「筛选报告」）。
        path: 显示路径（相对仓库根或只读区根）。
        byte_count: 字节数；`None` 表示未取到。
        md5: 32 位十六进制小写 md5；`None` 表示未取到。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    name: str  # 附件中文名
    path: str  # 显示路径
    byte_count: int | None  # 字节数，未取到为 None
    md5: str | None  # md5，未取到为 None


@dataclass(frozen=True, slots=True)
class ReportModel:
    """一份报告的全部输入（三个渲染出口的唯一数据源）。

    功能：把下面各子结构与附件、自检、跳过标记装在一起，交给
        `brief` / `wechat` / `mail` 三个出口。本结构 `frozen=True`，渲染层不可能
        在渲染途中改掉某个数——这是「简报与微信必须是同一份账」的技术保证。

    参数：
        as_of: 报告日 `YYYY-MM-DD`。
        as_of_compact: 报告日 `YYYYMMDD`（产物文件名用）。
        weekday_text: 星期几的中文（如 `周五`）。
        accounts: 三位交易员，顺序固定 `rightlong` / `leftlong` / `right`。
        team: 三人合计。
        screen: 筛选摘录。
        funnel: 右交漏斗。
        calibers: 当日新增口径变更（空元组表示本日无新增）。
        data_meta: 数据层元信息。
        generated_at: 报告生成时刻（本地时间文本）。
        detail_csv_path: `全量明细_<d>.csv` 的显示路径。
        attachments: 第八节附件清单。
        self_check: 三键自检结果（`OK` 或失败原因）。
        skip_flag: 跳过标记文本；`None` 表示无跳过。
        mail_note: 邮件状态说明；空串表示未尝试发信。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    as_of: str  # 报告日 YYYY-MM-DD
    as_of_compact: str  # 报告日 YYYYMMDD
    weekday_text: str  # 星期几中文
    accounts: tuple[AccountSummary, ...]  # 三位交易员
    team: TeamSummary  # 三人合计
    screen: ScreenSummary  # 筛选摘录
    funnel: FunnelStat  # 右交漏斗
    calibers: tuple[CaliberChange, ...]  # 当日新增口径变更
    data_meta: DataMeta  # 数据层元信息
    generated_at: str  # 生成时刻文本
    detail_csv_path: str  # 明细 CSV 显示路径
    attachments: tuple[Attachment, ...]  # 第八节附件清单
    self_check: dict[str, str]  # 三键自检结果
    skip_flag: str | None  # 跳过标记，None 表示无跳过
    mail_note: str  # 邮件状态说明


def ratio(numerator: int, denominator: int) -> Decimal:
    """算一个保留 4 位小数的百分数（百分点）。

    功能：分母非正时返回 0 而不是抛错。本函数是仓位百分点的唯一算法，
        `AccountSummary` 与 `TeamSummary` 共用它，避免两处各写一份量化。
        先除后乘 100：把比值量化到 4 位再乘，会让百分点只剩 2 位有效小数
        （0.3145 → 31.4500），与直接按百分点量化的 31.4469 不是一回事。

    参数：
        numerator: 分子。
        denominator: 分母。

    返回：百分数（百分点），保留 4 位小数。

    异常：无（分母非正按 0 处理）。
    副作用：无。
    """
    if denominator <= 0:
        return Decimal(0).quantize(RATIO_STEP)
    return (Decimal(numerator) / Decimal(denominator) * PERCENT_BASE).quantize(
        RATIO_STEP, rounding=ROUND_HALF_UP
    )


def as_int(value: Any, field_name: str) -> int:
    """把载荷里的一项取成整数分。

    功能：金额字段的唯一入口。拒绝 `bool`（`True` 会被 `int()` 静默转成 1）、
        拒绝 `float`（0.1 + 0.2 那类误差不该进账）、拒绝 `str`（`"200000"` 与
        200000 混用会让报告出现两套口径）。`None` 也不放行——缺失就是要当场炸。

    参数：
        value: 载荷里的原始值。
        field_name: 字段名，仅用于报错时指名道姓。

    返回：整数分。

    异常：
        `TypeError`: 值不是整数时抛出，消息含字段名与实际类型。

    副作用：无。
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(
            f"字段 {field_name} 必须是整数，收到 {type(value).__name__}: {value!r}"
        )
    return int(value)


def as_decimal(value: Any, field_name: str) -> Decimal:
    """把载荷里的一项取成 `Decimal` 比率。

    功能：载荷里的比率上游是 `Decimal`，经过 JSON 往返会变成 `float`。这里统一用
        `Decimal(str(value))` 接住——**不用 `Decimal(float)`**，后者会把 `2.5866`
        展开成 `2.5865999999999999...` 那一长串二进制误差。

    参数：
        value: 载荷里的原始值（`Decimal` / `float` / `int` / `str`）。
        field_name: 字段名，仅用于报错。

    返回：`Decimal`，未量化（量化由调用方按 4 位小数做）。

    异常：
        `TypeError`: 值是布尔时抛出。
        `ValueError`: 无法转成十进制数时抛出。

    副作用：无。
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError(f"字段 {field_name} 不能是布尔值")
    try:
        return Decimal(str(value))
    except ArithmeticError as exc:
        raise ValueError(f"字段 {field_name} 无法转成十进制数：{value!r}") from exc


def ratio_from_payload(value: Any, field_name: str) -> Decimal:
    """取载荷里的比率并量化成 4 位小数。

    功能：`as_decimal` + 量化的组合入口，避免每个调用点写两遍 `quantize`。

    参数：
        value: 载荷里的原始值。
        field_name: 字段名，仅用于报错。

    返回：保留 4 位小数的比率。

    异常：同 `as_decimal`。
    副作用：无。
    """
    return as_decimal(value, field_name).quantize(RATIO_STEP, rounding=ROUND_HALF_UP)

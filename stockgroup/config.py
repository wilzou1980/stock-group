"""口径版本、路径、费率与阈值常量的集中地。

功能：
    规范 3.2 与 `plan.md:137` 要求「魔法值集中地」——阈值、费率、路径这些数字
    只能出现在本模块，业务代码一律引用常量名。这样做有两个直接好处：
    ①口径变更时改一处，不会出现「两个模块各写 0.0003」而在某个边界上差一分；
    ②验收脚本能靠常量名断言费率存在（`tests/unit/test_fees.py` 就是按
      「`str(值)` 里含 `0.0003` 且名字全大写」来检索的）。

    本模块**只放常量与极轻量的路径计算**，不放业务逻辑、不 import 任何上层模块
    （`plan.md` 分层规则：`config` 被全网引用，自己不许反过来依赖别人）。

参数：无。
返回：无。
异常：无。
副作用：无（只求值常量，不建目录、不读文件）。

依据：`plan.md:137`（阈值常量集中地）、`plan.md:338`（Q-08 上限 40 走 config）、
      `research.md:292`（口径版本表）、`trader-contracts.md:82`（费率必须是 config 常量）、
      `coding-standard-compliance.md:28/95`（常量要注释、路径用 pathlib）。
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from stockgroup.errors import ContractError

# ===== 路径 =====

# 仓库根目录：本文件位于 <根>/stockgroup/config.py，故取上两级
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent

# 运行期产物目录（库文件、outputs、tmp），不进 git；.gitignore 里写成 /data/ 只匹配根目录
DATA_DIR: Path = PROJECT_ROOT / "data"

# 缺省 SQLite 库文件路径（行情层库：bar / account / trade / holding / ratchet / stopcount / caliber）
DB_PATH: Path = DATA_DIR / "stockgroup.db"

# 派生层库文件路径（用户 2026-12-12 拍板「拆两个库，各判各的」）。
# 行情层表与派生层表分层落库，避免 12-03 那类「两层混写导致缺哪一层无法定位」的事故重演，
# 也让两个库各自的体积判据互不挤占：行情层实测 409 MB、派生层实测 320 MB，均 < 500 MB。
# 全部表结构与行情层库一致（同一个 `init` 建 33 表），故派生层库也要先跑 `init`。
HUB_DB_PATH: Path = DATA_DIR / "stockgroup_hub.db"

# 每日产物根目录：data/outputs/<YYYYMMDD>/
OUTPUTS_DIR: Path = DATA_DIR / "outputs"

# 临时文件与跳过标记目录
TMP_DIR: Path = DATA_DIR / "tmp"

# 外部只读区根：`D:\AI文档\BOT` 整个目录本程序一律只读。
# 写入权判定要用这个最外层根：下面的 `BOT_READONLY_ROOT` 只是它下面的
# 「股票投资组」子目录，拿它判权限会漏掉 `D:\AI文档\BOT` 自身与兄弟目录
BOT_ROOT: Path = Path("D:/AI文档/BOT")

# 外部只读数据根：行情层 trade_data 与派生层 data_hub 都在这里，本程序只读不写
BOT_READONLY_ROOT: Path = BOT_ROOT / "groups" / "股票投资组"

# 行情层目录：日 K 原始 CSV（daily/ etf/ index/ 三个子目录 + universe.csv + meta.json）
TRADE_DATA_DIR: Path = BOT_READONLY_ROOT / "trade_data"

# 派生层目录（legacy 源）：10 类数据集各有自己日期份与 meta，位于只读区
DATA_HUB_DIR: Path = BOT_READONLY_ROOT / "data_hub"

# build-hub 默认输出根（越塔自产的派生层，与 BOT 的 DATA_HUB_DIR 分开）；
# hub=program 时经 hub_root() 读本目录，hub=legacy 时仍读上面的 DATA_HUB_DIR
DATA_HUB_BUILT_DIR: Path = DATA_DIR / "hub"

# 程序自采数据的落盘根目录。
# 需求单 P-01「抓完写哪里」尚未拍板：三种候选是「只写本仓库 data/」「直接写
# trade_data/」「本仓库为主 + 同步一份到 trade_data」。在拍板前统一写本仓库，
# 决策点只留这一个常量与 `collect --out`，拍板后改这里（或让调用方始终传
# --out）即可，不必去翻散落各处的路径拼接。
COLLECT_OUT_DIR: Path = DATA_DIR / "collect"

# 包内迁移脚本目录；注意不是仓库根的 data/migrations（那是运行期目录）
MIGRATIONS_DIR: Path = PROJECT_ROOT / "stockgroup" / "data" / "migrations"

# ===== 日期格式 =====

# 紧凑日期格式，如 '20261204'；外部数据集文件名一律用它
DATE_FORMAT_COMPACT: str = "%Y%m%d"

# 带横线日期格式，如 '2026-12-04'；库内 trade_date 一律用它（规范 1.6）
DATE_FORMAT_DASHED: str = "%Y-%m-%d"

# 时间戳格式，UTC，规范 1.6 固定为 'YYYY-MM-DD HH:MM:SS'
DATETIME_FORMAT_UTC: str = "%Y-%m-%d %H:%M:%S"

# ===== 账户与本金 =====

# 每位交易员的本金，单位：分，恒为 20 万元；账户四等式的累计收益率分母
PRINCIPAL_CENTS: int = 20_000_000

# 三个账户标识，顺序即简报与输出里的固定顺序（右长 / 左长 / 右交）
ACCOUNT_IDS: tuple[str, ...] = ("rightlong", "leftlong", "right")

# 账户 id → 交易员中文名；与 002_建账户表.sql 的三条初值逐字一致
ACCOUNT_TRADER_NAMES: dict[str, str] = {
    "rightlong": "右侧长期持有交易员",
    "leftlong": "左侧长期持有交易员",
    "right": "右侧交易员",
}

# ===== 费率（trader-contracts.md §2.1，禁写死在函数体里）=====

# 手续费率，万三，买卖双边收取
FEE_RATE: Decimal = Decimal("0.0003")

# 印花税率，0.05%，仅卖出单边收取
TAX_RATE: Decimal = Decimal("0.0005")

# ===== 仓位与止损阈值 =====

# 单只开仓金额上限系数：当时总资产的 1/3（金额上限，不是现金门槛）
POSITION_SIZE_DIVISOR: Decimal = Decimal(3)

# 同一账户最多同时持有几只
MAX_HOLDINGS_PER_ACCOUNT: int = 3

# 乙·无条件止损线：跌破「含费成本价 × 0.95」即离场，系数即本常量
HARD_STOP_LINE_FACTOR: Decimal = Decimal("0.95")

# 甲·连续跌破确认天数：三条线各自独立计数，达到该天数次日开盘卖
STOP_CONFIRM_DAYS: int = 3

# 丙·禁买期交易日数：止损离场日计第 1 日，第 6 日方可再买
BAN_PERIOD_TRADING_DAYS: int = 5

# 左长计划内分批：批间距交易日数（契约 §2.7② 条件 3）
# 「距上一批成交日 >= 5 个交易日，上一批日计第 1 日，第 6 个交易日才可加」，
# 即区间内交易日个数必须 > 本值。数值与禁买期同为 5，但语义不同
# （那是「离场后多久可买」，这是「两批之间隔多久」），不许互相替代。
ADD_POSITION_MIN_TRADING_DAYS: int = 5

# 左长计划内分批：每批金额上限的分母（契约 §2.7② 条件 4）
# 「本批金额 <= 该标的预算 × 1/3」，预算本身已是总资产的 1/3
# （POSITION_SIZE_DIVISOR），所以每批实际不超过总资产的 1/9。
ADD_POSITION_BATCH_DIVISOR: Decimal = Decimal(3)

# 左长计划内分批：首批占该标的预算的比例（Q-35 拍板，2026-12-07）
# 依据 `左侧交易原则与纪律（重建）.md:89`「首批 40%，其后每批金额 ≤ 前一批的 80%」。
# ⚠️ 基数说明：本比例乘以的是**现行预算（总资产 ÷ 3，Q-33 拍板口径）**，
# 不是手册 v1.2 的 60,000 元旧基数——手册 `:91` 的 24,000/18,000/12,000/6,000
# 是 60,000 基数下的旧值，不照搬。总资产 20 万元时首批 = 66,666.67 × 40%
# = 26,666.67 元，而条件④的「预算 1/3」= 22,222.22 元，故首批不受条件④约束。
ADD_POSITION_FIRST_RATIO: Decimal = Decimal("0.40")

# 左长计划内分批：其后每批不超过前一批实际成交金额的比例（Q-35 拍板，2026-12-07）
# 依据同上「其后每批金额 ≤ 前一批的 80%」。这是**上限口径不是定额**，
# 不许写成固定的 40/30/20/10。第 2 批起实际取值恒为
# `min(上一批成交额 × 本比例, 预算 ÷ ADD_POSITION_BATCH_DIVISOR)`，因 32.00%
# < 33.33%，后者恒不触发，保留它只是保险。
ADD_POSITION_DECAY_RATIO: Decimal = Decimal("0.80")

# 左长计划内分批：禁止高位追涨加仓的 MA60 正乖离上限（左长手册第 12.2 条
# 「🚫 高位追涨加仓（距 MA60 正乖离 >30% 或已入 8.2 降档区间）」）
ADD_POSITION_MAX_MA60_DEVIATION: Decimal = Decimal("0.30")

# 左长计划内分批：四道基本面门槛之一，加权 ROE 下限（需求文档 F3，单位百分点）
FUNDAMENTAL_ROE_MIN: Decimal = Decimal(8)

# 左长计划内分批：四道基本面门槛之一，现金/净利下限（需求文档 F4）
FUNDAMENTAL_CF_TO_NP_MIN: Decimal = Decimal("0.5")

# 吊灯线参数：peak_close - 3×ATR14 的 3
CHANDELIER_ATR_MULTIPLE: Decimal = Decimal(3)

# ATR 窗口长度
ATR_WINDOW: int = 14

# 止损价参数：买入日 close - 2×ATR14 的 2
STOP_ATR_MULTIPLE: Decimal = Decimal(2)

# ===== 筛选与分档阈值（spec.md FR-116 起）=====

# 右长 R_S：52 周高点距离下限，dist < -0.03 剔除
RIGHTLONG_MAX_DIST: Decimal = Decimal("-0.03")

# 右长 R_S：日 K 最少根数，不足 130 根剔除
RIGHTLONG_MIN_BARS: int = 130

# 右长 R_S：突破回看窗口终点偏移（k[-120:-6]）
RIGHTLONG_BREAK_WINDOW_START: int = 120

# 右长 R_S：突破回看窗口结束偏移
RIGHTLONG_BREAK_WINDOW_END: int = 6

# 右长 R_S：最近若干根中突破 brk 的天数要求
RIGHTLONG_BREAK_DAYS: int = 3

# 右长 R_S：回溯 brk 的 bday 上限底数（max(len-60, 20)）
RIGHTLONG_BDAY_FLOOR: int = 20

# 右长 R_S：追高阈值，above5 > 5.0 标「追高」
RIGHTLONG_CHASE_ABOVE_MA5: Decimal = Decimal("5.0")

# ===== W269 右长五关 + 同板块（契约 rightlong-fivegates-contracts.md §五）=====

# 右长五关②：距 52 周高点上限（百分点），dist > -2.0 即剔除；已创 52 周新高豁免
RIGHTLONG_NEAR_HIGH_PTS: Decimal = Decimal("-2.0")

# 右长五关③：突破日量能下限（量比 < 1.3 剔除）
RIGHTLONG_MIN_VOLUME_RATIO: Decimal = Decimal("1.3")

# 右长五关④：距突破价上限（百分点），above5 > 5.0 剔除（这不是 MA5 口径）
RIGHTLONG_MAX_ABOVE_BREAKOUT: Decimal = Decimal("5.0")

# 右长五关⑤：测度比下限，room/risk < 1.5 剔除；已创 52 周新高豁免
RIGHTLONG_MIN_MEASURE: Decimal = Decimal("1.5")

# 同板块上限：同一 industry 的持仓 + 已挂买单合计不超过 2 只
RIGHTLONG_SECTOR_MAX_PER_INDUSTRY: int = 2

# 左长 L_S：估值分位上限 15%（PE/PB/PS 三套 5 年分位取最小）
LEFTLONG_PCT_LIMIT: Decimal = Decimal(15)

# 左长 L_S：距最高收盘的跌幅门槛，drop <= -0.30
LEFTLONG_DROP_LIMIT: Decimal = Decimal("-0.30")

# 左长 L_S：距最高收盘日的最少自然日数
LEFTLONG_MIN_DAYS_FROM_TOP: int = 90

# 左长 L_S：缩量门槛，两套窗口的 s4a/s4b 都要 >= 0.40
LEFTLONG_SHRINK_LIMIT: Decimal = Decimal("0.40")

# 左长 L_S：日 K 取数根数，与原脚本 `ls_scan_20261203.py:62` 的 `w = bars[-250:]` 对齐
# 左长专用，不复用 RIGHTLONG_MIN_BARS（那是右长 130 根口径，改动会连累右长）
LEFTLONG_MIN_BARS: int = 250

# 左长 L_S：缩量窗口 s4a 的峰前天数
LEFTLONG_SHRINK_BEFORE_TOP: int = 20

# 左长 L_S：缩量窗口 s4b 的峰前后各若干天
LEFTLONG_SHRINK_AROUND_TOP: int = 10

# 左长 L_S：门⑤回看的前 10 个交易日（不含当日）
LEFTLONG_B5_WINDOW: int = 10

# 右交形态池：距 52 周低点的涨幅上限，超过即剔除（不是「池子最多多少只」）
# 来源：原脚本 `scan_core.py:7` 的 `POOL_MAX = 0.15`，用于 `scan_core.py:193`
# `if closes[t] > lo52 * (1 + POOL_MAX)` 的过滤判定，即当日收盘相对含当日往回
# 最多 250 根的 52 周最低价涨幅超过 15% 者直接出池
RIGHT_POOL_MAX_RATIO: Decimal = Decimal("0.15")

# 右交形态池：底部区偏离容差
RIGHT_BOT_DEV: Decimal = Decimal("0.03")

# 右交形态池：两个底之间最少的间隔交易日数
RIGHT_MIN_GAP: int = 7

# 右交形态池：反弹幅度下限
RIGHT_MIN_REB: Decimal = Decimal("0.04")

# 右交形态池：突破确认天数
RIGHT_BREAK_DAYS: int = 3

# 右交形态池：K 线窗口根数
RIGHT_WINDOW_BARS: int = 250

# 右交形态池：pivot 左右各取几根
RIGHT_PIVOT_SPAN: int = 3

# 十判据 M3：换手率下限（含）
M3_TURNOVER_MIN: Decimal = Decimal(1)

# 十判据 M3：换手率上限（含）
M3_TURNOVER_MAX: Decimal = Decimal(15)

# 十判据 P3：距 52 周高的相对位置下限
P3_DIST_HI52_MIN: Decimal = Decimal("-0.25")

# 十判据 P1/P2：短期与长期均线窗口
MA_SHORT_WINDOW: int = 20

# 十判据 P2/P3 用的长期均线窗口
MA_LONG_WINDOW: int = 60

# ===== 口径与阈值（拍板项落库值，004 已写入库内，此处仅供代码比对）=====

# `pct_watchlist` 名单上限，硬阈值 40 只；实际只数从 meta 读取（拍板 Q-08）
PCT_WATCHLIST_CAP: int = 40

# 有效截面起点：截面统计强制 trade_date >= 该日（拍板 Q-25）
EFFECTIVE_SECTION_START: str = "2024-04-17"

# 涨跌停幅度：主板 10%
PRICE_LIMIT_MAIN: Decimal = Decimal("0.10")

# 涨跌停幅度：创业板与科创板 20%
PRICE_LIMIT_GEM: Decimal = Decimal("0.20")

# ===== 数据量与性能验收线（判据型数字，代码只用来比对，不用来断言业务值）=====

# 灌库耗时上限，秒，验收线 < 180 s
INGEST_MAX_SECONDS: float = 180.0

# 库体积上限，MB，验收线 < 500 MB
DB_MAX_SIZE_MB: float = 500.0

# 全池最新日查询耗时上限，秒，验收线 < 2 s
CROSS_SECTION_MAX_SECONDS: float = 2.0

# 单日全流水线耗时上限，秒（25 分钟窗口）
PIPELINE_MAX_SECONDS: float = 1500.0

# 价对账容差，0.5%（snapshot.last vs price_index.last_close）
PRICE_RECONCILE_TOLERANCE: Decimal = Decimal("0.005")

# ===== 模块开关（G-03 / ADR_20261210_模块开关G-03）=====

# 开关配置文件：项目根 switches.json，唯一读入口在本模块（ADR §3.1/§3.2）
SWITCHES_FILE: Path = PROJECT_ROOT / "switches.json"

# 九模块替换顺序表序 1~9，输出顺序固定（契约 cli-contracts.md §14.2）
SWITCH_MODULES: tuple[str, ...] = (
    "ingest",
    "collect",
    "hub",
    "gate",
    "screen",
    "trader",
    "ledger",
    "report",
    "run",
)

# 第三列开关性质常量表，不随 switches.json 变化（契约 §14.2/§14.4）
SWITCH_KINDS: dict[str, str] = {
    "ingest": "module",
    "collect": "module",
    "hub": "module",
    "gate": "module",
    "screen": "artifact",
    "trader": "artifact",
    "ledger": "module",
    "report": "module",
    "run": "module",
}

# 开关取值的合法集合（大小写敏感，契约 §14.5）
SWITCH_VALUES: tuple[str, ...] = ("legacy", "program")

# default 键缺失或文件不存在时的兜底取值（契约 §14.5）
SWITCH_DEFAULT_FALLBACK: str = "program"


def _load_switch_config() -> tuple[dict[str, object], bool]:
    """读取项目根 switches.json 并返回解析结果与 default 是否缺省。

    功能：
        唯一读文件的地方：文件不存在返回空配置（调用方按 default 兜底处理并标注缺省）；
        文件存在但不是合法 JSON 或顶层不是对象抛 `ContractError`，不降级为「文件不存在」。

    参数：无（固定读 `SWITCHES_FILE`）。

    返回：
        二元组：第一项为解析出的配置字典（文件不存在时为空字典），
        第二项为 `default` 是否缺省（`True` 表示文件不存在或缺 `default` 键）。

    异常：
        `ContractError`: JSON 损坏、顶层不是对象、`modules` 不是对象、`default` 取值非法。

    副作用：只读 `switches.json`，不修改任何文件。
    """
    if not SWITCHES_FILE.is_file():
        return {}, True
    try:
        raw: object = json.loads(SWITCHES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContractError(f"switches.json 不是合法 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ContractError("switches.json 顶层必须是 JSON 对象")
    default_missing = "default" not in raw
    if not default_missing:
        default_value = raw["default"]
        if not isinstance(default_value, str) or default_value not in SWITCH_VALUES:
            raise ContractError(
                f"switches.json 的 default 取值非法：{default_value!r}，只允许 legacy/program"
            )
    modules = raw.get("modules", {})
    if not isinstance(modules, dict):
        raise ContractError("switches.json 的 modules 必须是 JSON 对象")
    return raw, default_missing


def source_of(module: str) -> str:
    """取单个模块开关的生效来源（唯一读入口）。

    功能：
        按 ADR §3.2 与契约 §14.5：读 switches.json 的 `modules[module]`，
        该键缺失时取 `default`，`default` 缺失或文件不存在时取 `program`；
        `module` 不在九模块清单、配置里出现九模块以外的键、或取值非 `legacy`/`program`
        一律抛 `ContractError`，不许静默回落。

    参数：
        module: 模块名，必须在 `SWITCH_MODULES` 九项之内。

    返回：
        该模块的生效来源，`legacy` 或 `program`。

    异常：
        `ContractError`: 模块名非法、配置键名非法、取值非法或 JSON 损坏。

    副作用：只读 switches.json。
    """
    if module not in SWITCH_MODULES:
        raise ContractError(f"模块名不在九模块清单：{module!r}")
    raw, _missing = _load_switch_config()
    modules = raw.get("modules", {})
    assert isinstance(modules, dict)  # _load_switch_config 已保证类型
    _validate_module_keys(modules)
    if module in modules:
        value = modules[module]
        if not isinstance(value, str) or value not in SWITCH_VALUES:
            raise ContractError(f"switches.json 中 {module} 的取值非法：{value!r}")
        return value
    if "default" in raw:
        default_value = raw["default"]
        if isinstance(default_value, str) and default_value in SWITCH_VALUES:
            return default_value
    return SWITCH_DEFAULT_FALLBACK


def _validate_module_keys(modules: dict[object, object]) -> None:
    """校验 modules 里的键名都属于九模块清单。

    功能：针对契约 §14.5「九模块之外的键名（如 scren）直接抛 ContractError」，
        同时逐个校验取值只允许 legacy/program。

    参数：
        modules: 解析出的 modules 字段。

    返回：无。

    异常：
        `ContractError`: 存在未知键名或取值非法。

    副作用：无。
    """
    for name, value in modules.items():
        if not isinstance(name, str) or name not in SWITCH_MODULES:
            raise ContractError(f"switches.json 出现九模块以外的键名：{name!r}")
        if not isinstance(value, str) or value not in SWITCH_VALUES:
            raise ContractError(
                f"switches.json 中 {name} 的取值非法：{value!r}，只允许 legacy/program"
            )


def switch_report() -> dict[str, object]:
    """汇总九个模块开关的生效状态（供 `switches` 子命令一次读取）。

    功能：
        按契约 §14.3 返回 `switches`（九键、顺序固定为替换顺序序 1~9，
        每项 `source` + `kind`）、`default_missing`（bool）与 `switches_file`
        （恒为 `switches.json`）。文本输出与 `--json` 输出必须共用本函数的一次读取。

    参数：无。

    返回：
        字典 `{"switches": {模块: {"source": ..., "kind": ...}}, "default_missing": bool, "switches_file": "switches.json"}`。

    异常：
        `ContractError`: 配置键名或取值非法、JSON 损坏。

    副作用：只读 switches.json。
    """
    raw, default_missing = _load_switch_config()
    modules = raw.get("modules", {})
    assert isinstance(modules, dict)  # _load_switch_config 已保证类型
    _validate_module_keys(modules)
    default_value = raw.get("default", SWITCH_DEFAULT_FALLBACK)
    if not isinstance(default_value, str) or default_value not in SWITCH_VALUES:
        default_value = SWITCH_DEFAULT_FALLBACK
    switches: dict[str, dict[str, str]] = {}
    for name in SWITCH_MODULES:
        raw_value = modules.get(name, default_value)
        # 上面已逐个校验，这里直接取字符串值
        source = str(raw_value)
        switches[name] = {"source": source, "kind": SWITCH_KINDS[name]}
    return {
        "switches": switches,
        "default_missing": default_missing,
        "switches_file": "switches.json",
    }


def hub_root() -> Path:
    """取派生层当前生效的根目录（hub 开关的唯一裁决点）。

    功能：
        按设计 §2.2：读开关 `hub` 的生效来源——`program` 返回自产的
        `DATA_HUB_BUILT_DIR`（`data/hub`），`legacy` 返回只读的 `DATA_HUB_DIR`
        （BOT 的 `data_hub`）。`SWITCH_KINDS["hub"]` 自 W4 起是 `module`，
        check / screen / ingest-hub / report / UI 读派生层都只经本函数裁决，
        消费点不得再直接引用上面两个常量。

        取值只可能是两个合法值之一（`source_of` 已校验并抛 `ContractError`），
        因此不设「非 program/legacy 回落」分支——那是不可达的死代码，留着反而
        让故障路径看起来像被兜住。读配置失败（JSON 损坏、键名非法）由
        `source_of` 抛 `ContractError`，这里不吞。

    参数：无。

    返回：
        `Path`，派生层根目录。

    异常：
        `ContractError`: switches.json 损坏或取值非法（由 `source_of` 抛出）。

    副作用：只读 switches.json。
    """
    if source_of("hub") == "program":
        return DATA_HUB_BUILT_DIR
    return DATA_HUB_DIR


def trade_data_root() -> Path:
    """取行情层当前生效的根目录（ingest 开关的唯一裁决点）。

    功能：
        读开关 `ingest` 的生效来源：`program` 返回本仓自采落盘目录
        `COLLECT_OUT_DIR`（`data/collect`），`legacy` 返回只读的
        `TRADE_DATA_DIR`（BOT 的 `trade_data`）。report / UI / k1 读行情层
        都经本函数裁决；`TRADE_DATA_DIR` 常量本身保持原值不变，供 legacy
        分支使用。

        取值只可能是两个合法值之一（`source_of` 已校验并抛 `ContractError`），
        因此不设「非 program/legacy 回落」分支。读配置失败（JSON 损坏、
        键名非法）由 `source_of` 抛 `ContractError`，这里不吞。

    参数：无。

    返回：
        `Path`，行情层根目录。

    异常：
        `ContractError`: switches.json 损坏或取值非法（由 `source_of` 抛出）。

    副作用：只读 switches.json。
    """
    if source_of("ingest") == "program":
        return COLLECT_OUT_DIR
    return TRADE_DATA_DIR

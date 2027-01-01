"""`DataPort` 的真实实现：SQLite 读行情 + 只读区读派生层 CSV。

功能：
    `stockgroup/traders/ports.py` 只声明了八个方法的形状，真实实现一直缺，
    三交易员因此跑不起来。本模块补上它：K 线类数据（`bars` / `close_on` /
    `hi_lo_52w`）从 SQLite 的 `bar` 表取，当日截面类数据（`pool` / `snapshot` /
    `moneyflow` / `indicators` / `valuation`）从只读区
    `D:/AI文档/BOT/groups/股票投资组/data_hub/` 的日期份 CSV 取。

为什么实现放在 `data/` 而不是 `traders/`：
    `tests/unit/test_plugin_boundary.py:176` 用正则静态扫描 `stockgroup/traders/`
    下有没有 `import csv` / `import sqlite3`。本模块两样都要用，因此必须待在
    `data/` 层；`traders/` 通过 `DataPort` 协议拿数据，永远看不见这两个 import。

三条取数口径（每条都有磁盘实测依据，不是推测）：

    1. **`pool()` 读 `标的池/universe_<d>.csv`（6 列），不读 `可交易池_<d>.csv`（7 列）。**
       实测 12-03：`可交易池_20261203.csv` 的 4,424 行里 `st` **全部为 0**、
       `delist_phase` **全部为 0**——它已经把 ST 与退市整理剔掉了。若拿它当池，
       `forceexit.py` 的强制清仓判定（靠 `st` / `delist_phase`）永远不会触发，
       三交易员里剔 ST / 退市的那几个分支也变成死代码。
       而 `universe_<d>.csv` 带真实标记：12-03 的 `st=1` 有 180 行、
       `delist_phase='1'` 有 2 行，4,606 − 180 − 2 = 4,424，与可交易池行数吻合。
       三个交易员本来就自己剔 ST 与退市（`rightlong.py:229-236` 等），所以返回
       全池 4,606 行与返回 4,424 行在**选股结果上等价**，但只有全池能让强制清仓生效。
       为兼顾 `ports.py:74` 的措辞，每行额外带一个计算出来的 `tradable` 字段
       （0/1），需要严格 4,424 行的调用方可以自行按它过滤。

    2. **`valuation()` 按「A 源优先、B 源兜底」取 5 年估值分位，两源都回退到「不晚于 as_of 的最近一份」。**
       A 源是 `pct_local_<d>.csv`（本地名次法，只有 pe_reliable='1' 的 PE 分位采信）；
       A 源没有可用 PE 分位时才回退到 B 源 `pct_watchlist_<d>.csv`（Wind 名单表，
       PE/PB/PS 三套分位都有），并在返回值里用 `pct_src` 标 `'A'`/`'B'`
       （W262，12-11 复盘口径：601069 由 B 源补入，左长候选 214 只）。
       12-03 当日**没有** `pct_local_20261203.csv`（缺口，`cli-contracts.md:162`
       已登记）。12-03 的真实交付就是用回退口径跑的：`复盘简报_20261203.md:198`
       逐字写着「A 源 `pct_local_latest.csv`（东财本地名次法 n=1212）as_of **12-01**」。
       若改成严格只认当日份，左长①估值分位全灭、候选从 233 掉到 0，与二期验收
       基准冲突。因此这里回退，并把实际用到的日期放进返回值的 `as_of_date` 字段，
       让调用方与报告都能看出「这条分位是哪天的」。
       **注意不能读 `pct_local_latest.csv`**：那是会随当日刷新的软链式副本
       （现在指向 12-08），回放历史日期时会读到未来数据。本实现按文件名里的日期
       逐份筛，只取 ≤ as_of 的。

    3. **`indicators()` 也回退到「不晚于 as_of 的最近一份」（2026-12-09 订正）。**
       原来不回退、缺当日份即返 None，理由是「跨期回退会污染判据」。该理由不成立：
       财务数据本身就是按**报告期**（季度）变化的存量事实，不存在「当日份」概念，
       一份 12-01 采集的表装的就是 2026 三季报，12-03 用它判定不是偷看未来。
       反倒是原脚本 `scan_core.py:12` 用 `indicators_latest.csv`（永远最新）才是
       真实的偷看未来，本实现比原脚本更严谨。实测 12-01/12-04/12-07/12-08/latest
       五份在 12-03 口径下结果完全相同（`loss=1484 / missing=13 / qual=2927`），
       所以这次订正不影响任何验收基准。
       **副作用（已告知开发经理，W82 回执列明）**：左长分批的 F2 判据
       （`addposition.py:170-175`）在「当日无财务表」的日子，从此前的「取不到 →
       fail-closed 全拒」变成「用更早一份判」。这是本订正刻意接受的：宁可判据
       有据可依，也不要因为缺一份当日副本就把加仓永久判死。
       `indicators()` 会顺带把 `财务/derived/derived_latest.csv` 里最新报告期的
       `deduct_q` / `deduct_qoq` 合并进来——契约 `csv-contracts.md:92` 明确要求
       这两个字段必须能从 `indicators()` 读到。

参数：
    见 `HubDataPort.__init__`。

返回：
    见各方法。

异常：
    `GateFailure`: 库文件存在但 `bar` 表不存在（没灌过行情）。
    `DataMissingError`: 库文件不存在。
    其余缺数据情形一律返回 `None` 或空列表，不抛异常（`ports.py` 的约定）。

副作用：
    只读：打开一个 SQLite 连接、读若干 CSV 文件。**不写只读区任何字节。**

依据：
    `specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §四（八方法契约）；
    `contracts/csv-contracts.md` §3.2（data_hub 各表列契约与三个数据陷阱）；
    `plan.md:217`（分层：`data/` 可以碰 csv 与 sqlite3，`traders/` 不许）。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.data import csvio, db
from stockgroup.data.contracts import (
    F10_COLUMNS,
    INDICATORS_COLUMNS,
    MONEYFLOW_COLUMNS,
    PCT_LOCAL_COLUMNS,
    PCT_WATCHLIST_COLUMNS,
    SNAPSHOT_COLUMN_VARIANTS,
    SNAPSHOT_COLUMNS,
    UNIVERSE_DAILY_COLUMNS,
)
from stockgroup.data.money import yuan_to_cents
from stockgroup.errors import DataMissingError, GateFailure

# 日 K 的类别：本端口只服务股票，etf/index 走不到这里
BAR_KIND_DAILY: str = "daily"

# 52 周窗口根数：含当日往回最多 250 根，与 `right.py:352` `_fifty_two_week_window` 一致
WINDOW_52W_BARS: int = 250

# data_hub 各数据集所在子目录名，逐字对齐磁盘
POOL_SUBDIR: str = "标的池"
SNAPSHOT_SUBDIR: str = "收盘快照"
MONEYFLOW_SUBDIR: str = "资金流"
# 基础资料（f10）：行业归属的唯一当日份来源，W269 同板块 ≤2 用它
F10_SUBDIR: str = "基础资料"
VALUATION_SUBDIR: str = "估值"
INDICATORS_SUBDIR: str = "财务/indicators"
DERIVED_SUBDIR: str = "财务/derived"

# 各数据集的日期份文件名前缀
POOL_PREFIX: str = "universe_"
SNAPSHOT_PREFIX: str = "snapshot_"
MONEYFLOW_PREFIX: str = "moneyflow_"
F10_PREFIX: str = "f10_"
PCT_LOCAL_PREFIX: str = "pct_local_"
PCT_WATCHLIST_PREFIX: str = "pct_watchlist_"
INDICATORS_PREFIX: str = "indicators_"

# 资金流 Wind 六列列名：从列契约现算（Wind 缺失期判定用，不另写一份）
WIND_FLOW_COLUMNS: tuple[str, ...] = tuple(
    column for column in MONEYFLOW_COLUMNS if column.startswith("wind_")
)

# 财务派生表的固定文件名（按报告期分，最新一份由数据整理员刷新到 latest）
DERIVED_LATEST_FILE: str = "derived_latest.csv"

# derived 表里需要并进 indicators 的两列（契约 csv-contracts.md:92 强制要求）
DERIVED_MERGE_COLUMNS: tuple[str, ...] = ("period", "deduct_q", "deduct_qoq")

# `derived_latest.csv` 的完整 16 列，**必须逐字按磁盘上的列序写**
# （2026-12-09 订正）：`csvio.validate_columns` 严格比列序，不接受子集与乱序。
# 原先把 `("code","name") + DERIVED_MERGE_COLUMNS + (其余)` 拼出来，得到的是
# `…,period,deduct_q,deduct_qoq,rev_q,…`，与磁盘上的
# `…,period,rev_q,cost_q,np_parent_q,deduct_q,kcf_q,…,np_qoq,deduct_qoq,rev_qoq`
# 不一致，会抛 `ContractError`。这个错此前一直没暴露，因为 `indicators()` 在
# 12-03 直接返回 None（不回退）根本没走到这行；本次回退订正才让它第一次被执行。
DERIVED_COLUMNS: tuple[str, ...] = (
    "code",
    "name",
    "period",
    "rev_q",
    "cost_q",
    "np_parent_q",
    "deduct_q",
    "kcf_q",
    "gross_margin_q",
    "rev_ytd",
    "np_parent_ytd",
    "deduct_ytd",
    "kcf_ytd",
    "np_qoq",
    "deduct_qoq",
    "rev_qoq",
)

# 未进入退市整理的取值集合；不能直接判真值（字符串 '0' 是真值），
# 同一个坑 forceexit.py:57-60 已记录
DELIST_ABSENT_VALUES: tuple[str, ...] = ("", "0")

# 判定「可交易」时用的 ST 标记取值
ST_FLAG_ON: str = "1"


def _compact(as_of_text: str) -> str:
    """把 `'YYYY-MM-DD'` 压成文件名里的 `'YYYYMMDD'`。

    功能：只做字符替换，不做日历校验（日期合法性由 `cli.schema.parse_date` 统一负责）。

    参数：
        as_of_text: 带横线的日期字符串。

    返回：紧凑日期字符串。

    异常：无。

    副作用：无。
    """
    return as_of_text.replace("-", "")


def _row_to_cents(raw: dict[str, str], key: str) -> int | None:
    """把 CSV 里一列价格（元，4 位小数）转成整数分。

    功能：
        走 `money.yuan_to_cents()` 的唯一换算入口，不用 `float`——CSV 里是
        `'12.1900'` 这样的十进制字面量，经 float 会带上二进制误差。
        空串、非法文本、缺失列一律返回 None，由调用方按缺失处理。

    参数：
        raw: 一行 CSV 字典。
        key: 列名。

    返回：整数分；取不到返回 None。

    异常：无（解析失败返回 None）。

    副作用：无。
    """
    text = str(raw.get(key, "") or "").strip()
    if not text:
        return None
    try:
        return yuan_to_cents(text)
    except (ArithmeticError, ValueError):
        return None


class HubDataPort:
    """`DataPort` 的真实实现（SQLite 行情 + data_hub 派生层 CSV）。

    功能：
        实现 `ports.py` 声明的八个只读方法，供三个交易员在流水线与 CLI 里取数。
        当日截面类数据（池、快照、资金流、估值、财务）一律按日期份读 CSV 并缓存，
        避免「每只股票都重读一遍 4,606 行的全池文件」；K 线类数据走 SQLite 索引。

        缓存只活在本实例内、且只缓存「按日期份整表读」的那几类：
        `pool` / `snapshot` / `moneyflow` / `indicators` / `valuation`。
        `bars` / `close_on` / `hi_lo_52w` 是逐只查询，不缓存（SQLite 有
        `uk_bar_kind_code_trade_date` 索引，单只查询本身就是毫秒级）。

    参数：
        db_path: 行情库路径；None 时用 `config.DB_PATH`。
        hub_dir: 派生层根目录；None 时用 `config.hub_root()`（按 hub 开关裁决）。

    返回：无。

    异常：
        `DataMissingError`: 库文件不存在。
        `GateFailure`: 库在但 `bar` 表不存在。

    副作用：
        打开一个 SQLite 只读连接；首次访问某日期份时读对应 CSV。不写任何文件。
    """

    def __init__(
        self, db_path: str | Path | None = None, hub_dir: str | Path | None = None
    ) -> None:
        """建立端口实例并打开行情库。

        功能：
            连接一律经 `data/db.py:connect()`，它已落实 `PRAGMA foreign_keys = ON`
            （宪章约束⑤）与 WAL，不许自己 `sqlite3.connect`。
            构造时就校验库文件与 `bar` 表，让「路径给错」在跑之前就暴露，
            而不是等扫到第 3,000 只股票时才报错。

        参数：
            db_path: 行情库路径；None 时用 `config.DB_PATH`。
            hub_dir: 派生层根目录；None 时用 `config.hub_root()`（按 hub 开关裁决）。

        返回：无。

        异常：
            `DataMissingError`: 库文件不存在。
            `GateFailure`: 库在但 `bar` 表不存在。

        副作用：打开 SQLite 连接（可能生成 `-wal`/`-shm` 旁文件）。
        """
        self._db_path = Path(db_path) if db_path else config.DB_PATH
        self._hub_dir = Path(hub_dir) if hub_dir else config.hub_root()
        if not self._db_path.exists():
            raise DataMissingError(
                f"行情库不存在：{self._db_path}，请先执行 ingest 灌库"
            )
        self._conn: sqlite3.Connection = db.connect(self._db_path)
        exists = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bar'"
        ).fetchone()
        if exists is None:
            self._conn.close()
            raise GateFailure(
                f"行情库 {self._db_path} 里没有 bar 表，请先执行 ingest 灌库"
            )
        # 按日期份整表读的缓存：键是 (数据集名, 日期)，值是「代码 -> 行字典」
        self._cache: dict[tuple[str, str], dict[str, dict[str, str]]] = {}

    def close(self) -> None:
        """关闭底层连接。

        功能：显式释放 SQLite 连接；重复调用安全。

        参数：无。
        返回：无。
        异常：无。
        副作用：关闭连接。
        """
        self._conn.close()

    # ===== 内部工具：定位日期份 CSV =====

    def _dated_csv(self, subdir: str, prefix: str, as_of_text: str) -> Path | None:
        """定位某数据集的「当日份」文件。

        功能：
            只认 `as_of` 当天那一份，**不做任何回退**。用于 `pool` / `snapshot` /
            `moneyflow` 这三个「当日截面」数据集——用别的日期的截面冒充当日截面会
            直接污染判据。`indicators` / `valuation` 两个**按报告期或低频更新**的
            数据集不走这里，改走 `_latest_csv_at_or_before`（见模块 docstring
            第 2、3 条）。

        参数：
            subdir: data_hub 下的子目录名。
            prefix: 文件名前缀。
            as_of_text: 交易日 `'YYYY-MM-DD'`。

        返回：存在的文件路径；不存在返回 None（区分「没这一天」与「读失败」：
            读失败会由 `csvio` 抛 `ContractError`）。

        异常：无。

        副作用：只读目录项。
        """
        path = self._hub_dir / subdir / f"{prefix}{_compact(as_of_text)}.csv"
        return path if path.is_file() else None

    def _latest_csv_at_or_before(
        self, subdir: str, prefix: str, as_of_text: str
    ) -> Path | None:
        """定位「不晚于 as_of 的最近一份」日期份文件。

        功能：
            按文件名里的 8 位日期逐份筛，只取 ≤ `as_of` 的、日期最大的那一份。
            **不读 `*_latest.csv`**：那类副本随当日刷新，回放历史日期时会读到未来数据。

        参数：
            subdir: data_hub 下的子目录名。
            prefix: 文件名前缀。
            as_of_text: 交易日 `'YYYY-MM-DD'`。

        返回：文件路径；没有任何不晚于 as_of 的份时返回 None。

        异常：无。

        副作用：只读目录项。
        """
        directory = self._hub_dir / subdir
        if not directory.is_dir():
            return None
        limit = _compact(as_of_text)
        best: tuple[str, Path] | None = None
        for path in directory.glob(f"{prefix}*.csv"):
            stem = path.stem[len(prefix) :]
            # 只认 8 位纯数字日期份，跳过 `_latest` 这类副本
            if len(stem) != 8 or not stem.isdigit():
                continue
            if stem > limit:
                continue
            if best is None or stem > best[0]:
                best = (stem, path)
        return best[1] if best else None

    def _load_indexed(
        self,
        dataset: str,
        path: Path,
        columns: tuple[str, ...],
        variants: tuple[tuple[str, ...], ...] | None = None,
    ) -> dict[str, dict[str, str]]:
        """读一份整表 CSV 并按 `code` 建索引，结果进缓存。

        功能：
            左长要遍历 4,606 只股票、每只都问一次估值与财务，若不缓存就是
            4,606 次重复读同一个 4,606 行文件。缓存键是 (数据集名, 文件名)，
            同一次运行内只读一次。

            给了 `variants`（收盘快照两形态）时逐字等于其中任一形态即放行
            （`csvio.read_csv_any`），否则按 `columns` 单形态严格校验。

        参数：
            dataset: 数据集名，仅作缓存键用。
            path: CSV 路径。
            columns: 单形态契约列名（`variants` 为 None 时生效）。
            variants: 可接受的多形态列契约（None 表示只认 `columns` 一种）。

        返回：`code -> 行字典` 的映射；无 `code` 列的行被跳过。

        异常：
            `ContractError`: 列名或列数不符契约（由 `csvio.read_csv` 抛出）。

        副作用：读该 CSV 文件；写本实例缓存。
        """
        key = (dataset, str(path))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        index: dict[str, dict[str, str]] = {}
        rows = (
            csvio.read_csv_any(path, variants)
            if variants is not None
            else csvio.read_csv(path, columns)
        )
        for row in rows:
            code = str(row.get("code", "") or "").strip()
            if not code:
                continue
            index[code] = row
        self._cache[key] = index
        return index

    # ===== 八个契约方法 =====

    def bars(self, code: str, as_of: str, count: int) -> list[dict[str, Any]]:
        """取某只股票截至 `as_of` 的最近 `count` 根日 K。

        功能：
            查 `bar` 表按 `trade_date` 倒序取 `count` 行再翻正，保证升序返回、
            末根为 `as_of` 当日或之前最近一根。停牌日没有 K 线，所以末根的
            `trade_date` 可能早于 `as_of`——`right.py:417` 正是靠这一点判停牌，
            **不许补空行**。

        参数：
            code: 6 位股票代码。
            as_of: 截止日 `'YYYY-MM-DD'`。
            count: 需要的根数；≤0 时返回空列表。

        返回：
            日 K 列表，每项含 `trade_date` / `open_cents` / `high_cents` /
            `low_cents` / `close_cents` / `vol`。无数据返回空列表。

        异常：无。

        副作用：只读（SQLite 查询）。
        """
        if count <= 0:
            return []
        rows = self._conn.execute(
            "SELECT trade_date, open_cents, high_cents, low_cents, close_cents, vol "
            "FROM bar WHERE kind = ? AND code = ? AND trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            (BAR_KIND_DAILY, code, as_of, count),
        ).fetchall()
        result: list[dict[str, Any]] = [
            {
                "trade_date": str(row["trade_date"]),
                "open_cents": int(row["open_cents"]),
                "high_cents": int(row["high_cents"]),
                "low_cents": int(row["low_cents"]),
                "close_cents": int(row["close_cents"]),
                "vol": int(row["vol"]),
            }
            for row in rows
        ]
        result.reverse()
        return result

    def snapshot(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票当日收盘快照。

        功能：
            读 `收盘快照/snapshot_<d>.csv`（2027-01-04 前 16 列、起 18 列，两形态
            都接受）。价格类五列额外给出整数分
            （`last_cents` / `prev_close_cents` / `open_cents` / `high_cents` /
            `low_cents`），其余比率类字段保持 CSV 原始字符串——PE、PB、换手率
            这类比率不参与金额运算，`data-model.md` §5.1 的「精度分界」规定它们
            保留原始精度，不转分。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：
            快照字典（原始列 + 五个 `*_cents`）；当日无快照文件或该股不在表内
            返回 None。

        异常：
            `ContractError`: 当日份存在但列不符契约。

        副作用：读该 CSV（首次访问时）。
        """
        path = self._dated_csv(SNAPSHOT_SUBDIR, SNAPSHOT_PREFIX, as_of)
        if path is None:
            return None
        # 读取侧两种形态都接受（2027-01-04 前 16 列、起 18 列），未知列仍 ContractError
        index = self._load_indexed(
            "snapshot", path, SNAPSHOT_COLUMNS, variants=SNAPSHOT_COLUMN_VARIANTS
        )
        raw = index.get(code)
        if raw is None:
            return None
        payload: dict[str, Any] = dict(raw)
        for column, target in (
            ("last", "last_cents"),
            ("prev_close", "prev_close_cents"),
            ("open", "open_cents"),
            ("high", "high_cents"),
            ("low", "low_cents"),
        ):
            payload[target] = _row_to_cents(raw, column)
        return payload

    def pool(self, as_of: str) -> list[dict[str, Any]]:
        """取当日标的池（含 ST 与退市整理标记，**不预先剔除**）。

        功能：
            读 `标的池/universe_<d>.csv`（6 列：`code,name,market,board,st,delist_phase`）。
            为什么不用 `可交易池_<d>.csv`：见模块 docstring 第 1 条——那份表里
            `st` 与 `delist_phase` 恒为 0，会让强制清仓判定与三交易员的剔除分支
            全部失效。三个交易员本来就自己剔 ST 与退市，所以返回全池与返回
            可交易池在选股结果上等价。

            每行额外带一个计算出来的 `tradable`（0/1）：`st != 1` 且
            `delist_phase` 不在 `('', '0')` 之外时才为 1。需要严格 4,424 行的
            调用方按它过滤即可，不必再自己拼判据。

        参数：
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：
            池行列表，每项含 `code` / `name` / `market` / `board` / `st` /
            `delist_phase` / `tradable`。当日无池文件返回空列表。

        异常：
            `ContractError`: 当日份存在但列不符契约。

        副作用：读该 CSV（首次访问时）。
        """
        path = self._dated_csv(POOL_SUBDIR, POOL_PREFIX, as_of)
        if path is None:
            return []
        rows = csvio.read_csv(path, UNIVERSE_DAILY_COLUMNS)
        result: list[dict[str, Any]] = []
        for raw in rows:
            code = str(raw.get("code", "") or "").strip()
            if not code:
                continue
            st_text = str(raw.get("st", "") or "").strip()
            delist_text = str(raw.get("delist_phase", "") or "").strip()
            is_st = st_text == ST_FLAG_ON
            is_delist = delist_text not in DELIST_ABSENT_VALUES
            result.append(
                {
                    "code": code,
                    "name": str(raw.get("name", "") or ""),
                    "market": str(raw.get("market", "") or ""),
                    "board": str(raw.get("board", "") or ""),
                    "st": st_text,
                    "delist_phase": delist_text,
                    # 计算列：ST 与退市整理都算不可交易
                    "tradable": 0 if (is_st or is_delist) else 1,
                }
            )
        return result

    def indicators(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票的财务指标（已并入 `deduct_q` / `deduct_qoq`）。

        功能：
            读 `财务/indicators/indicators_<d>.csv`（33 列），再按 `code` 把
            `财务/derived/derived_latest.csv` 里最新报告期的 `period` /
            `deduct_q` / `deduct_qoq` 三列并进来——契约
            `csv-contracts.md:92` 明确要求 `indicators()` 必须能读到这两列，
            否则左长分批的 F2 判据永远判不过。

            **按「不晚于 as_of 的最近一份」回退**（见模块 docstring 第 3 条，
            与 `valuation()` 同一套 `_latest_csv_at_or_before` 规则）。
            财务数据按报告期变化、没有「当日份」概念：12-03 没有
            `indicators_20261203.csv`，此时用 12-01 那份（装的是 2026 三季报）
            判定，不是偷看未来。返回值的 `source_date` 记录实际取到的是哪一天的份，
            让调用方与报告都能看出这份财务表的采集日。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：
            指标字典（33 列原值 + 3 列派生值 + `source_date`）；没有任何不晚于
            as_of 的日期份或该股不在表内返回 None。

        异常：
            `ContractError`: 命中份存在但列不符契约。

        副作用：读两个 CSV（首次访问时）。
        """
        path = self._latest_csv_at_or_before(
            INDICATORS_SUBDIR, INDICATORS_PREFIX, as_of
        )
        if path is None:
            return None
        index = self._load_indexed("indicators", path, INDICATORS_COLUMNS)
        raw = index.get(code)
        if raw is None:
            return None
        payload: dict[str, Any] = dict(raw)
        # 实际取到的是哪一天采集的财务表：文件名里的日期比行内 report_date 更可信
        # （report_date 是报告期末，同一报告期会有多天采集的副本）
        payload["source_date"] = path.stem[len(INDICATORS_PREFIX) :]
        # 派生表的列头契约未在 contracts.py 登记（16 列、按报告期分文件），
        # 这里只取需要的三列，用文件自带表头读，避免为一处合并新增一份列契约
        derived_path = self._hub_dir / DERIVED_SUBDIR / DERIVED_LATEST_FILE
        if derived_path.is_file():
            derived_raw = self._latest_derived_row(code, derived_path)
            if derived_raw is not None:
                for column in DERIVED_MERGE_COLUMNS:
                    payload[column] = derived_raw.get(column, "")
        return payload

    def _latest_derived_row(self, code: str, path: Path) -> dict[str, str] | None:
        """从 `derived_latest.csv` 取该股**最新报告期**的那一行。

        功能：
            同一只股票在该文件里有三期（2026Q1/Q2/Q3 各一行），按 `code` 直接
            建索引会依赖文件行序、留下「最后出现的那个」——那是隐式约定，
            文件重排就会静默取错期。这里显式比较 `period` 字符串（`2026Q3` 的
            字典序大于 `2026Q2`，同期多行时取先出现的），取最大者。

            整表按 `code -> 最新期行` 建一次索引后缓存，避免 4,606 只股票各扫一遍。

        参数：
            code: 6 位股票代码。
            path: `derived_latest.csv` 路径。

        返回：该股最新报告期的行字典；文件里没有该股返回 None。

        异常：
            `ContractError`: 列不符契约（缺 `code` / `period`）。

        副作用：读该 CSV（首次访问时）；写本实例缓存。
        """
        key = ("derived_latest", str(path))
        cached = self._cache.get(key)
        if cached is None:
            cached = {}
            for row in csvio.read_csv(path, DERIVED_COLUMNS):
                code_text = str(row.get("code", "") or "").strip()
                if not code_text:
                    continue
                period = str(row.get("period", "") or "")
                previous = cached.get(code_text)
                if previous is None or period > str(previous.get("period", "") or ""):
                    cached[code_text] = row
            self._cache[key] = cached
        return cached.get(code)

    def moneyflow(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票当日资金流。

        功能：
            读 `资金流/moneyflow_<d>.csv`（21 列）。东财 `main_net*` 与 Wind
            `wind_main_net*` 两套列**各自原样返回，绝不合并、绝不相加、绝不互相
            填充**——`csv-contracts.md` 陷阱 2 明令禁止，12-03 实测两源符号相反
            的占 49.6%。需要哪一套由判据层自己选（M1 的 `m1_mode` 三段）。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：资金流字典（21 列原值）；当日无文件或该股不在表内返回 None。

        异常：
            `ContractError`: 当日份存在但列不符契约。

        副作用：读该 CSV（首次访问时）。
        """
        path = self._dated_csv(MONEYFLOW_SUBDIR, MONEYFLOW_PREFIX, as_of)
        if path is None:
            return None
        index = self._load_indexed("moneyflow", path, MONEYFLOW_COLUMNS)
        raw = index.get(code)
        return dict(raw) if raw is not None else None

    def industry(self, code: str, as_of: str) -> str | None:
        """取某只股票当日份 f10 的行业归属原值。

        功能：
            读 `基础资料/f10_<YYYYMMDD>.csv`（6 列，`F10_COLUMNS`），只消费 `code`
            与 `industry`。行业字符串**原样返回、去首尾空白后直接用**，不做行业映射、
            不做上位归并（W269 契约 §2.1：同一字符串视为同板块）。
            数据源**只认 `as_of` 当日份**，不读 hub 库 `f10` 表（库只到 2026-12-04，
            回放会串日）、不读 `f10_latest.csv`、不回退到更早的日期份。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：
            行业字符串；以下三种情形一律返回 None（调用方按 fail-closed 处理）：
            当日份缺失、该 code 不在表内、`industry` 为空串。

        异常：
            `ContractError`: 当日份存在但列名/列数不符 `F10_COLUMNS`（不吞）。

        副作用：读该 CSV（首次访问时建索引并缓存）。
        """
        path = self._dated_csv(F10_SUBDIR, F10_PREFIX, as_of)
        if path is None:
            return None
        index = self._load_indexed("f10", path, F10_COLUMNS)
        raw = index.get(code)
        if raw is None:
            return None
        industry = str(raw.get("industry", "") or "").strip()
        return industry or None

    def wind_flow_missing(self, as_of: str) -> bool:
        """判定当日是否属 Wind 缺失期（当日资金流 Wind 六列全空）。

        功能：
            2026-12-31 裁定 #3 与 `trader-contracts.md` §3.2 补-3 规定：缺失期
            禁用 `pct_local` 与 `pct_watchlist` 两源，估值分位记「不可判」。
            判据只认**当日份** `moneyflow_<YYYYMMDD>.csv`：任一 Wind 列有非空
            值即有值日（返回 False），六列全空或当日无资金流文件时返回 True。
            **不得按「pct_watchlist 文件在不在」自行切换**（契约明令禁止）。

        参数：
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：True 表示 Wind 缺失期；False 表示 Wind 有值日。

        异常：
            `ContractError`: 当日份存在但列不符 `MONEYFLOW_COLUMNS`（不吞）。

        副作用：读该 CSV（首次访问时建索引并缓存）。
        """
        path = self._dated_csv(MONEYFLOW_SUBDIR, MONEYFLOW_PREFIX, as_of)
        if path is None:
            return True
        index = self._load_indexed("moneyflow", path, MONEYFLOW_COLUMNS)
        for raw in index.values():
            if any(
                str(raw.get(column, "") or "").strip() for column in WIND_FLOW_COLUMNS
            ):
                return False
        return True

    def valuation(self, code: str, as_of: str) -> dict[str, Any] | None:
        """取某只股票的 5 年估值分位。

        功能：
            取该股的 5 年估值分位，两源按「A 源优先、B 源兜底」合并（口径对齐
            股票投资组左侧长期持有 12-11 旧脚本 `ls_scan_20261211.py:52-55`）：
            - A 源：`估值/pct_local_<d>.csv`（不晚于 as_of 的最近一份）。只有
              `pe_reliable == '1'` 且 `pe_pct_5y` 非空才采信；PB/PS 分位本地名次法
              算不出，保持空串（左长 `_min_valuation_pct` 对空值跳过而不是当 0）。
            - B 源：仅当 A 源没有可用的 PE 分位时才回退到
              `估值/pct_watchlist_<d>.csv`（不晚于 as_of 的最近一份），直接给出
              `pe_pct_5y` / `pb_pct_5y` / `ps_pct_5y` 三套 5 年分位（Wind 名单表）。

            **2026-12-31 起 Wind 缺失期例外（裁定 #3，trader-contracts §3.2 补-3）**：
            当日资金流 Wind 六列全空时 A/B 两源**都不读**，直接返回 None ——
            于是 `pct_src` 为空串、`pe_pct_5y` 为空串，左长 ① 记「不可判」。
            禁止用 `pct_local` 当日份当 ① 通过，也禁止 `pct_watchlist` 旧日期份兜底。

            返回值里 `pct_src` 标记实际采信的是哪一源：`'A'` / `'B'`；两源都
            取不到可用分位时为空串。`source_date` 是实际取到那一份的文件名日期。
            12-11 实测 `601069` 西部黄金在 A 源 `pe_reliable=0`、PE 分位置空，由
            B 源给出 `pe_pct_5y=2.1298` 才进入左长①门（复盘 214 只含它，213≠214）。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：
            估值字典（A 源 9 列原值 + 补空的 PB/PS，或 B 源 15 列原值，再加上
            `source_date` / `pct_src`）；两源都取不到该股、或 Wind 缺失期返回 None。

        异常：
            `ContractError`: 文件存在但列不符契约。

        副作用：读该 CSV（首次访问时）。
        """
        # Wind 缺失期：两源都不读（裁定 #3），① 估值分位记「不可判」
        if self.wind_flow_missing(as_of):
            return None
        payload: dict[str, Any] | None = None
        source_date = ""
        # A 源：本地名次法的 PE 分位，pe_reliable='1' 才采信
        path_a = self._latest_csv_at_or_before(
            VALUATION_SUBDIR, PCT_LOCAL_PREFIX, as_of
        )
        if path_a is not None:
            index_a = self._load_indexed("pct_local", path_a, PCT_LOCAL_COLUMNS)
            raw_a = index_a.get(code)
            if raw_a is not None:
                payload = dict(raw_a)
                # 不采信时置空串而不是置 0：置 0 会让缺数据的票假通过①门
                if str(payload.get("pe_reliable", "")).strip() != "1":
                    payload["pe_pct_5y"] = ""
                if not str(payload.get("pe_pct_5y", "")).strip():
                    payload["pe_pct_5y"] = ""
                # 本地名次法没有 PB/PS 分位，补空串而不是补 0
                payload.setdefault("pb_pct_5y", "")
                payload.setdefault("ps_pct_5y", "")
                source_date = path_a.stem[len(PCT_LOCAL_PREFIX) :]
                payload["source_date"] = source_date
                payload["pct_src"] = (
                    "A" if str(payload.get("pe_pct_5y", "")).strip() else ""
                )
            else:
                payload = None
        # B 源兜底：只在 A 源没有可用 PE 分位时才读 Wind 名单表
        if payload is None or not str(payload.get("pe_pct_5y", "")).strip():
            path_b = self._latest_csv_at_or_before(
                VALUATION_SUBDIR, PCT_WATCHLIST_PREFIX, as_of
            )
            raw_b: dict[str, Any] | None = None
            if path_b is not None:
                index_b = self._load_indexed(
                    "pct_watchlist", path_b, PCT_WATCHLIST_COLUMNS
                )
                raw_b = index_b.get(code)
            if raw_b is not None and path_b is not None:
                payload = dict(raw_b)
                source_date = path_b.stem[len(PCT_WATCHLIST_PREFIX) :]
                payload["source_date"] = source_date
                payload["pct_src"] = "B"
            elif payload is not None:
                # A 源有行但 PE 分位不可用、B 源也没有该股：保留 A 源行，分位全空
                payload["source_date"] = source_date
                payload["pct_src"] = ""
        return payload

    def hi_lo_52w(self, code: str, as_of: str) -> tuple[int, int] | None:
        """取某只股票的 52 周最高价与最低价。

        功能：
            取截至 `as_of` 的最近 `WINDOW_52W_BARS`（250）根日 K，返回
            `max(high_cents)` 与 `min(low_cents)`。**必须用 high/low 而不是 close**：
            `right.py:426` 的 52 周低点过滤写的是 `min(bar["low_cents"])`，
            `rightlong.py` 的距高点距离用的是 52 周最高价（实测 600323 的
            max(high)=3245 与 max(close)=3238 差 7 分，取错会让距离算偏）。

            窗口口径与 `right.py:338-355` 一致：**含当日、最多回溯 250 根**，
            不是「250 个交易日之前的 52 周」。

        参数：
            code: 6 位股票代码。
            as_of: 交易日 `'YYYY-MM-DD'`。

        返回：`(最高价分, 最低价分)`；无 K 线或极值非正时返回 None。

        异常：无。

        副作用：只读（SQLite 查询）。
        """
        rows = self._conn.execute(
            "SELECT high_cents, low_cents FROM ("
            "  SELECT high_cents, low_cents, trade_date FROM bar "
            "  WHERE kind = ? AND code = ? AND trade_date <= ? "
            "  ORDER BY trade_date DESC LIMIT ?"
            ") ORDER BY trade_date",
            (BAR_KIND_DAILY, code, as_of, WINDOW_52W_BARS),
        ).fetchall()
        if not rows:
            return None
        hi_cents = max(int(row["high_cents"]) for row in rows)
        lo_cents = min(int(row["low_cents"]) for row in rows)
        if hi_cents <= 0 or lo_cents <= 0:
            return None
        return hi_cents, lo_cents

    def close_on(self, code: str, day: str) -> int | None:
        """取某只股票某日的收盘价。

        功能：
            查 `bar` 表该日那一根；当日无 K 线（停牌或数据未到）返回 None，
            **不用前一日收盘价兜底**——T+1 校验与前一日总资产都要求「当日真的是
            这一天的价」，兜底会把停牌日算成正常交易日。

        参数：
            code: 6 位股票代码。
            day: 日期 `'YYYY-MM-DD'`。

        返回：收盘价（分）；当日无行情返回 None。

        异常：无。

        副作用：只读（SQLite 查询）。
        """
        row = self._conn.execute(
            "SELECT close_cents FROM bar WHERE kind = ? AND code = ? AND trade_date = ?",
            (BAR_KIND_DAILY, code, day),
        ).fetchone()
        return int(row["close_cents"]) if row is not None else None


# 本模块对外导出的名字
__all__ = [
    "BAR_KIND_DAILY",
    "WINDOW_52W_BARS",
    "HubDataPort",
]

"""`k1` 命令的源侧扫描：把 `trade_data` 的 K 线 CSV 读成可与库比对的索引。

功能：
    关卡 1 的八条判据（`docs/运维/替换顺序表_20261208.md` §3.1）都以「源 CSV」
    为参照物，因此需要一个**只读**的源侧视图：每只证券的数据行数、交易日集合，
    以及抽样验值时要用的逐根五列。

    三条设计约束：

    1. **逐字复用入库那条读法**。读 CSV 一律走 `csvio.iter_rows()`（BOM 处理、
       表头校验、空行跳过），价格与成交量一律走 `store.parse_price_cents()` /
       `store.parse_vol_cents()`。若在这里另写一套解析，验收就变成「拿两套
       实现互相印证」，口径一分叉，判据本身就失效了。
    2. **日期做整数内联**。全量 290 万行只有几百个交易日，把日期字符串映射成
       小整数再进集合，内存从几百 MB 降到几十 MB，比对也快得多。判据输出要
       还原成人读的 `'YYYY-MM-DD'`，故映射双向都留着。
    3. **`--src` 可覆盖源目录**。`csvio.dataset_dir()` 读的是 `config.TRADE_DATA_DIR`
       常量、不接受覆盖参数，而该文件的创建者是开发经理（团队协作规范 C-01），
       我不改它。故本模块自己拼 `<src>/<kind>/<code>.csv`，只把拼好的路径交给
       `csvio.iter_rows()`——目录拼接只有一行，解析仍复用同一套。

参数：无。
返回：无。
异常：见各函数。
副作用：只读源目录，绝不写。

依据：`docs/运维/替换顺序表_20261208.md` §3.1 K1-1/K1-2/K1-4/K1-8 与 §3.1.2。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from stockgroup.data import csvio, store
from stockgroup.errors import ContractError

if TYPE_CHECKING:  # 类型检查期才需要，运行时零开销
    from pathlib import Path


def source_dir(src_root: Path, kind: str) -> Path:
    """给出某个 K 线类别在指定源目录下的子目录。

    功能：
        等价于 `csvio.dataset_dir()`，差别只在于根目录由调用方给，从而支持
        `--src` 覆盖。`kind` 的合法性照 `csvio.KLINE_KINDS` 判——写错目录名会
        让「文件数 0」被误读成「今天没数据」。

    参数：
        src_root: 源根目录（`trade_data` 的等价物）。
        kind: 类别名，取值见 `csvio.KLINE_KINDS`。

    返回：
        该类别的子目录路径。

    异常：
        `ContractError`: `kind` 不在 `KLINE_KINDS` 内。

    副作用：无（纯路径拼接）。
    """
    if kind not in csvio.KLINE_KINDS:
        raise ContractError(
            f"K 线类别只能是 {'/'.join(csvio.KLINE_KINDS)}，收到 {kind!r}"
        )
    return src_root / kind


def source_csv(src_root: Path, kind: str, code: str) -> Path:
    """给出单只证券在指定源目录下的 K 线 CSV 路径。

    功能：
        等价于 `csvio.kline_path()`，区别只在根目录可覆盖。

    参数：
        src_root: 源根目录。
        kind: 类别名。
        code: 6 位证券代码。

    返回：
        `<src_root>/<kind>/<code>.csv`。

    异常：
        `ContractError`: `kind` 非法。

    副作用：无（纯路径拼接）。
    """
    return source_dir(src_root, kind) / f"{code}.csv"


def list_source_codes(src_root: Path, kind: str) -> list[str]:
    """列出某个类别目录下的全部证券代码，按代码升序。

    功能：
        与 `csvio.list_kline_codes()` 同口径（只认 `.csv`、stem 必须全数字、
        升序），只是根目录可覆盖。升序是硬要求：文件系统枚举顺序因机器而异，
        不定序会让同一份数据跑出不同的日志顺序，回执无法逐行比对。

    参数：
        src_root: 源根目录。
        kind: 类别名。

    返回：
        6 位代码字符串列表；目录不存在时返回空列表（由调用方判「没数据」）。

    异常：
        `ContractError`: `kind` 非法。

    副作用：只读目录。
    """
    directory = source_dir(src_root, kind)
    if not directory.is_dir():
        return []
    return sorted(item.stem for item in directory.glob("*.csv") if item.stem.isdigit())


@dataclass
class SourceIndex:
    """源侧索引：每只证券的行数、交易日集合，以及日期字典。

    功能：
        一次扫描（全量约 25 s）供 K1-1、K1-2、K1-4、K1-6 共用。四份判据若各扫
        一遍，光读盘就要 100 s，且四次读到的可能不是同一份源（源每 10 分钟可能
        刷新一次），判据之间会互相矛盾。

    参数：
        row_counts: `(kind, code)` → 该文件的数据行数（不含表头）。
        date_ids: `(kind, code)` → 该文件出现过的交易日 id 集合。
        day_text: 交易日 id → `'YYYY-MM-DD'`，输出还原用。
        files: 已扫描的 CSV 个数。
        bad_rows: 日期字段为空、被跳过的行数。
        source_ids: 扫描结束时源里已有的全部日期 id。之后比库侧时还会
            `intern()` 出「库独有」的新 id，它们不属于源，故必须在这里把
            源集合的边界钉死，否则 K1-4 会把库独有日期错当成源日期。

    返回：无。
    异常：无。
    副作用：无。
    """

    row_counts: dict[tuple[str, str], int] = field(default_factory=dict)
    date_ids: dict[tuple[str, str], frozenset[int]] = field(default_factory=dict)
    day_text: dict[int, str] = field(default_factory=dict)
    files: int = 0
    bad_rows: int = 0
    source_ids: frozenset[int] = frozenset()
    # 日期字符串 → id 的反查表；与 day_text 互为镜像，只在 intern() 内维护
    _day_ids: dict[str, int] = field(default_factory=dict, repr=False)

    def intern(self, day: str) -> int:
        """把交易日字符串映射成稳定的小整数 id。

        功能：
            首次出现时分配下一个 id 并记下原文，之后直接复用。290 万行只产生
            几百个 id，集合比对从「比字符串」退化成「比小整数」。

        参数：
            day: `'YYYY-MM-DD'` 交易日。

        返回：
            该交易日的整数 id（同一字符串恒得同一 id）。

        异常：无。
        副作用：首次出现时改 `day_text` 与 `_day_ids`。
        """
        known = self._day_ids.get(day)
        if known is not None:
            return known
        assigned = len(self.day_text)
        self._day_ids[day] = assigned
        self.day_text[assigned] = day
        return assigned

    @property
    def applied_days(self) -> list[str]:
        """源里出现过的全部交易日，升序。

        功能：
            K1-4 的双向集合比对与 K1-6 的失效余量都从这份有序清单算，避免两处
            各排一次。只取 `source_ids` 内的 id——`day_text` 后续可能被库侧
            `intern()` 追加进「库独有」的日期，那不属于源。

        参数：无。

        返回：
            升序的 `'YYYY-MM-DD'` 列表（已去重）。

        异常：无。
        副作用：无（每次现排，条目数只有几百）。
        """
        return sorted(self.day_text[item] for item in self.source_ids)

    @property
    def total_rows(self) -> int:
        """源侧数据行数合计（不含表头）。

        功能：
            K1-2 的左半边。

        参数：无。
        返回：整数行数。
        异常：无。
        副作用：无（纯累加）。
        """
        return sum(self.row_counts.values())

    def decode(self, ids: frozenset[int]) -> list[str]:
        """把日期 id 集合还原成人读的日期字符串，升序。

        功能：
            判据输出要打印「哪几天是源独有、哪几天是库独有」，id 对人无用。

        参数：
            ids: 日期 id 集合。

        返回：
            升序的 `'YYYY-MM-DD'` 列表。

        异常：无。
        副作用：无（纯函数）。
        """
        return sorted(self.day_text[item] for item in ids)


def scan_source(src_root: Path) -> SourceIndex:
    """扫描源目录下的全部 K 线 CSV，产出源侧索引。

    功能：
        按 `daily` → `etf` → `index` 顺序逐文件流式读，只取日期列与行数，
        不解析价格（K1-1/K1-4 只判结构与日期集合，取值另由 K1-8 抽样验）。
        日期为空的坏行跳过并计入 `bad_rows`：入库侧同样会跳过它，因此这类行
        最终会表现为「行数不一致」——那是真话，不该在这里被静默消化。

    参数：
        src_root: 源根目录。

    返回：
        源侧索引。

    异常：
        `ContractError`: 某个文件缺表头或列名不符时抛出（不是行级问题，应当停）。

    副作用：只读源目录。
    """
    index = SourceIndex()
    for kind in csvio.KLINE_KINDS:
        for code in list_source_codes(src_root, kind):
            count = 0
            ids: set[int] = set()
            csv_path = source_csv(src_root, kind, code)
            for fields in csvio.iter_rows(csv_path, csvio.KLINE_COLUMNS):
                day = fields[0].strip()
                if not day:
                    index.bad_rows += 1
                    continue
                count += 1
                ids.add(index.intern(day))
            index.row_counts[(kind, code)] = count
            index.date_ids[(kind, code)] = frozenset(ids)
            index.files += 1
    # 扫描结束即钉死源日期集合的边界；后续 lib 侧 intern() 出的新日期不在其中
    index.source_ids = frozenset(index.day_text)
    return index


def read_source_bars(
    src_root: Path, kind: str, code: str
) -> dict[str, tuple[int, int, int, int, int]]:
    """读单只证券的全部 K 线，把五列换算成与库同单位的整数。

    功能：
        K1-8 抽样验值用。价格走 `store.parse_price_cents()`（全仓唯一的元转分
        入口，`ROUND_HALF_UP`），成交量走 `store.parse_vol_cents()`（单位手）。
        两处都复用库侧同一个函数，比对才成立——若这里用 float 乘 100，换算
        差异会混进「判据报红」里，分不清是数据错还是实现错。

    参数：
        src_root: 源根目录。
        kind: 类别名。
        code: 6 位证券代码。

    返回：
        `{交易日: (开, 高, 低, 收, 量)}`，五列均为整数（价格分为单位、成交量手）。

    异常：
        `ContractError`: 表头不符、价格或成交量无法换算时抛出。

    副作用：只读该文件。
    """
    bars: dict[str, tuple[int, int, int, int, int]] = {}
    csv_path = source_csv(src_root, kind, code)
    for fields in csvio.iter_rows(csv_path, csvio.KLINE_COLUMNS):
        day = fields[0].strip()
        bars[day] = (
            store.parse_price_cents(fields[1]),
            store.parse_price_cents(fields[2]),
            store.parse_price_cents(fields[3]),
            store.parse_price_cents(fields[4]),
            store.parse_vol_cents(fields[5]),
        )
    return bars

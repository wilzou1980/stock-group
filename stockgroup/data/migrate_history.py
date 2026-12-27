"""`migrate-history`：把外部只读区的历史数据一次性搬进本仓（K 线 / 派生层 / 产物目录）。

功能：
    本模块负责三段迁移，第四段（账本）在 `stockgroup/data/migrate_ledger.py`：

    1. **K 线整表重建**：调用方传入的 `ingest_bar` 回调负责「先清空 `bar` 再按
       源根整表灌」，本模块只做前后快照与重复组校验。重建而非增量，是因为源
       侧 2,901,837 行与本仓 2,924,032 行差 22,195 行、且本仓多出 5 个源里没有
       的交易日——增量 UPSERT 只能加不能减，永远收敛不到与源逐日相等。
    2. **派生层**：把源 `data_hub` 的日期份按目录结构复制进本仓 `data/hub`
       （只认 `.csv` 与 `.meta.json`，跳过 `gaps_` / `qc_` 诊断文件），再按区间
       调 `ingest_hub.ingest_range` 灌进派生库。先复制再灌库，保证「库里有的
       每一份都能在本仓归档里找到」，而不是只读外部目录。
    3. **产物归档**：把三位交易员的复盘、Chief 的简报与微信稿、筛选报告、
       全量明细按日期归档到 `data/outputs/<YYYYMMDD>/`。同一目标文件名出现
       多份来源时取修改时间最新的一份（需求 U-3），并把被丢弃的份数报出来。

    幂等：复制用 sha256 比对，内容相同计 `unchanged` 不重写；灌库本身是
    「逐日期份整片替换」，重复跑结果相同；`bar` 重建每次从源重来。三段都
    不写源目录。

参数：无（模块级常量见下方）。

返回：无。

异常：
    `DataMissingError`: 源目录、目标库 `bar` 表或派生层源不在。
    `UsageError`: 分段名非法或区间倒置。
    `ContractError`: 重建后 `bar` 出现重复组（源或读入逻辑已坏，不能继续交付）。

副作用：
    写 `data/hub` 文件、目标 `bar` 表、目标派生库 25 张表与 `ingest_gap`、
    `data/outputs/<日期>/` 文件；不碰源目录与 `switches.json`。
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.data import db, ingest_hub
from stockgroup.errors import ContractError, DataMissingError, UsageError

# 迁移分段的合法取值；`--section` 可按此逐个跑，缺省全跑
SECTIONS: tuple[str, ...] = ("bar", "hub", "outputs", "ledger")

# K 线重建的起点：etf / index 源最早 2024-05-13，daily 最早 2023-11-28；
# 这里取更早的 2023-11-28 作为「整表重建」的过滤下限，等于把源里有的日子全要
BAR_SINCE: date = date(2023, 11, 28)

# 传给 `store.ingest_since` 的重建起点：早于任何真实交易日，等价于清空整表
BAR_REBUILD_FROM: str = "1900-01-01"

# 派生层迁移的缺省区间（需求单给定的 2026-11-06 ~ 2026-12-25）
HUB_FROM: date = date(2026, 11, 6)
HUB_TO: date = date(2026, 12, 25)

# 派生层里只搬数据文件：`.csv` 正文与 `.meta.json` 元数据；诊断产物不搬
_HUB_SUFFIXES: tuple[str, ...] = (".csv", ".meta.json")

# 诊断类文件前缀：缺口账、质量抽查、清单；这些由本仓流水线自己重算，不迁
# 源侧不搬的文件前缀：质量抽查与本仓清单文件，属自产重算产物，搬来会与自产份混口径。
# 注意 `gaps_*.json` 不在其列——`check` 的「meta.gaps.total_in_file 与 gaps 文件条数
# 自洽」一项要读它，不搬就是 FAIL（2026-12-27 实测 FAIL=1）。
_HUB_SKIP_PREFIXES: tuple[str, ...] = ("qc_", "bom_manifest")

# 目标文件名里的日期占位符
_DAY_PLACEHOLDER: str = "{d}"

# 文件名日期抽取：8 位紧凑日期
_DAY_PATTERN: re.Pattern[str] = re.compile(r"(\d{8})")


@dataclass(slots=True)
class MigrateReport:
    """一次 `migrate-history` 的分段结果。

    功能：
        按分段名收集 `dict` 结果，供文本与 JSON 两种输出形态渲染。数字一律
        由各分段函数现算，本类不做任何补算或写死。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无。
    """

    # 分段名 -> 该段结果（结构由各段自定，文本渲染只取通用计数）
    sections: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, name: str, payload: dict[str, Any]) -> None:
        """登记一段的结果。

        参数：
            name: 分段名（`SECTIONS` 之一）。
            payload: 该段结果字典。

        返回：无。
        异常：无。
        副作用：修改自身 `sections`。
        """
        self.sections[name] = payload

    def as_json(self) -> str:
        """把全部结果序列化成单行 JSON。

        参数：无。
        返回：JSON 文本（`ensure_ascii=False`）。
        异常：`TypeError`: 结果里混入不可序列化对象（属实现错误）。
        副作用：无。
        """
        return json.dumps(self.sections, ensure_ascii=False, default=str)

    def as_text(self) -> str:
        """把各段结果压成一行一段的可读文本。

        参数：无。
        返回：多行文本，每段一行。
        异常：无。
        副作用：无。
        """
        lines: list[str] = []
        for name in SECTIONS:
            if name not in self.sections:
                continue
            payload = self.sections[name]
            if name == "bar":
                lines.append(_bar_line(payload))
            elif name == "hub":
                lines.append(_hub_line(payload))
            elif name == "outputs":
                lines.append(_outputs_line(payload))
            elif name == "ledger":
                lines.append(_ledger_line(payload))
        return "\n".join(lines)


def sha256_file(path: Path) -> str:
    """算文件的 sha256（流式读，避免把大 CSV 整体读进内存）。

    参数：
        path: 文件路径。

    返回：64 位十六进制摘要。

    异常：
        `DataMissingError`: 文件不存在。

    副作用：只读。
    """
    if not path.is_file():
        raise DataMissingError(f"文件不存在：{path}")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bar_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    """数一遍 `bar` 表的现状：按 `kind` 的行数 / 交易日数 / 起止日 + 重复组。

    功能：
        迁移前后的对照必须来自同一套现算口径，故抽成一个函数两边共用。
        `kind` 顺序按 `MAX(kind)` 不稳定，这里显式排序，便于人工对照。

    参数：
        conn: 已打开的库连接。

    返回：
        `{"kinds": {kind: {rows, days, min, max}}, "rows_total", "dups"}`。

    异常：
        `DataMissingError`: 目标库没有 `bar` 表。

    副作用：只读。
    """
    try:
        rows = conn.execute(
            "SELECT kind, COUNT(*), COUNT(DISTINCT trade_date),"
            " MIN(trade_date), MAX(trade_date)"
            " FROM bar GROUP BY kind ORDER BY kind"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        raise DataMissingError(f"目标库没有 bar 表，先跑 init：{exc}") from exc
    kinds: dict[str, dict[str, Any]] = {}
    for kind, count, days, first_day, last_day in rows:
        kinds[str(kind)] = {
            "rows": int(count),
            "days": int(days),
            "min": first_day,
            "max": last_day,
        }
    dups = int(
        conn.execute(
            "SELECT COUNT(*) FROM ("
            " SELECT code, trade_date, kind FROM bar"
            " GROUP BY code, trade_date, kind HAVING COUNT(*) > 1)"
        ).fetchone()[0]
    )
    return {
        "kinds": kinds,
        "rows_total": sum(int(item["rows"]) for item in kinds.values()),
        "dups": dups,
    }


def migrate_bar(
    conn: sqlite3.Connection,
    ingest_bar: Callable[[], None],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """整表重建 `bar`，并给出前后快照与重复组校验。

    功能：
        把「怎么清、怎么灌」留给调用方（`cmd_migrate_history` 复用 `_source_root`
        临时改写 K 线源根后调 `store.ingest_since`），本函数只保证：重建前后各
        数一遍，重建后重复组必须为 0，否则抛 `ContractError` 让命令以退出码 2
        结束——重复组会直接破坏 `bar` 的唯一性前提，不能带着它继续写账本。

    参数：
        conn: 目标库连接。
        ingest_bar: 无参回调，执行「清空 + 整表重灌」。
        dry_run: 为真时只数现状，不调用回调。

    返回：
        `{"dry_run", "before", "after", "delta_rows"}`；`after` 在 dry_run 时为 None。

    异常：
        `ContractError`: 重建后存在重复组。

    副作用：dry_run 为假时写 `bar` 表。
    """
    before = _bar_snapshot(conn)
    if dry_run:
        return {"dry_run": True, "before": before, "after": None, "delta_rows": 0}
    ingest_bar()
    after = _bar_snapshot(conn)
    if after["dups"]:
        raise ContractError(
            f"bar 重建后仍有 {after['dups']} 组重复 (code, trade_date, kind)，"
            "不能继续迁移"
        )
    return {
        "dry_run": False,
        "before": before,
        "after": after,
        "delta_rows": int(after["rows_total"]) - int(before["rows_total"]),
    }


def find_invalid_hub_files(hub_src: Path) -> dict[str, str]:
    """找出「源侧就过不了灌库必填校验」的日期份，返回相对路径 → 原因。

    功能：
        只认一种已知情形：名单请求份（`估值/pct_watchlist_*.csv`）的 `name`
        列整列空白。BOT 侧在 Wind 额度耗尽时正是这样落盘（meta 里
        `stop_reason = wind_quota_exhausted`、`filled = 0`），本仓灌库校验
        要求 name 非空，这类份必然被拒。迁移不造数、不改源，做法是**不搬**
        这一份，让灌库把它记成缺口（`ingest_gap`），并在回执里点名。

        除这一种情形外一律报错：其它原因的必填列空白是真缺陷，不能被
        「跳过」悄悄抹平。

    参数：
        hub_src: 源 `data_hub` 根目录。

    返回：`{"估值/文件名": 原因}`；无命中时为空字典。

    异常：
        `ContractError`: 名单请求份 name 整列空白且 meta 未标注 Wind 额度耗尽。

    副作用：只读。
    """
    invalid: dict[str, str] = {}
    watch_dir = hub_src / "估值"
    if not watch_dir.is_dir():
        return invalid
    for path in sorted(watch_dir.glob("pct_watchlist_*.csv")):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, [])
            if "name" not in header:
                continue
            name_index = header.index("name")
            if any(len(row) > name_index and row[name_index].strip() for row in reader):
                continue
        meta_path = path.with_name(path.name[: -len(".csv")] + ".meta.json")
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        # stop_reason 在源 meta 里嵌在 checks 下，兼看顶层以防格式演进
        checks = meta.get("checks")
        stop_reason = meta.get("stop_reason")
        if stop_reason is None and isinstance(checks, dict):
            stop_reason = checks.get("stop_reason")
        if stop_reason != "wind_quota_exhausted":
            raise ContractError(
                f"{path.name} 的 name 列整列空白，且 meta 未标注 wind_quota_exhausted，"
                "拒绝按「源侧缺口」跳过，请先核对源数据"
            )
        invalid[f"估值/{path.name}"] = (
            "name 列整列空白（meta.stop_reason=wind_quota_exhausted）"
        )
        invalid[f"估值/{meta_path.name}"] = "随同名 CSV 一并跳过"
    return invalid


def copy_hub_files(
    src_root: Path,
    dst_root: Path,
    *,
    dry_run: bool = False,
    skip: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """把源派生层的日期份按目录结构复制进本仓 `data/hub`。

    功能：
        只搬 `.csv`、`.meta.json` 与 `.json`（源侧 `gaps_<date>.json` 缺口账是
        `check` 的判据之一，必须搬），跳过 `qc_` / `bom_manifest` 前缀的诊断文件
        ——质量抽查与本仓清单属自产重算产物，复制过来等于把两套口径混进同一目录。
        目标已存在且 sha256 相同计 `unchanged` 不重写（幂等的关键）；内容不同
        时以源为准覆盖，并把相对路径记进 `overwritten`，让回执能交代覆盖了
        哪些份（12-22/12-23/12-25 三天的自产份可能被源覆盖）。

    参数：
        src_root: 源 `data_hub` 根目录。
        dst_root: 本仓 `data/hub` 根目录。
        dry_run: 为真时只统计，不落盘。
        skip: 不搬的相对路径集合（源侧已知缺口份，由 `find_invalid_hub_files` 给出）。

    返回：
        `{"copied", "unchanged", "skipped", "overwritten": [...], "files_total"}`。

    异常：
        `DataMissingError`: 源目录不存在。

    副作用：dry_run 为假时写目标目录文件。
    """
    if not src_root.is_dir():
        raise DataMissingError(f"派生层源目录不存在：{src_root}")
    copied = 0
    unchanged = 0
    skipped = 0
    files_total = 0
    overwritten: list[str] = []
    for path in sorted(src_root.rglob("*")):
        if not path.is_file():
            continue
        files_total += 1
        name = path.name
        is_meta = name.endswith(".meta.json")
        if not (is_meta or name.endswith((".csv", ".json"))):
            skipped += 1
            continue
        if name.startswith(_HUB_SKIP_PREFIXES):
            skipped += 1
            continue
        relative = path.relative_to(src_root)
        # Windows 上 `str(Path)` 是反斜杠，而 skip 里的键统一用正斜杠，必须归一
        if relative.as_posix() in skip:
            skipped += 1
            continue
        target = dst_root / relative
        if target.is_file():
            if sha256_file(target) == sha256_file(path):
                unchanged += 1
                continue
            overwritten.append(str(relative))
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        copied += 1
    return {
        "copied": copied,
        "unchanged": unchanged,
        "skipped": skipped,
        "overwritten": overwritten,
        "files_total": files_total,
    }


def migrate_hub(
    hub_src: Path,
    hub_dst: Path,
    hub_conn: sqlite3.Connection,
    date_from: date,
    date_to: date,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """派生层两件事：先把源日期份复制进本仓归档，再按区间灌进派生库。

    功能：
        复制与灌库分开报数：复制份数说明归档是否完整，灌库的 `counts` /
        `rows` / `gaps` 说明库里到底落了什么。灌库用 `hub_root=hub_dst`
        而不是源目录，保证「库里每一份都在本仓归档里」，而不是依赖外部只读区。

    参数：
        hub_src: 源 `data_hub` 根目录。
        hub_dst: 本仓 `data/hub` 根目录。
        hub_conn: 派生库连接。
        date_from: 灌库起始交易日。
        date_to: 灌库结束交易日。
        dry_run: 为真时只做复制统计，不灌库。

    返回：
        `{"copy": 复制统计, "ingest": None 或 {counts, rows, days_all_tables, ...}}`。

    异常：
        `UsageError`: 区间倒置。
        `DataMissingError`: 源目录不存在。
        `ContractError`: meta 的 `as_of` 与文件名不符（由 `ingest_hub` 抛）。

    副作用：写 `data/hub` 文件与派生库 25 张表。
    """
    if date_from > date_to:
        raise UsageError(
            f"--from {date_from.isoformat()} 晚于 --to {date_to.isoformat()}，请检查参数顺序"
        )
    # 源侧已知缺口份（name 整列空白）不搬，留给灌库记缺口，避免整段迁移被一份拒掉
    invalid = find_invalid_hub_files(hub_src)
    copy_stat = copy_hub_files(hub_src, hub_dst, dry_run=dry_run, skip=set(invalid))
    # 之前跑过一次（或本仓自产）的同名份要清掉，否则灌库仍会扫到并拒收
    removed_stale: list[str] = []
    for relative in sorted(invalid):
        stale = hub_dst / relative
        if stale.is_file():
            if not dry_run:
                stale.unlink()
            removed_stale.append(relative)
    payload: dict[str, Any] = {
        "copy": copy_stat,
        "ingest": None,
        "skipped_invalid": invalid,
        "removed_stale": removed_stale,
    }
    if dry_run:
        return payload
    stat = ingest_hub.ingest_range(hub_conn, date_from, date_to, hub_root=hub_dst)
    payload["ingest"] = {
        "counts": dict(stat.counts),
        "rows": dict(stat.rows),
        "days_all_tables": stat.days_all_tables,
        "days_core_only": stat.days_core_only,
        "gaps_judged": stat.gaps_judged,
        "gaps_total": stat.gaps_total,
        "files": stat.files,
        "ingested": stat.ingested,
    }
    return payload


@dataclass(frozen=True, slots=True)
class OutputSpec:
    """一个归档来源的说明：哪个目录、文件名模板、是否带日期。

    功能：
        把「BOT 侧哪个文件对应本仓 `data/outputs/<日期>/` 哪个名字」写成表，
        归档逻辑只遍历这张表，新增来源改表即可，不用改函数体。

    参数：
        category: 分类名，用于回执分类计数。
        relative_dir: 相对股票投资组根目录的子目录。
        pattern: 文件名模板，`{d}` 代表 `YYYYMMDD`；不带日期时原样匹配。
        dated: 文件名是否含日期；不含日期的（成交台账）落到最新日期目录。

    返回：无。
    异常：无。
    副作用：无。
    """

    # 分类名（右侧长期持有复盘 / 右侧交易员复盘 / 成交台账 / 简报 / 微信稿 / 筛选报告）
    category: str
    # 相对股票投资组根目录的来源子目录
    relative_dir: str
    # 文件名模板，`{d}` 为日期占位符
    pattern: str
    # 文件名是否带日期
    dated: bool = True


# 归档来源表：顺序即文档顺序，重复项不影响结果
_OUTPUT_SPECS: tuple[OutputSpec, ...] = (
    OutputSpec(
        "rightlong_review",
        "右侧长期持有交易员/output",
        f"右侧长期持有_复盘与挂单_{_DAY_PLACEHOLDER}.md",
    ),
    OutputSpec(
        "right_review",
        "右侧交易员/output",
        f"右侧交易员_复盘与挂单_{_DAY_PLACEHOLDER}.md",
    ),
    OutputSpec(
        "right_ledger", "右侧交易员/output", "右侧交易员_成交台账.md", dated=False
    ),
    OutputSpec(
        "leftlong_review",
        "左侧长期持有交易员/output",
        f"左侧长期持有_复盘_{_DAY_PLACEHOLDER}.md",
    ),
    OutputSpec(
        "leftlong_ledger",
        "左侧长期持有交易员/output",
        f"左侧长期持有_成交记录_{_DAY_PLACEHOLDER}.md",
    ),
    OutputSpec("brief", "Chief/output", f"复盘简报_{_DAY_PLACEHOLDER}.md"),
    OutputSpec("wechat", "Chief/output", f"微信待推送_复盘_{_DAY_PLACEHOLDER}.txt"),
    OutputSpec("screen", "股票筛选员/output", f"筛选报告_{_DAY_PLACEHOLDER}.md"),
    OutputSpec("full_detail", "股票筛选员/data", f"全量明细_{_DAY_PLACEHOLDER}.csv"),
    OutputSpec("tiered", "股票筛选员/data", f"tiered_{_DAY_PLACEHOLDER}.json"),
)


def _spec_regex(spec: OutputSpec) -> re.Pattern[str]:
    """把文件名模板编译成正则（`{d}` 捕获 8 位日期）。

    参数：
        spec: 归档来源说明。

    返回：编译后的正则，`group(1)` 为日期（不带日期时无捕获组）。

    异常：无。
    副作用：无。
    """
    literal = re.escape(spec.pattern).replace(re.escape(_DAY_PLACEHOLDER), r"(\d{8})")
    return re.compile(literal + r"\Z")


def _matches_for_spec(group_root: Path, spec: OutputSpec) -> list[tuple[str, Path]]:
    """列出一个来源在源目录里命中的 (日期, 路径)。

    参数：
        group_root: 股票投资组根目录。
        spec: 归档来源说明。

    返回：命中列表；目录不存在时返回空列表。

    异常：无。
    副作用：只读。
    """
    base = group_root / spec.relative_dir
    if not base.is_dir():
        return []
    if not spec.dated:
        target = base / spec.pattern
        return [("", target)] if target.is_file() else []
    regex = _spec_regex(spec)
    hits: list[tuple[str, Path]] = []
    for path in sorted(base.glob(spec.pattern.replace(_DAY_PLACEHOLDER, "*"))):
        if not path.is_file():
            continue
        matched = regex.match(path.name)
        if matched:
            hits.append((matched.group(1), path))
    return hits


def archive_outputs(
    group_root: Path,
    outputs_root: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """把源目录里的复盘 / 简报 / 筛选产物按日期归档进 `data/outputs/<YYYYMMDD>/`。

    功能：
        同一目标文件名（同一天同一类）在源里出现多份时，按修改时间取最新一份
        （需求 U-3），其余计入 `dropped_duplicates` 并记录被丢弃的路径，让回执
        能说明「多份来源选了哪份」。不带日期的台账落到现存最新的日期目录，
        避免生成一个非法日期目录。

        复制用 sha256 比对：相同计 `unchanged` 不重写，保证连跑两次产物 md5 不变。

        目标已存在且内容不同时**保留既有文件、不覆盖**，计入 `conflicts` 并列出
        目标路径。原因：同名文件不一定是同一产物——源侧
        `全量明细_<date>.csv` 是 131 列旧版表头（无 `tier_main`），而本仓
        `screen` 写的是 23 列新版表头，`caliber-diff` 按固定路径读它做同日比对；
        覆盖会让已交付命令失效（2026-12-27 实测 `test_caliber_diff_same_day_is_comparable`
        红）。冲突交回执请开发经理定，代码不替它决定。

    参数：
        group_root: 股票投资组根目录。
        outputs_root: 本仓产物根目录（`data/outputs`）。
        dry_run: 为真时只统计，不落盘。

    返回：
        `{"copied", "unchanged", "conflicts", "conflict_files": [...],
        "dropped_duplicates", "by_category", "by_day", "dropped": [...],
        "files_total"}`。

    异常：
        `DataMissingError`: 源根目录不存在。

    副作用：dry_run 为假时写 `data/outputs/<日期>/` 文件。
    """
    if not group_root.is_dir():
        raise DataMissingError(f"股票投资组源目录不存在：{group_root}")
    hits: list[tuple[str, OutputSpec, Path]] = []
    for spec in _OUTPUT_SPECS:
        for day, path in _matches_for_spec(group_root, spec):
            hits.append((day, spec, path))
    dated_days = [day for day, spec, _ in hits if spec.dated and day]
    if not dated_days:
        raise DataMissingError(f"源目录里没有任何带日期的复盘产物：{group_root}")
    latest_day = max(dated_days)

    # (目标日期, 目标文件名) -> 选中的源路径；同键多份取 mtime 最新
    chosen: dict[tuple[str, str], tuple[float, Path]] = {}
    dropped: list[str] = []
    for day, spec, path in hits:
        target_day = day if spec.dated else latest_day
        key = (target_day, path.name)
        stamp = path.stat().st_mtime
        previous = chosen.get(key)
        if previous is None:
            chosen[key] = (stamp, path)
            continue
        if stamp > previous[0]:
            dropped.append(f"{previous[1]}（较早，未采用）")
            chosen[key] = (stamp, path)
        else:
            dropped.append(f"{path}（较早，未采用）")

    copied = 0
    unchanged = 0
    conflicts: list[str] = []
    by_category: dict[str, int] = {}
    by_day: dict[str, int] = {}
    for (target_day, name), (_, path) in sorted(chosen.items()):
        target = outputs_root / target_day / name
        category = next(
            spec.category
            for spec in _OUTPUT_SPECS
            if spec.pattern == _pattern_for(name)
        )
        by_category[category] = by_category.get(category, 0) + 1
        by_day[target_day] = by_day.get(target_day, 0) + 1
        if target.is_file():
            if sha256_file(target) == sha256_file(path):
                unchanged += 1
                continue
            conflicts.append(str(target))
            continue
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        copied += 1
    return {
        "copied": copied,
        "unchanged": unchanged,
        "conflicts": len(conflicts),
        "conflict_files": conflicts,
        "dropped_duplicates": len(dropped),
        "dropped": dropped,
        "by_category": by_category,
        "by_day": by_day,
        "files_total": len(chosen),
    }


def _pattern_for(name: str) -> str:
    """把一个实际文件名还原成它所属来源的模板（把 8 位日期换回 `{d}`）。

    参数：
        name: 实际文件名。

    返回：模板字符串；名称里没有日期时原样返回。

    异常：无。
    副作用：无。
    """
    return _DAY_PATTERN.sub(_DAY_PLACEHOLDER, name, count=1)


def run_migrate_history(
    args: Any, ingest_bar: Callable[[sqlite3.Connection], None]
) -> int:
    """`migrate-history` 的处理主体：按分段跑迁移并输出结果。

    功能：
        分段顺序固定 `bar → hub → outputs → ledger`：账本段的资金曲线要用
        `bar` 的收盘价，派生层与账本互不依赖，产物归档无依赖。`--section`
        可只跑其中几段，但跑 `ledger` 前必须已有重建后的 `bar`（调用方负责）。

        连接按需打开：`outputs` 段完全不碰库；只跑 `outputs` 时不会创建空的
        库文件。

    参数：
        args: 含 `trade_src`、`hub_src`、`group_src`、`sections`、`date_from`、
            `date_to`、`db`、`hub_db`、`dry_run`、`json_output` 的命名空间。
        ingest_bar: 接收连接、执行 `bar` 整表重建的回调。

    返回：进程退出码，0 成功。

    异常：
        `UsageError`: 分段名非法。
        `DataMissingError`: 三个源目录任一不存在。
        `ContractError`: `bar` 重建后重复组非 0，或派生层 meta 不一致。

    副作用：见各分段函数；另向标准输出打印汇总。
    """
    sections = list(args.sections or SECTIONS)
    unknown = [name for name in sections if name not in SECTIONS]
    if unknown:
        raise UsageError(
            f"未知分段：{', '.join(unknown)}；合法值：{', '.join(SECTIONS)}"
        )

    trade_src = Path(args.trade_src)
    hub_src = Path(args.hub_src)
    group_src = Path(args.group_src)
    for label, path in (("K 线", trade_src), ("派生层", hub_src), ("产物", group_src)):
        if not path.is_dir():
            raise DataMissingError(f"{label}源目录不存在：{path}")

    db_path = Path(args.db) if getattr(args, "db", None) else config.DB_PATH
    hub_db_path = (
        Path(args.hub_db) if getattr(args, "hub_db", None) else config.HUB_DB_PATH
    )
    dry_run = bool(getattr(args, "dry_run", False))
    report = MigrateReport()

    if "bar" in sections:
        conn = db.connect(db_path)
        try:
            report.add(
                "bar", migrate_bar(conn, lambda: ingest_bar(conn), dry_run=dry_run)
            )
        finally:
            conn.close()

    if "hub" in sections:
        hub_conn = db.connect(hub_db_path)
        try:
            report.add(
                "hub",
                migrate_hub(
                    hub_src,
                    config.DATA_HUB_BUILT_DIR,
                    hub_conn,
                    args.date_from,
                    args.date_to,
                    dry_run=dry_run,
                ),
            )
        finally:
            hub_conn.close()

    if "outputs" in sections:
        report.add(
            "outputs",
            archive_outputs(group_src, config.OUTPUTS_DIR, dry_run=dry_run),
        )

    if "ledger" in sections:
        # 延迟导入：账本段依赖 bar 表，且 import 期会连带 account/data 模块
        from stockgroup.data import migrate_ledger

        conn = db.connect(db_path)
        try:
            report.add(
                "ledger",
                migrate_ledger.migrate_ledger(
                    conn,
                    group_root=group_src,
                    date_to=args.date_to,
                    dry_run=dry_run,
                ),
            )
        finally:
            conn.close()

    if getattr(args, "json_output", False):
        print(report.as_json())
    else:
        print(report.as_text())
    return 0


def _bar_line(payload: dict[str, Any]) -> str:
    """渲染 `bar` 段一行文本。

    参数：
        payload: `migrate_bar` 的返回值。

    返回：单行文本。

    异常：无。
    副作用：无。
    """
    after = payload.get("after") or payload.get("before") or {}
    kinds = after.get("kinds", {})
    parts = [f"{kind}={item['rows']}" for kind, item in kinds.items()]
    days = ", ".join(f"{kind}日数={item['days']}" for kind, item in kinds.items())
    prefix = (
        "[migrate-history] bar(dry-run)"
        if payload.get("dry_run")
        else "[migrate-history] bar"
    )
    return (
        f"{prefix} rows={after.get('rows_total', 0)} ({' '.join(parts)}) "
        f"{days} delta={payload.get('delta_rows', 0)} dups={after.get('dups', 0)}"
    )


def _hub_line(payload: dict[str, Any]) -> str:
    """渲染 `hub` 段一行文本。

    参数：
        payload: `migrate_hub` 的返回值。

    返回：单行文本。

    异常：无。
    副作用：无。
    """
    copy_stat = payload.get("copy", {})
    text = (
        f"[migrate-history] hub copied={copy_stat.get('copied', 0)} "
        f"unchanged={copy_stat.get('unchanged', 0)} skipped={copy_stat.get('skipped', 0)}"
    )
    invalid = payload.get("skipped_invalid") or {}
    if invalid:
        names = sorted(
            {path.split("/")[-1] for path in invalid if path.endswith(".csv")}
        )
        text += f" skipped_invalid={len(names)}"
        if names:
            text += f"（{','.join(names)}）"
    ingest = payload.get("ingest")
    if ingest is None:
        return text + " (dry-run)"
    counts = " ".join(f"{key}={value}" for key, value in ingest["counts"].items())
    rows_total = sum(int(value) for value in ingest["rows"].values())
    return (
        text
        + f" ingested={ingest['ingested']} rows={rows_total} "
        + f"days_all={ingest['days_all_tables']} gaps={ingest['gaps_judged']} ({counts})"
    )


def _outputs_line(payload: dict[str, Any]) -> str:
    """渲染 `outputs` 段一行文本。

    参数：
        payload: `archive_outputs` 的返回值。

    返回：单行文本。

    异常：无。
    副作用：无。
    """
    categories = " ".join(
        f"{key}={value}" for key, value in sorted(payload["by_category"].items())
    )
    return (
        f"[migrate-history] outputs copied={payload['copied']} "
        f"unchanged={payload['unchanged']} days={len(payload['by_day'])} "
        f"conflicts={payload['conflicts']} "
        f"dropped={payload['dropped_duplicates']} ({categories})"
    )


def _ledger_line(payload: dict[str, Any]) -> str:
    """渲染 `ledger` 段一行文本。

    参数：
        payload: `migrate_ledger.migrate_ledger` 的返回值。

    返回：单行文本。

    异常：无。
    副作用：无。
    """
    return (
        f"[migrate-history] ledger trades_parsed={payload.get('trades_parsed', 0)} "
        f"trades_added={payload.get('trades_added', 0)} "
        f"holdings_removed={len(payload.get('holdings_removed', []))} "
        f"equity_upserted={payload.get('equity_upserted', 0)} "
        f"totals={payload.get('totals', {})}"
    )

"""一次性回填：把 2026-12-31 收盘快照两数据集补上外盘/内盘两列（#W331）。

功能：
    按需求 `docs/需求/需求_20270102_外盘内盘历史回填.md` A-02/A-03，把「有真实当日
    数据源可查」的 2026-12-31 两份收盘快照（个股 16→18 列、ETF 18→20 列）在**行尾追加**
    `outer_vol,inner_vol` 两列：前 16/18 列逐字节保留本仓原值，不整行替换。
    同时重写两份 CSV 的 meta 与 latest（md5/bytes/rows/columns/note/source/checks）。
    其余 43 个历史交易日无源可查，不造数、不回填。

口径：
    - 个股两列来源：BOT 数据整理员 2026-12-31 dryrun 真实抓取腾讯 qt.gtimg f7/f8
      的 CSV（`mf_dryrun_snapshot_20261231.csv`，18 列，按 code 对齐只取两列）。
    - ETF 两列来源：dryrun 说明文档 §三 的 5 只 ETF 实测 outer/inner。
    - 两列表头是 `outer_vol`、`inner_vol`，单位股（来源为手×100）；0 是 365 天里的真值
      保留；停牌行（is_suspended=1）两列一律为空串。

用法：
    ```
    python tools/backfill_outer_inner_20270102.py --day 20261231 --src-csv <个股来源.csv> \
        --etf-doc <dryrun 说明.md> --hub-root data/hub [--apply] [--json]
    ```
    不给 `--apply` 时只报告计划（干跑），不改任何文件。一次性迁移工具，不进流水线。

依据：`docs/需求/需求_20270102_外盘内盘历史回填.md` A-02、A-03、边界。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from stockgroup.data import contracts
from stockgroup.data.hubbuild import meta as hubmeta

# 仓库根（本文件位于 <repo>/tools/ 下）
REPO_ROOT: Path = Path(__file__).resolve().parents[1]

# 默认派生层根目录（本仓自产 data/hub）
DEFAULT_HUB_ROOT: Path = REPO_ROOT / "data" / "hub"

# 收盘快照子目录名（与 check.SNAPSHOT_SUBDIR_NAME 同口径）
HUB_SUBDIR: str = "收盘快照"

# 本次回填的交易日（八位紧凑日期）
BACKFILL_DAY: str = "20261231"

# 两个数据集的键与前缀（与 DATASET_SPECS 同口径）
SNAPSHOT_KEY: str = "snapshot"
ETF_KEY: str = "snapshot_etf"

# 追加的两列（真源在契约）
OUTER_INNER_COLUMNS: tuple[str, ...] = contracts.SNAPSHOT_OUTER_INNER_COLUMNS

# 停牌标志列名（前 16/18 列里的原列，非本次追加）
SUSPENDED_COLUMN: str = "is_suspended"

# 非停牌行 |outer+inner-vol| 允许的差，单位股（与 check.SNAPSHOT_OUTER_INNER_TOLERANCE_SHARES 同值）
TOLERANCE_SHARES: int = 100

# 回填份的 snapshot note 口径（写明「回填提前生效」与原 16 列注记，不丢原文口径）
NOTE_SNAPSHOT_BACKFILL: str = (
    "18 列（2026-12-31 回填份：提前按 2027-01-04 口径补 outer_vol、inner_vol 两列，"
    "前 16 列原样保留）；Wind 五列价格首发、缺列逐字段退腾讯；其余列恒腾讯原值；"
    "vol 为腾讯原始手数×100（股）；amount 万元；市值亿元；停牌判 last/vol 空或 0；"
    "outer_vol/inner_vol 取腾讯 qt.gtimg 同一次请求 f7=外盘/f8=内盘（手×100 转股），"
    "0 为真值保留、取不到（空或非数值）写空串、停牌行两列为空"
)

# 回填份的 snapshot_etf note 口径
NOTE_ETF_BACKFILL: str = (
    "5 只 ETF 按名单序（512480/515880/159915/510300/588000）；"
    "20 列（2026-12-31 回填份：提前按 2027-01-04 口径补末尾 outer_vol、inner_vol 两列，"
    "前 18 列原样保留）；vol 手×100；pct_chg 两位小数；"
    "outer_vol/inner_vol 取腾讯 qt.gtimg 同一次请求 f7=外盘/f8=内盘（手×100 转股），"
    "0 为真值保留、取不到（空或非数值）写空串、停牌行两列为空"
)

# 回填份两列的来源说明（写进 meta.source 末尾）
SOURCE_SUFFIX: dict[str, str] = {
    SNAPSHOT_KEY: (
        "；outer_vol/inner_vol 为 2026-12-31 回填（来源：腾讯 qt.gtimg 同日 f7/f8 的"
        " 2026-12-31 真实抓取，手×100 转股，前 16 列原样保留）"
    ),
    ETF_KEY: (
        "；outer_vol/inner_vol 为 2026-12-31 回填（来源：腾讯 qt.gtimg 2026-12-31"
        " f7/f8 实测，手×100 转股，前 18 列原样保留）"
    ),
}

# 回填份 checks 里两列的来源说明（写进 meta.checks.outer_inner_source）
OUTER_INNER_SOURCE_NOTE: str = (
    "2026-12-31 回填：腾讯 qt 同日 f7=外盘/f8=内盘（手×100），"
    "提前按 2027-01-04 口径补列（回填份）"
)

# ETF 来源文档 §三 的数值行形状：代码 + outer= + inner=（逗号为千分位）
_ETF_DOC_RE: re.Pattern[str] = re.compile(
    r"(?P<code>\d{6})(?:\s+vol=[\d,]+)?\s+outer=(?P<outer>[\d,]+)\s+inner=(?P<inner>[\d,]+)"
)


@dataclass
class BackfillResult:
    """一份数据集回填计划的执行结果（干跑与实跑共用）。"""

    # 数据集前缀（snapshot / snapshot_etf）
    prefix: str
    # 当日份 CSV 路径文本
    day_csv: str
    # 状态：planned / backfilled / already（已含两列）
    state: str
    # 数据行数（不含表头）
    rows: int = 0
    # 非停牌且两列有值的行数
    filled: int = 0
    # 停牌行（两列留空）行数
    suspended_empty: int = 0
    # 非停牌但来源没有该代码（两列留空）的代码列表
    missing_source: list[str] = field(default_factory=list)
    # 含真零（outer 或 inner 等于 0）的行数
    zero_rows: int = 0
    # 非停牌 |outer+inner-vol| > 100 股的行数
    bad_diff_rows: int = 0
    # 回填前当日份 md5
    md5_before: str = ""
    # 回填后当日份 md5
    md5_after: str = ""
    # 回填后字节数
    bytes_after: int = 0
    # 回填后列数
    columns: int = 0

    def as_dict(self) -> dict[str, object]:
        """转成可 JSON 序列化的报告字典。

        返回：报告要求的字段字典。
        副作用：无。
        """
        payload: dict[str, object] = {
            "prefix": self.prefix,
            "day_csv": self.day_csv,
            "state": self.state,
            "rows": self.rows,
            "filled": self.filled,
            "suspended_empty": self.suspended_empty,
            "missing_source_count": len(self.missing_source),
            "missing_source": list(self.missing_source),
            "zero_rows": self.zero_rows,
            "bad_diff_rows": self.bad_diff_rows,
            "md5_before": self.md5_before,
            "md5_after": self.md5_after,
            "bytes_after": self.bytes_after,
            "columns": self.columns,
        }
        return payload


def _md5_of(data: bytes) -> str:
    """算字节串 md5。

    参数：data: 文件字节。
    返回：32 位十六进制 md5。
    异常：无。
    副作用：无。
    """
    return hashlib.md5(data).hexdigest()


def _normalize_share(raw_text: str) -> str:
    """把来源里的股数值归一成十进制整数字符串。

    功能：来源 CSV 的数值带 `.0` 结尾（如 `62196600.0`），转账后须写成 `62196600`；
    空串保持空（取不到不是 0）。非整数值或非数值直接报错，不静默取整。

    参数：raw_text: 来源单元格文本。
    返回：整数字符串或空串。
    异常：ValueError: 非数值或带小数。
    副作用：无。
    """
    text = raw_text.strip()
    if text == "":
        return ""
    try:
        value = Decimal(text)
    except InvalidOperation as err:
        raise ValueError(f"来源不是数值：{raw_text!r}") from err
    if value != value.to_integral_value():
        raise ValueError(f"来源不是整数股：{raw_text!r}")
    return str(int(value))


def load_stock_source(path: Path) -> dict[str, tuple[str, str]]:
    """读个股外部来源 CSV，按 code 取 outer_vol/inner_vol 两列。

    功能：只取 `code`、`outer_vol`、`inner_vol` 三列（其余前 16 列一律不读，
    来源与本仓前 16 列的数值差因此不会混入）。两列空值时按空串保留。

    参数：path: 来源 CSV 路径。
    返回：code → (outer, inner) 的两列字段元组字典。
    异常：OSError: 文件读不了；ValueError: 缺列或数值非整数。
    副作用：只读文件。
    """
    rows: dict[str, tuple[str, str]] = {}
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        missing = [
            name for name in ("code", *OUTER_INNER_COLUMNS) if name not in header
        ]
        if missing:
            raise ValueError(f"{path.name} 来源缺列 {missing}")
        for raw in reader:
            code = (raw.get("code") or "").strip()
            if not code:
                continue
            rows[code] = (
                _normalize_share(raw.get("outer_vol") or ""),
                _normalize_share(raw.get("inner_vol") or ""),
            )
    return rows


def load_etf_source(doc_path: Path) -> dict[str, tuple[str, str]]:
    """从 dryrun 说明文档 §三 提取 5 只 ETF 的 outer/inner。

    功能：用正则抓「代码 + outer= + inner=」行（带 vol= 前缀的也认），
    去千分位后转整数字符串；文档本身是来源，不做任何估算。

    参数：doc_path: 说明文档路径（Markdown 文本）。
    返回：ETF 代码 → (outer, inner) 字典。
    异常：OSError: 读不了；ValueError: 一只都没抓到。
    副作用：只读文件。
    """
    text = doc_path.read_text(encoding="utf-8")
    picked: dict[str, tuple[str, str]] = {}
    for matched in _ETF_DOC_RE.finditer(text):
        code = matched.group("code")
        outer = _normalize_share(matched.group("outer").replace(",", ""))
        inner = _normalize_share(matched.group("inner").replace(",", ""))
        picked[code] = (outer, inner)
    if not picked:
        raise ValueError(f"{doc_path.name} 里没找到任何 ETF 的 outer=/inner= 数值行")
    return picked


def _columns_for(prefix: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """给出某前缀的旧列契约与回填后的新列契约。

    参数：prefix: snapshot / snapshot_etf。
    返回：(旧列契约, 旧列 + 两新列)。
    异常：ValueError: 未知前缀。
    副作用：无。
    """
    if prefix == SNAPSHOT_KEY:
        old = contracts.SNAPSHOT_COLUMNS
    elif prefix == ETF_KEY:
        old = contracts.SNAPSHOT_ETF_COLUMNS
    else:
        raise ValueError(f"未知前缀 {prefix!r}")
    return old, old + OUTER_INNER_COLUMNS


def _append_rows(
    raw: bytes,
    prefix: str,
    source_map: dict[str, tuple[str, str]],
) -> tuple[bytes, BackfillResult]:
    """在当日份 CSV 的每一行尾部追加两列，返回新字节与统计。

    功能：逐行按逗号切分核对列数后仅 **尾部追加** ``,outer,inner``，前 N 列
    的字节原样保留（不重排、不重序列化，故逐字节一致）。停牌行两列写空；
    非停牌但来源无该代码也写空并记入 missing_source；0 保留真值。

    参数：raw: 旧当日份原始字节；prefix: 数据集前缀；source_map: code→(outer,inner)。
    返回：(新字节, 含统计的 BackfillResult 骨架)。
    异常：ValueError: 表头与旧列契约不符、行字段数不符、或含引号。
    副作用：无。
    """
    old_columns, new_columns = _columns_for(prefix)
    if b"\r" in raw:
        raise ValueError("旧当日份含 CR 行尾，拒绝改写")
    text = raw.decode("utf-8")
    lines = text.split("\n")
    if not lines or lines[0] != ",".join(old_columns):
        raise ValueError(f"表头与旧列契约不符：{lines[0] if lines else ''}")
    trailing = lines[-1] == ""
    data_lines = lines[1:-1] if trailing else lines[1:]
    result = BackfillResult(prefix=prefix, day_csv="", state="planned")
    suspended_index = old_columns.index(SUSPENDED_COLUMN)
    vol_index = old_columns.index("vol")
    appended: list[str] = [",".join(new_columns)]
    stats_rows = 0
    for line in data_lines:
        if '"' in line:
            raise ValueError("旧当日份含引号，拒绝按逗号直接追加")
        fields = line.split(",")
        if len(fields) != len(old_columns):
            raise ValueError(f"旧当日份字段数不符：{len(fields)} ≠ {len(old_columns)}")
        code = fields[0]
        if fields[suspended_index] == "1":
            outer, inner = "", ""
            result.suspended_empty += 1
        else:
            outer, inner = source_map.get(code, ("", ""))
            if outer == "" or inner == "":
                result.missing_source.append(code)
            else:
                result.filled += 1
                if outer == "0" or inner == "0":
                    result.zero_rows += 1
                diff = abs(int(outer) + int(inner) - int(fields[vol_index] or "0"))
                if diff > TOLERANCE_SHARES:
                    result.bad_diff_rows += 1
        appended.append(line + "," + outer + "," + inner)
        stats_rows += 1
    result.rows = stats_rows
    result.columns = len(new_columns)
    body = "\n".join(appended) + ("\n" if trailing else "")
    return body.encode("utf-8"), result


def _write_backfilled(
    hub_root: Path,
    day: date,
    prefix: str,
    payload: bytes,
    result: BackfillResult,
) -> None:
    """写回当日份、latest 与两份 meta（保持原 noBOM / LF）。

    功能：先写当日 CSV → 按字节复制 latest CSV → 组 meta（保留原 checks 只更新
    md5/bytes/columns 并补 outer_inner 三键）→ 写当日 meta → 复制 latest meta。
    generated_at 在 CSV 之后取，保证不早于 CSV mtime。

    参数：hub_root: 派生层根；day: 回填日；prefix: 前缀；payload: 新 CSV 字节；
    result: 已含统计的结果对象（就地补 md5/bytes 字段）。
    异常：OSError: 写盘失败；ContractError: meta 不可解析。
    副作用：覆盖 4 个文件。
    """
    directory = hub_root / HUB_SUBDIR
    compact = day.strftime("%Y%m%d")
    day_csv = directory / f"{prefix}_{compact}.csv"
    latest_csv = directory / f"{prefix}_latest.csv"
    day_meta = directory / f"{prefix}_{compact}.meta.json"
    latest_meta = directory / f"{prefix}_latest.meta.json"
    day_csv.write_bytes(payload)
    shutil.copyfile(day_csv, latest_csv)
    existing = json.loads(day_meta.read_text(encoding="utf-8"))
    checks = dict(existing.get("checks") or {})
    checks["md5"] = _md5_of(payload)
    checks["bytes"] = len(payload)
    checks["rows"] = result.rows
    if prefix == ETF_KEY:
        checks["cols"] = result.columns
    checks["outer_inner_cols"] = list(OUTER_INNER_COLUMNS)
    checks["outer_inner_source"] = OUTER_INNER_SOURCE_NOTE
    checks["outer_inner_empty"] = len(result.missing_source)
    meta_payload = hubmeta.build_dataset_meta(
        day=day,
        rows=result.rows,
        source=str(existing.get("source") or "") + SOURCE_SUFFIX[prefix],
        gaps=existing.get("gaps") if isinstance(existing.get("gaps"), int) else 0,
        checks=checks,
        columns=list(_columns_for(prefix)[1]),
        dataset=str(existing.get("dataset") or prefix),
        note=NOTE_SNAPSHOT_BACKFILL if prefix == SNAPSHOT_KEY else NOTE_ETF_BACKFILL,
    )
    hubmeta.write_json(day_meta, meta_payload)
    shutil.copyfile(day_meta, latest_meta)
    result.md5_after = checks["md5"]
    result.bytes_after = len(payload)


def backfill_dataset(
    hub_root: Path,
    day: date,
    prefix: str,
    source_map: dict[str, tuple[str, str]],
    *,
    apply: bool,
) -> BackfillResult:
    """对一个数据集的当日份做回填计划或执行。

    功能：读当日份；已有两列则返回 already（幂等）；否则算追加后的字节与统计，
    apply 时写回四件套（当日 CSV、latest CSV、两份 meta），否则只报告。

    参数：hub_root: 派生层根；day: 回填日；prefix: 前缀；source_map: 两列来源；
    apply: True 才写盘。
    返回：BackfillResult（state = planned / backfilled / already）。
    异常：ValueError: 旧份不合契约；OSError: 读写失败。
    副作用：apply 时覆盖当日份、latest 与两份 meta；否则只读。
    """
    directory = hub_root / HUB_SUBDIR
    compact = day.strftime("%Y%m%d")
    day_csv = directory / f"{prefix}_{compact}.csv"
    raw = day_csv.read_bytes()
    result = BackfillResult(
        prefix=prefix,
        day_csv=str(day_csv),
        state="already",
        md5_before=_md5_of(raw),
        md5_after=_md5_of(raw),
        bytes_after=len(raw),
    )
    header = raw.decode("utf-8").split("\n", 1)[0]
    if all(column in header.split(",") for column in OUTER_INNER_COLUMNS):
        return result
    payload, result = _append_rows(raw, prefix, source_map)
    result.day_csv = str(day_csv)
    result.md5_before = _md5_of(raw)
    if apply:
        _write_backfilled(hub_root, day, prefix, payload, result)
        result.state = "backfilled"
    else:
        result.md5_after = _md5_of(payload)
        result.bytes_after = len(payload)
    return result


def run(args: argparse.Namespace) -> list[BackfillResult]:
    """按命令行参数跑完两个数据集的回填（或干跑）。

    参数：args: 含 day/hub_root/src_csv/etf_doc/apply 的命名空间。
    返回：两个结果对象的列表（snapshot 在前）。
    异常：ValueError/OSError: 来源或旧份不合契约。
    副作用：apply 时写 8 个文件（两数据集各 4 个）。
    """
    day = date(int(args.day[0:4]), int(args.day[4:6]), int(args.day[6:8]))  # 回填交易日
    stock_map = load_stock_source(Path(args.src_csv))
    etf_map = load_etf_source(Path(args.etf_doc))
    hub_root = Path(args.hub_root)
    results = [
        backfill_dataset(
            hub_root, day, SNAPSHOT_KEY, stock_map, apply=bool(args.apply)
        ),
        backfill_dataset(hub_root, day, ETF_KEY, etf_map, apply=bool(args.apply)),
    ]
    return results


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """解析命令行参数。

    参数：argv: 参数列表（None 用 sys.argv）。
    返回：Namespace。
    异常：无（argparse 自行报错退出）。
    副作用：无。
    """
    parser = argparse.ArgumentParser(
        description="W331：2026-12-31 收盘快照外盘/内盘两列一次性回填（干跑默认）"
    )
    parser.add_argument("--day", default=BACKFILL_DAY, help="回填日（八位日期）")
    parser.add_argument("--hub-root", default=str(DEFAULT_HUB_ROOT), help="派生层根")
    parser.add_argument("--src-csv", required=True, help="个股两列来源 CSV")
    parser.add_argument("--etf-doc", required=True, help="ETF 两列来源说明文档")
    parser.add_argument("--apply", action="store_true", help="实跑；不给则只报告")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    参数：argv: 参数列表（None 用 sys.argv）。
    返回：退出码 0。
    异常：ValueError/OSError: 来源或旧份不合契约（由调用方打印堆栈）。
    副作用：见 run。
    """
    args = _parse_args(argv)
    results = run(args)
    payload = [result.as_dict() for result in results]
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for item in payload:
            print(
                f"[backfill] {item['prefix']} state={item['state']} rows={item['rows']} "
                f"filled={item['filled']} suspended={item['suspended_empty']} "
                f"zero={item['zero_rows']} bad_diff={item['bad_diff_rows']} "
                f"missing_source={item['missing_source_count']} "
                f"cols={item['columns']} md5={item['md5_before']}→{item['md5_after']}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())

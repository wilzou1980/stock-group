"""一次性回补 2026-11-02~2026-12-31 派生层缺口（#W322）。

功能：
    四件事，按需分阶段执行（--stage）：

    - events：lhb / block 在 11 个指定交易日回源东财 datacenter（复用
      `events_a.load_lhb` / `load_block`），落当日份 CSV + meta；
    - pct：pct_local 在 17 个指定交易日按本地 PE 库离线重建分位（复用
      `pct_local_a.load_pct_local` 的 history 路径离线分支，库内已有当日行时
      零 HTTPS、零写库），落当日份 CSV + meta；
    - carry：从只读的 BOT data_hub 搬 13 个日份（audit/bank/connect/policy），
      CSV 转 LF 并保留 BOM，meta 按本仓字段改写并原文保留口径标注；
    - archive：把 3 个只有表头的空壳（CSV 与对应 meta）移到归档目录。

    **只写当日份 CSV + meta**（`<hub>/<子目录>/<前缀>_<YYYYMMDD>.csv` 与
    `.meta.json`）；不触碰 `*_latest.csv` / `*_latest.meta.json` /
    `bom_manifest.json`，不写 `data/collect`，不写 `data/stockgroup.db`。

参数：见 `main` 的 argparse 参数。
返回：无（打印每个日份的结果行）。
异常：`OSError` / `DataMissingError` / `ContractError`（上游失败直接抛，不吞）。
副作用：写 `data/hub` 下当日份文件；archive 阶段移动 3 个空壳；不新增运行时依赖。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import time
from datetime import date
from pathlib import Path
from typing import cast

from stockgroup.data.hubbuild import meta as hubmeta
from stockgroup.data.hubbuild import writer
from stockgroup.data.hubbuild.sources import events_a, pct_local_a

# 项目根（tools/ 的上一级）
REPO_ROOT: Path = Path(__file__).resolve().parents[1]

# lhb / block 待补交易日（需求单 §一.1）
EVENT_DAYS: tuple[str, ...] = (
    "2026-11-02",
    "2026-11-03",
    "2026-11-04",
    "2026-11-05",
    "2026-12-02",
    "2026-12-03",
    "2026-12-04",
    "2026-12-07",
    "2026-12-08",
    "2026-12-09",
    "2026-12-10",
)

# pct_local 待补交易日（需求单 §一.2）
PCT_DAYS: tuple[str, ...] = (
    "2026-11-02",
    "2026-11-03",
    "2026-11-04",
    "2026-11-05",
    "2026-11-06",
    "2026-11-09",
    "2026-11-10",
    "2026-11-11",
    "2026-11-12",
    "2026-11-13",
    "2026-11-16",
    "2026-11-17",
    "2026-11-18",
    "2026-11-19",
    "2026-11-20",
    "2026-12-02",
    "2026-12-03",
)

# BOT data_hub 只读源目录与 13 个待搬日份（数据集键, 交易日, 子目录）
BOT_HUB: Path = Path(r"D:\AI文档\BOT\groups\股票投资组\data_hub")
BOT_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("audit", "20261229", "事件"),
    ("audit", "20261230", "事件"),
    ("audit", "20261231", "事件"),
    ("bank", "20261229", "事件"),
    ("bank", "20261230", "事件"),
    ("bank", "20261231", "事件"),
    ("connect", "20261229", "事件"),
    ("connect", "20261230", "事件"),
    ("connect", "20261231", "事件"),
    ("policy", "20261228", "政策"),
    ("policy", "20261229", "政策"),
    ("policy", "20261230", "政策"),
    ("policy", "20261231", "政策"),
)

# 3 个只有表头的空壳（相对 hub 根的路径）
EMPTY_SHELLS: tuple[str, ...] = (
    "估值/pct_watchlist_20261231.csv",
    "政策/policy_20261124.csv",
    "政策/policy_20261214.csv",
)

# BOT meta 里原样保留的额外键（口径标注，不删不改）
PRESERVED_KEYS: tuple[str, ...] = (
    "window",
    "window_type",
    "columns",
)


def _parse_day(text: str) -> date:
    """把 `YYYY-MM-DD` 文本转 `date`。"""
    return date.fromisoformat(text)


def write_day_dataset(
    out_root: Path,
    day: date,
    *,
    key: str,
    prefix: str,
    subdir: str,
    columns: tuple[str, ...],
    rows: list[dict[str, str]],
    source: str,
    checks: dict[str, object],
    gaps: int,
    note: str | None = None,
) -> dict[str, object]:
    """只写当日份 CSV + 当日份 meta（不写 latest、不动 bom_manifest）。

    功能：
        比 `writer.write_dataset` 少掉 latest 复制与 BOM 登记两步——回补的是历史
        日份，latest 必须仍指向最新交易日。checks 补齐 `md5`/`bytes`/`rows`
        三键，meta 走 `hubmeta.build_dataset_meta` + `hubmeta.write_json`。

    参数：
        out_root: 派生层输出根（`data/hub`）。
        day: 目标交易日。
        key: 数据集键（meta 的 `dataset`）。
        prefix: 文件名前缀（也是 DATASET_BOM 的键）。
        subdir: 输出根下的子目录。
        columns: 列契约。
        rows: 行字典列表。
        source: 来源说明长串。
        checks: 源侧计数字典（不含 md5/bytes/rows）。
        gaps: 缺口条数。
        note: 口径注记。

    返回：
        含 day_csv/day_meta/md5/bytes/rows 的结果字典。

    异常：
        `ContractError`: 前缀不在 DATASET_BOM 约定表（由 `writer._bom_tag` 抛）。
    """
    bom = writer.DATASET_BOM[prefix]
    payload = writer.csv_bytes(columns, rows, bom)
    digest = hashlib.md5(payload).hexdigest()
    directory = out_root / subdir
    directory.mkdir(parents=True, exist_ok=True)
    compact = day.strftime("%Y%m%d")
    day_csv = directory / f"{prefix}_{compact}.csv"
    day_csv.write_bytes(payload)
    full_checks: dict[str, object] = {
        "md5": digest,
        "bytes": len(payload),
        "rows": len(rows),
    }
    full_checks.update(checks)
    meta_payload = hubmeta.build_dataset_meta(
        day=day,
        rows=len(rows),
        source=source,
        gaps=gaps,
        checks=full_checks,
        columns=columns,
        dataset=key,
        note=note,
    )
    day_meta = directory / f"{prefix}_{compact}.meta.json"
    hubmeta.write_json(day_meta, meta_payload)
    return {
        "day_csv": day_csv,
        "day_meta": day_meta,
        "md5": digest,
        "bytes": len(payload),
        "rows": len(rows),
    }


def backfill_events(hub_root: Path, days: tuple[str, ...] = EVENT_DAYS) -> list[str]:
    """补 lhb / block 的当日份（每个交易日两份）。

    参数：
        hub_root: 派生层输出根。
        days: 待补交易日文本列表。

    返回：
        逐日份的结果行（供打印与回执）。

    异常：
        `OSError`: 东财请求失败。
    """
    lines: list[str] = []
    for text in days:
        day = _parse_day(text)
        for key, loader, columns, source, note in (
            (
                "lhb",
                events_a.load_lhb,
                events_a.LHB_OUT_COLUMNS,
                events_a.LHB_SOURCE,
                events_a.EVENTS_NOTE,
            ),
            (
                "block",
                events_a.load_block,
                events_a.BLOCK_OUT_COLUMNS,
                events_a.BLOCK_SOURCE,
                events_a.EVENTS_NOTE,
            ),
        ):
            start = time.monotonic()
            rows, checks, gaps = loader(day)
            checks = dict(checks)
            checks["elapsed_s"] = round(time.monotonic() - start, 3)
            got = write_day_dataset(
                hub_root,
                day,
                key=key,
                prefix=key,
                subdir="事件",
                columns=columns,
                rows=rows,
                source=source,
                checks=checks,
                gaps=len(gaps),
                note=note,
            )
            lines.append(
                f"{key} {text} rows={got['rows']} bytes={got['bytes']} md5={got['md5']}"
            )
            print(lines[-1], flush=True)
    return lines


def backfill_pct_local(
    hub_root: Path,
    src_root: Path,
    days: tuple[str, ...] = PCT_DAYS,
) -> list[str]:
    """补 pct_local 的当日份（离线分支：库内已有当日行时零 HTTPS、零写库）。

    参数：
        hub_root: 派生层输出根。
        src_root: 行情层输入根（需含 universe.csv 与 quotes_latest.csv；
            由调用方在 `data/tmp` 下造临时 src，不写 `data/collect`）。
        days: 待补交易日文本列表。

    返回：
        逐日份的结果行。

    异常：
        `DataMissingError` / `OSError` / `ContractError`（由加载器抛）。
    """
    lines: list[str] = []
    for text in days:
        day = _parse_day(text)
        start = time.monotonic()
        rows, checks, gaps = pct_local_a.load_pct_local(src_root, day)
        checks = dict(checks)
        checks["elapsed_s"] = round(time.monotonic() - start, 3)
        got = write_day_dataset(
            hub_root,
            day,
            key="pct_local",
            prefix="pct_local",
            subdir="估值",
            columns=pct_local_a.PCT_LOCAL_OUT_COLUMNS,
            rows=rows,
            source=pct_local_a.PCT_LOCAL_SOURCE,
            checks=checks,
            gaps=len(gaps),
            note=pct_local_a.PCT_LOCAL_NOTE,
        )
        lines.append(
            f"pct_local {text} rows={got['rows']} offline={checks.get('offline')} "
            f"requests={checks.get('requests')} missing_day={checks.get('missing_day')}"
        )
        print(lines[-1], flush=True)
    return lines


def carry_one(
    bot_root: Path,
    hub_root: Path,
    key: str,
    compact: str,
    subdir: str,
) -> str:
    """从 BOT 搬一个日份：CSV 转 LF 保留 BOM，meta 按本仓字段改写。

    功能：
        读 BOT 的 `<subdir>/<key>_<compact>.csv` 与同名 `.meta.json`：
        - CSV：把 `\r\n` 换成 `\n`（保留 UTF-8 BOM 原样），字节校验 BOM
          是否符合 `writer.DATASET_BOM`，不符直接抛 `OSError`（不静默改）；
        - meta：`cols` 用整数（列数），补 `dataset` / `as_of` / `rows` /
          `source` / `checks` / `gaps` / `generated_at`；BOT 原有的
          `carried_forward`/`report_period`/`note`/`window`/`window_type`/
          `columns` 等键与 checks 内文字原样保留；`rows` 按 CSV 实际行数写
          （与 BOT meta 不一致即抛 `OSError`，不替它改数）。

    参数：
        bot_root: BOT data_hub 根（只读）。
        hub_root: 本仓派生层输出根。
        key: 数据集键（audit/bank/connect/policy）。
        compact: `YYYYMMDD`。
        subdir: 子目录（事件 / 政策）。

    返回：
        结果行文本。

    异常：
        `OSError`: 源文件缺失、BOM 不符、行数与 meta 不一致。
    """
    src_csv = bot_root / subdir / f"{key}_{compact}.csv"
    src_meta = bot_root / subdir / f"{key}_{compact}.meta.json"
    if not src_csv.is_file() or not src_meta.is_file():
        raise OSError(f"BOT 源缺文件：{src_csv} / {src_meta}")
    raw = src_csv.read_bytes()
    want_bom = writer.DATASET_BOM[key] == "BOM"
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    if has_bom != want_bom:
        raise OSError(f"{src_csv} BOM={has_bom} 与 DATASET_BOM[{key}]={want_bom} 不符")
    body = raw[3:] if has_bom else raw
    converted = body.replace(b"\r\n", b"\n")
    if b"\r" in converted:
        raise OSError(f"{src_csv} 去 CRLF 后仍含 CR，拒绝搬运")
    payload = (b"\xef\xbb\xbf" if has_bom else b"") + converted
    data_lines = [line for line in converted.split(b"\n") if line]
    header = data_lines[0].decode("utf-8-sig").split(",")
    rows = len(data_lines) - 1

    meta_obj = json.loads(src_meta.read_text(encoding="utf-8-sig"))
    if not isinstance(meta_obj, dict):
        raise OSError(f"{src_meta} 不是 JSON 对象")
    old_rows = meta_obj.get("rows")
    if old_rows != rows:
        raise OSError(f"{src_meta} rows={old_rows} 与 CSV 实际 {rows} 行不一致")
    checks_raw = meta_obj.get("checks")
    checks = dict(checks_raw) if isinstance(checks_raw, dict) else {}
    # 搬运留痕：写入本仓 meta.checks（不新增顶层键，BOT 原有口径标注一字不改）
    checks["carried_from_bot"] = True
    checks["source_meta"] = f"BOT {subdir}/{key}_{compact}.meta.json"
    checks["md5"] = hashlib.md5(payload).hexdigest()
    checks["bytes"] = len(payload)
    new_meta: dict[str, object] = {}
    new_meta["dataset"] = meta_obj.get("dataset", key)
    new_meta["as_of"] = meta_obj.get("as_of")
    new_meta["rows"] = rows
    new_meta["cols"] = len(header)
    new_meta["source"] = meta_obj.get("source", "")
    for extra in PRESERVED_KEYS:
        if extra in meta_obj:
            new_meta[extra] = meta_obj[extra]
    new_meta["checks"] = checks
    new_meta["gaps"] = meta_obj.get("gaps", 0)
    new_meta["generated_at"] = meta_obj.get("generated_at")
    directory = hub_root / subdir
    directory.mkdir(parents=True, exist_ok=True)
    day_csv = directory / f"{key}_{compact}.csv"
    day_meta = directory / f"{key}_{compact}.meta.json"
    day_csv.write_bytes(payload)
    hubmeta.write_json(day_meta, new_meta)
    return (
        f"{key} {compact} rows={rows} bytes={len(payload)} cr={payload.count(0x0D)} "
        f"cols={len(header)} md5={checks['md5']}"
    )


def carry_all(
    bot_root: Path = BOT_HUB,
    hub_root: Path = REPO_ROOT / "data" / "hub",
) -> list[str]:
    """搬 13 个日份。

    参数：bot_root（只读源）、hub_root（本仓输出根）。
    返回：逐日份的结果行。
    """
    lines: list[str] = []
    for key, compact, subdir in BOT_ITEMS:
        line = carry_one(bot_root, hub_root, key, compact, subdir)
        lines.append(line)
        print(line, flush=True)
    return lines


def archive_empty_shells(
    hub_root: Path,
    archive_dir: Path,
) -> list[str]:
    """把 3 个空壳及其 meta 移到归档目录（同字节数）。

    参数：
        hub_root: 派生层输出根。
        archive_dir: 归档目录（`data/tmp/hub_empty_shells_20270101`）。

    返回：
        移动结果行。

    异常：
        `OSError`: 源文件缺失或目标已存在（不覆盖）。
    """
    lines: list[str] = []
    archive_dir.mkdir(parents=True, exist_ok=True)
    for rel in EMPTY_SHELLS:
        src = hub_root / rel
        if not src.is_file():
            raise OSError(f"空壳缺失：{src}")
        size = src.stat().st_size
        sub_target = archive_dir / src.parent.name
        sub_target.mkdir(parents=True, exist_ok=True)
        dst = sub_target / src.name
        if dst.exists():
            raise OSError(f"归档目标已存在：{dst}")
        shutil.move(str(src), str(dst))
        if dst.stat().st_size != size:
            raise OSError(f"归档后字节数不符：{dst}（{size} → {dst.stat().st_size}）")
        meta_src = src.with_name(f"{src.stem}.meta.json")
        if meta_src.is_file():
            meta_dst = sub_target / meta_src.name
            if meta_dst.exists():
                raise OSError(f"归档目标已存在：{meta_dst}")
            shutil.move(str(meta_src), str(meta_dst))
        lines.append(f"archived {rel} bytes={size}")
        print(lines[-1], flush=True)
    return lines


def _prepare_temp_src(tmp_src: Path, collect_root: Path) -> Path:
    """在 `data/tmp` 下造临时 src（只拷 universe.csv 与 quotes_latest.csv）。

    参数：
        tmp_src: 临时 src 目录。
        collect_root: `data/collect`（只读）。

    返回：
        临时 src 目录路径。

    异常：
        `OSError`: 源文件缺失。
    """
    tmp_src.mkdir(parents=True, exist_ok=True)
    for name in ("universe.csv", "quotes_latest.csv"):
        src = collect_root / name
        if not src.is_file():
            raise OSError(f"缺少 {src}")
        shutil.copyfile(src, tmp_src / name)
    return tmp_src


def main(argv: list[str] | None = None) -> int:
    """按阶段执行回补。

    参数：
        argv: 命令行参数（缺省取 sys.argv）。

    返回：
        0 成功。

    异常：见各阶段。
    """
    parser = argparse.ArgumentParser(description="回补 2026-11-02~12-31 派生层缺口")
    parser.add_argument(
        "--stage",
        choices=("events", "pct", "carry", "archive", "all"),
        default="all",
        help="执行阶段",
    )
    parser.add_argument(
        "--hub",
        default=str(REPO_ROOT / "data" / "hub"),
        help="派生层输出根",
    )
    parser.add_argument(
        "--bot",
        default=str(BOT_HUB),
        help="BOT data_hub 只读源",
    )
    parser.add_argument(
        "--collect",
        default=str(REPO_ROOT / "data" / "collect"),
        help="行情层输入根（只读，临时 src 由它拷贝）",
    )
    parser.add_argument(
        "--tmp-src",
        default=str(REPO_ROOT / "data" / "tmp" / "w322_src"),
        help="临时 src 目录（只放 universe.csv + quotes_latest.csv）",
    )
    parser.add_argument(
        "--archive",
        default=str(REPO_ROOT / "data" / "tmp" / "hub_empty_shells_20270101"),
        help="空壳归档目录",
    )
    args = parser.parse_args(argv)
    hub_root = Path(args.hub)
    stages = (
        ("events", "pct", "carry", "archive") if args.stage == "all" else (args.stage,)
    )
    for stage in stages:
        if stage == "events":
            backfill_events(hub_root)
        elif stage == "pct":
            src = _prepare_temp_src(Path(args.tmp_src), Path(args.collect))
            backfill_pct_local(hub_root, src)
        elif stage == "carry":
            carry_all(Path(args.bot), hub_root)
        else:
            archive_empty_shells(hub_root, Path(args.archive))
    return 0


if __name__ == "__main__":
    # 强制 LF 输出，避免 Windows 重定向把回执类文本写成 CRLF
    stdout_text: io.TextIOWrapper = cast(io.TextIOWrapper, sys.stdout)
    stdout_text.reconfigure(newline="\n")
    raise SystemExit(main())

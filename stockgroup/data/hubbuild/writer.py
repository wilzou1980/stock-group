"""派生层落盘唯一出口：当日份 CSV、latest、两份 meta 与 bom_manifest。

功能：
    `build-hub` 的所有写盘动作集中在本模块，保证三件事：

    ①**命名与字节口径统一**：当日份 `<前缀>_<YYYYMMDD>.csv`、滚动
      `<前缀>_latest.csv`、`<前缀>_<YYYYMMDD>.meta.json`、`<前缀>_latest.meta.json`；
      行尾一律 LF；BOM 按 `DATASET_BOM` 固定表取值。
    ②**latest 逐字节相同**：当日份写出后按字节复制得到 `_latest.csv`，meta 同样
      按字节复制得到 `_latest.meta.json`（门禁 `_check_latest_bytes` 硬断言）。
    ③**`bom_manifest.json` 自动登记**：某前缀首次出现且 manifest 缺键则写入并
      在 checks 记 `registered_bom`；已登记而取值与表不一致则抛 `ContractError`
      （约定不可改）。manifest 按 `_note` + 键名升序写出，两次运行字节相同。

参数：无（模块只定义常量与函数）。
返回：无。
异常：见各函数。
副作用：写 `--out` 指向的目录。

依据：`docs/架构/派生层生产设计_20261223.md` §4.4、§4.5、§4.6。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from stockgroup.data.hubbuild import meta as hubmeta
from stockgroup.errors import ContractError

if TYPE_CHECKING:
    from collections.abc import Sequence

# 根下 BOM 约定清单文件名（与 check._check_bom_manifest 同口径）
BOM_MANIFEST_NAME: str = "bom_manifest.json"

# 新建 manifest 时写入的说明文本
BOM_MANIFEST_NOTE: str = (
    "BOM 约定（设计 §4.4）：实际取值 BOM / noBOM。门禁会校验每个数据集当日份与 "
    "_latest.csv 的 BOM 状态一致，并与其在本文件的登记值一致；新增数据集首次出现"
    "自动登记，之后改动即 FAIL。下游读取一律 encoding='utf-8-sig'。"
)

# 文件名前缀（= manifest 键）→ BOM 取值；与 BOT bom_manifest.json 实测一致
DATASET_BOM: dict[str, str] = {
    "universe": "noBOM",
    "可交易池": "noBOM",
    "price_index": "BOM",
    "snapshot": "noBOM",
    "snapshot_etf": "noBOM",
    "moneyflow": "BOM",
    "valuation": "BOM",
    "pct_local": "BOM",
    "pct_watchlist": "BOM",
    "f10": "noBOM",
    "indicators": "BOM",
    "lhb": "noBOM",
    "block": "noBOM",
    "audit": "BOM",
    "connect": "BOM",
    "bank": "BOM",
    "policy": "BOM",
}


@dataclass
class WrittenDataset:
    """一次数据集落盘的产物路径与指纹。

    功能：供 build 汇总与测试断言（文件在哪、字节指纹是多少、是否首次登记 BOM）。
    参数：见各字段。
    返回：无。
    异常：无。
    副作用：无。
    """

    key: str  # 数据集键（如 universe）
    day_csv: Path  # 当日份 CSV 路径
    latest_csv: Path  # 滚动 latest CSV 路径
    day_meta: Path  # 当日份 meta 路径
    latest_meta: Path  # 滚动 latest meta 路径
    md5: str  # 当日份 CSV 原始字节的 md5（含 BOM 与表头）
    bytes: int  # 当日份 CSV 字节数
    registered_bom: bool  # 本次是否在 bom_manifest.json 首次登记了该前缀


def _bom_tag(prefix: str) -> str:
    """取某数据集前缀的 BOM 约定取值。

    功能：
        查固定表 `DATASET_BOM`；缺键说明约定表未覆盖该数据集，直接抛
        `ContractError`，不默认成 noBOM（默认值会让门禁的 BOM 校验形同虚设）。

    参数：
        prefix: 文件名前缀，如 `universe`、`可交易池`。

    返回：
        `"BOM"` 或 `"noBOM"`。

    异常：
        `ContractError`: 前缀不在 BOM 约定表内。

    副作用：无。
    """
    tag = DATASET_BOM.get(prefix)
    if tag is None:
        raise ContractError(f"BOM 约定表 DATASET_BOM 未登记前缀 {prefix!r}")
    return tag


def csv_bytes(
    columns: Sequence[str],
    rows: Sequence[dict[str, str]],
    bom: str,
) -> bytes:
    """把行字典按列契约序列化成 CSV 字节串。

    功能：
        表头取 `columns`，每行按同序取值；`lingeterminator="\\n"` 固定 LF；
        `bom == "BOM"` 时用 `utf-8-sig`（写盘带 BOM），否则 `utf-8`。序列化结果
        只取决于入参与列序，两次调用字节相同（幂等判定的基础）。

    参数：
        columns: 列契约（表头与列序）。
        rows: 行字典列表，每个字典须含全部列。
        bom: BOM 取值，`"BOM"` 或 `"noBOM"`。

    返回：
        CSV 原始字节（含表头与 BOM，若有）。

    异常：
        KeyError: 某行缺列时抛出（由调用方保证行结构）。

    副作用：无（纯函数）。
    """
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(list(columns))
    for row in rows:
        writer.writerow([row[column] for column in columns])
    text = buffer.getvalue()
    encoding = "utf-8-sig" if bom == "BOM" else "utf-8"
    return text.encode(encoding)


def bom_manifest_path(out_root: Path) -> Path:
    """给出 `bom_manifest.json` 的路径。

    功能：拼 `<out_root>/bom_manifest.json`。
    参数：
        out_root: 派生层输出根目录。
    返回：
        manifest 文件路径。
    异常：无。
    副作用：无。
    """
    return out_root / BOM_MANIFEST_NAME


def read_bom_manifest(out_root: Path) -> dict[str, object]:
    """读 `bom_manifest.json`；不存在时返回只带 `_note` 的新对象。

    功能：
        文件不存在视为首次运行：返回 `{"_note": BOM_MANIFEST_NOTE}`。文件存在但
        不是 JSON 对象 → `ContractError`（不静默重建，避免把已登记的约定抹掉）。

    参数：
        out_root: 派生层输出根目录。

    返回：
        manifest 字典（`_note` + 前缀 → `BOM`/`noBOM`）。

    异常：
        `ContractError`: manifest 损坏或顶层不是对象。

    副作用：只读文件。
    """
    path = bom_manifest_path(out_root)
    if not path.is_file():
        return {"_note": BOM_MANIFEST_NOTE}
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ContractError(f"bom_manifest.json 不可解析：{path}（{exc}）") from exc
    if not isinstance(loaded, dict):
        raise ContractError(f"bom_manifest.json 顶层必须是 JSON 对象：{path}")
    return loaded


def write_bom_manifest(out_root: Path, manifest: dict[str, object]) -> None:
    """把 manifest 以稳定键序写回。

    功能：
        `_note` 放第一，其余键按名称升序排列，保证两次运行字节相同；值保持
        `"BOM"`/`"noBOM"` 原样。

    参数：
        out_root: 派生层输出根目录。
        manifest: 已在内存中的 manifest 字典。

    返回：无。

    异常：
        OSError: 写盘失败时抛出。

    副作用：
        覆盖写 `<out_root>/bom_manifest.json`。
    """
    ordered: dict[str, object] = {"_note": manifest.get("_note", BOM_MANIFEST_NOTE)}
    for key in sorted(str(name) for name in manifest if name != "_note"):
        ordered[key] = manifest[key]
    hubmeta.write_json(bom_manifest_path(out_root), ordered)


def ensure_bom_registered(out_root: Path, prefix: str) -> bool:
    """确保某前缀已在 manifest 登记，返回本次是否首次登记。

    功能：
        缺键 → 按 `DATASET_BOM` 写入并返回 True；已有键 → 与约定表比对，
        不一致抛 `ContractError`（已登记的 BOM 风格不许改），返回 False。

    参数：
        out_root: 派生层输出根目录。
        prefix: 文件名前缀，如 `price_index`。

    返回：
        `True` 表示本次新登记，`False` 表示此前已登记且一致。

    异常：
        `ContractError`: 前缀不在约定表，或已登记值与约定表不一致。

    副作用：
        首次登记时写回 `bom_manifest.json`。
    """
    tag = _bom_tag(prefix)
    manifest = read_bom_manifest(out_root)
    existing = manifest.get(prefix)
    if existing is not None:
        if existing != tag:
            raise ContractError(
                f"bom_manifest.json 中 {prefix} 已登记为 {existing!r}，与约定 {tag!r} 不一致"
            )
        return False
    manifest[prefix] = tag
    write_bom_manifest(out_root, manifest)
    return True


def write_dataset(
    out_root: Path,
    day: date,
    *,
    key: str,
    prefix: str,
    subdir: str,
    columns: Sequence[str],
    rows: Sequence[dict[str, str]],
    source: str,
    checks: dict[str, object],
    gaps: int,
    note: str | None = None,
) -> WrittenDataset:
    """写出一份数据集的当日份 CSV、latest 与两份 meta。

    功能：
        顺序固定：序列化 → 写当日份 CSV → 登记 BOM → 按字节复制出 latest CSV →
        组装并写当日 meta（`generated_at` 在 CSV 之后取，保证不早于 CSV mtime）→
        按字节复制出 latest meta。`checks` 由调用方给（含 `elapsed_s` 与源侧计数），
        本函数补齐 `md5`/`bytes`/`rows`，首次登记 BOM 时再加 `registered_bom: True`。

    参数：
        out_root: 派生层输出根目录。
        day: 目标交易日。
        key: 数据集键（写进 meta 的 `dataset`）。
        prefix: 文件名前缀（也是 bom_manifest 的键）。
        subdir: 输出根下的子目录名（如 `标的池`）。
        columns: 列契约（表头与列序）。
        rows: 行字典列表。
        source: 来源说明长串。
        checks: 校验与源侧计数字典（不含 md5/bytes/rows）。
        gaps: 本数据集缺口条数。
        note: 口径注记；None 不写。

    返回：
        `WrittenDataset`（路径与字节指纹）。

    异常：
        `ContractError`: 前缀未在 BOM 约定表，或 manifest 冲突。

    副作用：
        在 `out_root/subdir/` 下写 4 个文件，并可能更新 `bom_manifest.json`。
    """
    compact = day.strftime("%Y%m%d")
    bom = _bom_tag(prefix)
    payload = csv_bytes(columns, rows, bom)
    digest = hashlib.md5(payload).hexdigest()
    directory = out_root / subdir
    directory.mkdir(parents=True, exist_ok=True)
    day_csv = directory / f"{prefix}_{compact}.csv"
    latest_csv = directory / f"{prefix}_latest.csv"
    day_csv.write_bytes(payload)
    registered = ensure_bom_registered(out_root, prefix)
    shutil.copyfile(day_csv, latest_csv)
    full_checks: dict[str, object] = {
        "md5": digest,
        "bytes": len(payload),
        "rows": len(rows),
    }
    full_checks.update(checks)
    if registered:
        full_checks["registered_bom"] = True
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
    latest_meta = directory / f"{prefix}_latest.meta.json"
    hubmeta.write_json(day_meta, meta_payload)
    shutil.copyfile(day_meta, latest_meta)
    return WrittenDataset(
        key=key,
        day_csv=day_csv,
        latest_csv=latest_csv,
        day_meta=day_meta,
        latest_meta=latest_meta,
        md5=digest,
        bytes=len(payload),
        registered_bom=registered,
    )

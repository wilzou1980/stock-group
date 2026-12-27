"""meta 与 gaps 文件组装：派生层每份数据的自描述。

功能：
    按设计第四章把「一份 CSV 的自描述」与「当日缺口清单」组装成字典并落盘：

    - `build_dataset_meta`：组装 `META_REQUIRED_FIELDS` 五个必填字段
      （`as_of`/`generated_at`/`rows`/`source`/`gaps`）及可选 `dataset`/`columns`/
      `note`/`checks`；
    - `gaps_payload`：组装 `gaps_<YYYYMMDD>.json` 的根对象，`count` 现算
      `len(gaps)`，不许手写；
    - `write_json`：统一 utf-8、两空格缩进、LF 行尾落盘。

    `generated_at` 固定带 `+08:00` 偏移的 ISO 8601（本程序只在国内单机运行，
    不依赖系统时区设置，恒取 UTC+8）。

参数：无（模块只定义函数）。
返回：无。
异常：见各函数。
副作用：`write_json` 写文件；其余纯函数。

依据：`docs/架构/派生层生产设计_20261223.md` §四 第 1、3 条。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

# 本程序只在国内单机运行，generated_at 固定按东八区写出，不读系统时区
LOCAL_TZ: timezone = timezone(timedelta(hours=8))


def now_iso_local() -> str:
    """取当前本地时间，ISO 8601 带 `+08:00` 偏移。

    功能：
        返回 `YYYY-MM-DDTHH:MM:SS+08:00` 形态的时间文本，供 meta 的
        `generated_at`（设计 §4.1 要求本地真实时间带偏移）。秒级精度足以满足
        门禁「不早于 CSV mtime、不晚于当前时间 60s」的两条判定。

    参数：无。

    返回：
        带 `+08:00` 的 ISO 8601 时间字符串。

    异常：无。

    副作用：无。
    """
    return datetime.now(LOCAL_TZ).isoformat(timespec="seconds")


def build_dataset_meta(
    *,
    day: date,
    rows: int,
    source: str,
    gaps: int,
    checks: dict[str, object],
    columns: Sequence[str] | None = None,
    dataset: str | None = None,
    note: str | None = None,
    generated_at: str | None = None,
) -> dict[str, object]:
    """组装一份数据集的 meta 字典。

    功能：
        按设计 §4.1 写出必填五字段：`as_of`（带横线 `YYYY-MM-DD`）、
        `generated_at`（缺省取 `now_iso_local()`）、`rows`（不含表头的数据行数）、
        `source`（来源长串）、`gaps`（本数据集缺口条数，int）；可选字段
        `dataset`/`columns`/`note`/`checks` 仅在给出时写入。

    参数：
        day: 目标交易日（`date`）。
        rows: 数据行数（不含表头）。
        source: 来源说明长串。
        gaps: 本数据集缺口条数。
        checks: 校验与源侧计数字典（含 md5/bytes/rows/elapsed_s 等）。
        columns: 列契约（按落盘列序）；为 None 时不写该键。
        dataset: 数据集键；为 None 时不写该键。
        note: 口径注记；为 None 时不写该键。
        generated_at: 指定生成时间文本（测试用）；缺省取当前本地时间。

    返回：
        可直接 `write_json` 落盘的字典。

    异常：无。

    副作用：无（纯函数）。
    """
    payload: dict[str, object] = {}
    if dataset is not None:
        payload["dataset"] = dataset
    payload["as_of"] = day.isoformat()
    payload["rows"] = rows
    payload["source"] = source
    if columns is not None:
        payload["columns"] = list(columns)
    if note is not None:
        payload["note"] = note
    payload["checks"] = checks
    payload["gaps"] = gaps
    payload["generated_at"] = (
        generated_at if generated_at is not None else now_iso_local()
    )
    return payload


def gaps_payload(day: date, gaps: Sequence[dict[str, str]]) -> dict[str, object]:
    """组装 `gaps_<YYYYMMDD>.json` 的根对象。

    功能：
        按设计 §4.3 写对象形：`{"as_of": "YYYY-MM-DD", "count": <int>, "gaps": [...]}`，
        其中 `count` 恒为 `len(gaps)`（门禁会核 `count == len(gaps)`，不许手写）。

    参数：
        day: 目标交易日。
        gaps: 缺口记录列表，每条含 `code`/`field`/`error` 三键。

    返回：
        gaps 文件的根对象。

    异常：无。

    副作用：无（纯函数）。
    """
    return {
        "as_of": day.isoformat(),
        "count": len(gaps),
        "gaps": [dict(item) for item in gaps],
    }


def write_json(path: Path, payload: object) -> None:
    """把 JSON 对象以统一格式落盘。

    功能：
        固定 `utf-8`（不写 BOM）、两空格缩进、不转义中文、LF 行尾，末尾补一个换行。
        幂等：同一对象两次写出字节完全相同（键序按字典插入序，调用方保证稳定）。

    参数：
        path: 目标文件路径；父目录需已存在（writer 负责建目录）。
        payload: 可 JSON 序列化的对象。

    返回：无。

    异常：
        OSError: 写盘失败时抛出。

    副作用：
        覆盖写 `path`。
    """
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")

"""名单请求文件只读解析（`pct_watchlist` 与 `audit` 共用）。

功能：按 `csv-contracts.md` §3.6.4 读 `<输出根>/名单请求/pct_watchlist_<YYYYMMDD>.txt`
（UTF-8-BOM，兼容无 BOM）：一行一个 6 位数字代码，空行忽略，非法行忽略并计数；
按出现顺序去重保留首现；去重后超过 `config.PCT_WATCHLIST_CAP`（40）保留前 40 只。
程序只读该文件：绝不写、绝不生成名单，也不跨日回退到别的日期。

参数：无（模块只定义函数与数据类）。
返回：无。
异常：文件读取失败抛 `OSError`（由调用方折算）。
副作用：只读一个文本文件。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stockgroup import config

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

# 名单请求文件所在子目录（相对 build-hub 输出根）
REQUEST_SUBDIR: str = "名单请求"

# 名单请求文件名前缀（两个数据集共用同一份名单）
REQUEST_PREFIX: str = "pct_watchlist"

# 名单请求文件在仓库内的相对路径前缀（写进 meta.checks.list_request_file）
REQUEST_REL_PREFIX: str = "data/hub/名单请求"

# 合法行：恰好 6 位数字
_CODE_PATTERN = re.compile(r"^\d{6}$")


@dataclass(frozen=True)
class WatchlistRequest:
    """名单请求文件的解析结果。

    功能：把「读到什么、省了什么」一次性带给调用方，两个数据集共用。
    参数：见各字段注释。
    返回：无。
    异常：无。
    副作用：无。
    """

    codes: tuple[str, ...]  # 去重截断后的代码（保持文件出现顺序）
    exists: bool  # 名单请求文件是否存在
    invalid_lines: int  # 被忽略的非法行数（非 6 位纯数字）
    duplicates: int  # 被去重掉的重复条数
    truncated: int  # 超硬上限被截断掉的只数
    raw: int  # 去重后、截断前的合法代码只数
    file_rel: str | None  # 名单请求文件相对路径（缺失时 None）
    file_name: str  # 名单请求文件名（缺失时仍给出期望文件名）


def request_file_name(day: date) -> str:
    """返回某日的名单请求文件名。

    功能：文件名固定为 `pct_watchlist_<YYYYMMDD>.txt`，两个数据集共用。
    参数：
        day: 目标交易日。
    返回：
        文件名（不含目录）。
    异常：无。
    副作用：无。
    """
    return f"{REQUEST_PREFIX}_{day:%Y%m%d}.txt"


def request_path(out_root: Path, day: date) -> Path:
    """返回某日名单请求文件的完整路径。

    功能：固定取 `<build-hub 输出根>/名单请求/` 下的当日文件，不从 `--src` 读。
    参数：
        out_root: build-hub 输出根。
        day: 目标交易日。
    返回：
        名单请求文件路径。
    异常：无。
    副作用：无。
    """
    return out_root / REQUEST_SUBDIR / request_file_name(day)


def read_request(out_root: Path, day: date) -> WatchlistRequest:
    """只读解析某日的名单请求文件。

    功能：文件缺失时返回空名单并置 `exists=False`（不报错、不编名单）；
        逐行 strip 后空行忽略、非 6 位纯数字的行计 `invalid_lines`、
        重复代码计 `duplicates` 并保留首现；去重超过硬上限 40 只时保留
        文件序前 40 只，其余计 `truncated`。

    参数：
        out_root: build-hub 输出根。
        day: 目标交易日。

    返回：
        `WatchlistRequest`。

    异常：
        `OSError`: 文件存在但读不了（由调用方折算）。

    副作用：只读一个文本文件。
    """
    name = request_file_name(day)
    path = out_root / REQUEST_SUBDIR / name
    relative = f"{REQUEST_REL_PREFIX}/{name}"
    if not path.is_file():
        return WatchlistRequest(
            codes=(),
            exists=False,
            invalid_lines=0,
            duplicates=0,
            truncated=0,
            raw=0,
            file_rel=None,
            file_name=name,
        )
    text = path.read_text(encoding="utf-8-sig")
    seen: set[str] = set()
    ordered: list[str] = []
    invalid = 0
    duplicates = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if not _CODE_PATTERN.match(line):
            invalid += 1
            continue
        if line in seen:
            duplicates += 1
            continue
        seen.add(line)
        ordered.append(line)
    cap = config.PCT_WATCHLIST_CAP
    truncated = max(len(ordered) - cap, 0)
    return WatchlistRequest(
        codes=tuple(ordered[:cap]),
        exists=True,
        invalid_lines=invalid,
        duplicates=duplicates,
        truncated=truncated,
        raw=len(ordered),
        file_rel=relative,
        file_name=name,
    )

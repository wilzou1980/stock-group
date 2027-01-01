"""build-hub 命令总控：参数守卫、数据集调度、落盘与摘要输出。

功能：
    按 `docs/架构/派生层生产设计_20261223.md` §1.2 的契约实现 `build-hub`：

    - 参数守卫：`--out`/`--src` 均守 BOT 只读区（命中退 1），`--out` 不得落在
      `--src` 之内（退 1），`--only`/`--skip` 键集校验，`--workers` 必须为正；
    - 上游校验：`--src` 目录、`meta.json` 必须存在且 `as_of` 等于目标日，否则
      抛 `DataMissingError`（退出码 3），消息含两份日期；
    - 调度：W1 提供 `universe`、`tradable_pool`、`price_index`，W2 追加
      `snapshot`、`snapshot_etf`、`valuation`、`pct_local`、`moneyflow`；
      `tradable_pool` 复用同一份 `universe` 加载结果，不重复读源；
    - 落盘：逐数据集调 `hubbuild.writer.write_dataset`，末尾写当日 `gaps` 文件；
    - 输出：文本模式每数据集一行 + SUMMARY 末行，`--json` 单行机器可读 JSON。

参数：无（模块只定义常量与函数）。
返回：无。
异常：见各函数；`run_build` 把项目异常原样上抛，由 `cli` 层映射退出码。
副作用：写 `--out` 指向的目录；`--src` 只读不写。

依据：`docs/架构/派生层生产设计_20261223.md` §1.2、§4、§5.2；§6 W1 行。
"""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from stockgroup import config
from stockgroup.data import contracts
from stockgroup.data.hubbuild import derived, writer
from stockgroup.data.hubbuild import meta as hubmeta
from stockgroup.data.hubbuild.sources import (
    audit_a,
    etf_a,
    events_a,
    f10_a,
    indicators_a,
    moneyflow_a,
    pct_local_a,
    pct_watchlist_a,
    price_index_a,
    snapshot_a,
    universe_a,
    valuation_a,
)
from stockgroup.errors import ContractError, DataMissingError, UsageError

if TYPE_CHECKING:
    from collections.abc import Sequence

# 缺省并发数（与采集侧同款 16；W1 三个数据集串行，参数只收下并校验为正）
DEFAULT_WORKERS: int = 16

# W1 实现的数据集键，顺序即默认执行顺序（也是 --only 过滤后的规范序）
W1_DATASETS: tuple[str, ...] = ("universe", "tradable_pool", "price_index")

# W2 追加的数据集键；snapshot/snapshot_etf 必须排在 valuation/moneyflow 之前，
# 后两者要读当日快照（停牌标记、pb）与行情索引（last_day）
W2_DATASETS: tuple[str, ...] = (
    "snapshot",
    "snapshot_etf",
    "valuation",
    "pct_local",
    "moneyflow",
)

# W3 追加的数据集键；四个都依赖外网（东财 datacenter/F10），须显式点名才跑
W3_DATASETS: tuple[str, ...] = (
    "f10",
    "indicators",
    "lhb",
    "block",
)

# 全部已实现的数据集键（--only/--skip 的合法取用范围，顺序即规范序）。
# 执行序必须让 indicators 先于 valuation：valuation 的 pe_ttm/rev_ttm 只读
# 当日份 indicators，全量首跑时若 valuation 先跑，当日份尚未产出只能落 F10 兜底
DATASETS: tuple[str, ...] = (
    "universe",
    "tradable_pool",
    "price_index",
    "snapshot",
    "snapshot_etf",
    "indicators",
    "valuation",
    "pct_local",
    "moneyflow",
    "f10",
    "lhb",
    "block",
    "pct_watchlist",
    "audit",
)

# 不带 `--only` 时的缺省集合：仍只有 W1 三个。W2 五个全部依赖外网（腾讯/东财/
# 同花顺/Wind），默认就跑会让「一次构建」变成几分钟的网络任务，也会撞 W1 既有
# 端到端用例（断言默认只出三行）。W3 四个同样全靠外网，一并保持不默认。
DEFAULT_DATASETS: tuple[str, ...] = W1_DATASETS

# 可交易池子目录下使用的文件前缀（BOT 同日份实测为中文名）
TRADABLE_POOL_PREFIX: str = "可交易池"

# 可交易池在输出根下的子目录
POOL_SUBDIR: str = "标的池"

# universe 在输出根下的子目录
UNIVERSE_SUBDIR: str = "标的池"

# price_index 在输出根下的子目录
PRICE_INDEX_SUBDIR: str = "行情索引"

# snapshot / snapshot_etf 在输出根下的子目录（BOT 同日份实测名）
SNAPSHOT_SUBDIR: str = "收盘快照"

# valuation / pct_local 在输出根下的子目录
VALUATION_SUBDIR: str = "估值"

# moneyflow 在输出根下的子目录
MONEYFLOW_SUBDIR: str = "资金流"

# f10 在输出根下的子目录（BOT 同日份实测名）
F10_SUBDIR: str = "基础资料"

# indicators 在输出根下的子目录（BOT 同日份实测名，两级）
INDICATORS_SUBDIR: str = "财务/indicators"

# lhb / block 在输出根下的子目录（BOT 同日份实测名）
EVENTS_SUBDIR: str = "事件"

# 文本摘要里 elapsed 秒数的显示精度
ELAPSED_DECIMALS: int = 3


@dataclass(frozen=True)
class _DatasetSpec:
    """一个 W1 数据集的落盘位置与口径常量。

    功能：把「写到哪、列契约是什么、meta 写什么」集中成一张表，调度循环只查表。
    参数：见各字段注释。
    返回：无。
    异常：无。
    副作用：无。
    """

    prefix: str  # 文件名前缀（也是 bom_manifest.json 的键）
    subdir: str  # 输出根下的子目录名
    columns: tuple[str, ...]  # 列契约（表头与列序）
    source: str  # 写进 meta.source 的来源说明
    note: str  # 写进 meta.note 的口径注记


# 数据集键 → 落盘规格（W1 三个 + W2 五个 + W3 四个）
DATASET_SPECS: dict[str, _DatasetSpec] = {
    "universe": _DatasetSpec(
        prefix="universe",
        subdir=UNIVERSE_SUBDIR,
        columns=universe_a.UNIVERSE_OUT_COLUMNS,
        source=universe_a.UNIVERSE_SOURCE,
        note=universe_a.UNIVERSE_NOTE,
    ),
    "tradable_pool": _DatasetSpec(
        prefix=TRADABLE_POOL_PREFIX,
        subdir=POOL_SUBDIR,
        columns=derived.TRADABLE_POOL_OUT_COLUMNS,
        source=derived.TRADABLE_POOL_SOURCE,
        note=derived.TRADABLE_POOL_NOTE,
    ),
    "price_index": _DatasetSpec(
        prefix="price_index",
        subdir=PRICE_INDEX_SUBDIR,
        columns=price_index_a.PRICE_INDEX_OUT_COLUMNS,
        source=price_index_a.PRICE_INDEX_SOURCE,
        note=price_index_a.PRICE_INDEX_NOTE,
    ),
    "snapshot": _DatasetSpec(
        prefix="snapshot",
        subdir=SNAPSHOT_SUBDIR,
        columns=snapshot_a.SNAPSHOT_OUT_COLUMNS,
        source=snapshot_a.SNAPSHOT_SOURCE,
        note=snapshot_a.SNAPSHOT_NOTE,
    ),
    "snapshot_etf": _DatasetSpec(
        prefix="snapshot_etf",
        subdir=SNAPSHOT_SUBDIR,
        columns=etf_a.SNAPSHOT_ETF_OUT_COLUMNS,
        source=etf_a.SNAPSHOT_ETF_SOURCE,
        note=etf_a.SNAPSHOT_ETF_NOTE,
    ),
    "valuation": _DatasetSpec(
        prefix="valuation",
        subdir=VALUATION_SUBDIR,
        columns=valuation_a.VALUATION_OUT_COLUMNS,
        source=valuation_a.VALUATION_SOURCE,
        note=valuation_a.VALUATION_NOTE,
    ),
    "pct_local": _DatasetSpec(
        prefix="pct_local",
        subdir=VALUATION_SUBDIR,
        columns=pct_local_a.PCT_LOCAL_OUT_COLUMNS,
        source=pct_local_a.PCT_LOCAL_SOURCE,
        note=pct_local_a.PCT_LOCAL_NOTE,
    ),
    "moneyflow": _DatasetSpec(
        prefix="moneyflow",
        subdir=MONEYFLOW_SUBDIR,
        columns=moneyflow_a.MONEYFLOW_OUT_COLUMNS,
        source=moneyflow_a.MONEYFLOW_SOURCE,
        note=moneyflow_a.MONEYFLOW_NOTE,
    ),
    "f10": _DatasetSpec(
        prefix="f10",
        subdir=F10_SUBDIR,
        columns=f10_a.F10_OUT_COLUMNS,
        source=f10_a.F10_SOURCE,
        note=f10_a.F10_NOTE,
    ),
    "indicators": _DatasetSpec(
        prefix="indicators",
        subdir=INDICATORS_SUBDIR,
        columns=indicators_a.INDICATORS_OUT_COLUMNS,
        source=indicators_a.INDICATORS_SOURCE,
        note=indicators_a.INDICATORS_NOTE,
    ),
    "lhb": _DatasetSpec(
        prefix="lhb",
        subdir=EVENTS_SUBDIR,
        columns=events_a.LHB_OUT_COLUMNS,
        source=events_a.LHB_SOURCE,
        note=events_a.EVENTS_NOTE,
    ),
    "block": _DatasetSpec(
        prefix="block",
        subdir=EVENTS_SUBDIR,
        columns=events_a.BLOCK_OUT_COLUMNS,
        source=events_a.BLOCK_SOURCE,
        note=events_a.EVENTS_NOTE,
    ),
    "pct_watchlist": _DatasetSpec(
        prefix="pct_watchlist",
        subdir=VALUATION_SUBDIR,
        columns=pct_watchlist_a.PCT_WATCHLIST_OUT_COLUMNS,
        source=pct_watchlist_a.PCT_WATCHLIST_SOURCE,
        note=pct_watchlist_a.PCT_WATCHLIST_NOTE,
    ),
    "audit": _DatasetSpec(
        prefix="audit",
        subdir=EVENTS_SUBDIR,
        columns=audit_a.AUDIT_OUT_COLUMNS,
        source=audit_a.AUDIT_SOURCE,
        note=audit_a.AUDIT_NOTE,
    ),
}


@dataclass
class BuildResult:
    """一个数据集本次构建的结果摘要（文本/JSON 输出与测试断言共用）。

    功能：承载 `--json` 的 `datasets[]` 元素四项，以及文本单行输出的数值。
    参数：见各字段注释。
    返回：无。
    异常：无。
    副作用：无。
    """

    key: str  # 数据集键（见 DATASETS）
    rows: int  # 落盘数据行数（不含表头）
    elapsed_ms: int  # 本数据集耗时（毫秒）
    gaps: int  # 本数据集缺口条数


def _normalized(path: Path) -> str:
    """把路径展开成绝对真实路径并统一大小写，供前缀比较。

    功能：先 `os.path.realpath` 展开 `..` 与符号链接，再 `os.path.normcase`
        统一 Windows 大小写，避免大小写变体或相对穿越绕过守卫。
    参数：
        path: 待归一化的路径（可以尚不存在）。
    返回：
        归一化后的路径字符串。
    异常：无。
    副作用：无。
    """
    return os.path.normcase(os.path.realpath(path))


def _inside(path_text: str, root_text: str) -> bool:
    """判断已归一化路径是否等于根目录或在根目录之下。

    功能：用 `os.sep` 结尾比较，避免 `BOT2` 这类同前缀兄弟目录被误判。
    参数：
        path_text: 已归一化的目标路径。
        root_text: 已归一化的根目录路径。
    返回：
        等于或在其下为 True，否则 False。
    异常：无。
    副作用：无。
    """
    return path_text == root_text or path_text.startswith(root_text + os.sep)


def _reject_readonly(path: Path, option: str) -> None:
    """拒绝 `--out`/`--src` 指向 BOT 只读区。

    功能：与 `commands._reject_readonly_out` 同口径：命中 `config.BOT_ROOT`
        自身或其子目录即抛 `UsageError`，消息含被拒路径。
    参数：
        path: 命令行给出的目录。
        option: 选项名（`--out` 或 `--src`），用于消息定位。
    返回：无。
    异常：
        `UsageError`: 路径落在只读区内。
    副作用：无。
    """
    readonly_root = _normalized(config.BOT_ROOT)
    target = _normalized(path)
    if _inside(target, readonly_root):
        raise UsageError(
            f"{option} 不得指向只读区 {config.BOT_ROOT}，请用本仓库 data/ 下的路径；收到 {path}"
        )


def _reject_out_in_src(out_dir: Path, src_dir: Path) -> None:
    """拒绝 `--out` 等于或落在 `--src` 之内。

    功能：设计 §1.2 要求 `--src` 只读不写，把输出根放进输入根会往源目录写
        CSV/meta/gaps，故一律退 1 并报出两侧路径。
    参数：
        out_dir: 输出根目录。
        src_dir: 行情层输入根目录。
    返回：无。
    异常：
        `UsageError`: 输出根在输入根之内（含相等）。
    副作用：无。
    """
    if _inside(_normalized(out_dir), _normalized(src_dir)):
        raise UsageError(
            f"--out 不得指向 --src 之内（--src 只读）：收到 --out {out_dir}，--src {src_dir}"
        )


def _parse_keys(text: str | None, option: str) -> list[str]:
    """解析并校验 `--only`/`--skip` 的逗号分隔数据集键。

    功能：空串或空元素报用法错误；键必须在 `contracts.CSV_COLUMNS` 之内
        （否则是未知键），且属于 `DATASETS` 已实现的数据集（W1 三个 + W2 五个
        + W3 四个 + 名单两键，否则报未实现）。
    参数：
        text: 命令行原始值；None 表示未给。
        option: 选项名（`--only` 或 `--skip`）。
    返回：
        校验通过的数据集键列表（保持输入顺序）。
    异常：
        `UsageError`: 空取值、未知键或尚未实现的键。
    副作用：无。
    """
    if text is None:
        return []
    keys: list[str] = []
    for raw in text.split(","):
        key = raw.strip()
        if not key:
            raise UsageError(f"{option} 的取值含空数据集键：{text!r}")
        if key not in contracts.CSV_COLUMNS:
            raise UsageError(
                f"{option} 含未知数据集键：{key}；可用键：{','.join(DATASETS)}"
            )
        if key not in DATASETS:
            raise UsageError(
                f"{option} 的数据集键 {key} 不在已实现范围；可用键：{','.join(DATASETS)}"
            )
        keys.append(key)
    return keys


def _select_datasets(only: str | None, skip: str | None) -> list[str]:
    """按 `--only`/`--skip` 选出本次要跑的数据集（规范序）。

    功能：同键同时出现在两边即退 1；只给 `--only` 时取其集合（可取 `DATASETS`
        全部键），否则取 `DEFAULT_DATASETS`（W1 三个）；再剔除 `--skip`；
        结果为空也报用法错误。
    参数：
        only: `--only` 原始值或 None。
        skip: `--skip` 原始值或 None。
    返回：
        按 `DATASETS` 固定顺序排列的数据集键列表。
    异常：
        `UsageError`: 同键冲突、或过滤后没有可执行数据集。
    副作用：无。
    """
    only_keys = set(_parse_keys(only, "--only"))
    skip_keys = set(_parse_keys(skip, "--skip"))
    overlap = sorted(only_keys & skip_keys)
    if overlap:
        raise UsageError(f"--only 与 --skip 同时指定了数据集键：{','.join(overlap)}")
    selected = [key for key in DATASETS if key in (only_keys or DEFAULT_DATASETS)]
    selected = [key for key in selected if key not in skip_keys]
    if not selected:
        raise UsageError("--only/--skip 过滤后没有可执行的数据集")
    return selected


def _validate_src(src_dir: Path, day: date) -> None:
    """校验 `--src` 目录存在且其 `meta.json` 的 `as_of` 等于目标日。

    功能：设计 §1.2 第三条判据：目录不存在、meta 缺失/损坏、`as_of` 与目标日
        不符都属「上游输入缺失」→ `DataMissingError`（退出码 3）；`as_of`
        不符时消息含源日期与目标日期两份值。
    参数：
        src_dir: 行情层输入根目录。
        day: 目标交易日。
    返回：无。
    异常：
        `DataMissingError`: `--src` 目录、meta 文件缺失/不可解析或 `as_of` 不符。
    副作用：只读 `meta.json`。
    """
    if not src_dir.is_dir():
        raise DataMissingError(f"--src 目录不存在：{src_dir}")
    meta_path = src_dir / "meta.json"
    if not meta_path.is_file():
        raise DataMissingError(f"--src 缺少 meta.json：{meta_path}")
    try:
        raw: object = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise DataMissingError(
            f"--src 的 meta.json 无法解析：{meta_path}（{exc}）"
        ) from exc
    if not isinstance(raw, dict):
        raise DataMissingError(f"--src 的 meta.json 顶层不是 JSON 对象：{meta_path}")
    as_of = raw.get("as_of")
    if not isinstance(as_of, str) or as_of != day.isoformat():
        raise DataMissingError(
            f"--src 的 meta.json as_of={as_of} ≠ 目标日 {day.isoformat()}（文件：{meta_path}）"
        )


def _unique_gaps(gaps: Sequence[dict[str, str]]) -> list[dict[str, str]]:
    """按 (code, field, error) 三元组去重缺口记录，保持首次出现顺序。

    功能：同一缺口可能被不同数据集各自上报，写进共享的 `gaps_<d>.json` 前去重，
        避免 count 虚高。
    参数：
        gaps: 缺口记录列表。
    返回：
        去重后的新列表（每项为浅拷贝）。
    异常：无。
    副作用：无。
    """
    seen: set[tuple[str, str, str]] = set()
    unique: list[dict[str, str]] = []
    for item in gaps:
        marker = (item.get("code", ""), item.get("field", ""), item.get("error", ""))
        if marker in seen:
            continue
        seen.add(marker)
        unique.append(dict(item))
    return unique


def _read_gaps_payload(path: Path) -> list[dict[str, str]]:
    """读当日 `gaps_<d>.json` 里已有的缺口记录（对象形与裸数组都认）。

    功能：供子集构建做并集用——`--only` 只跑部分数据集时，既不能把别的数据集的
        缺口登记抹掉，也不能因为文件缺失就报错，故文件不存在按空列表处理；
        文件在但内容坏了要显式失败，不静默清零。

    参数：
        path: `gaps_<YYYYMMDD>.json` 路径。

    返回：
        已有的缺口记录列表（每项浅拷贝；只保留 `code`/`field`/`error` 三键）。

    异常：
        `ContractError`: 文件在但 JSON 坏了，或根既不是对象也没有 `gaps` 数组。

    副作用：只读 `path`。
    """
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(
            f"当日 gaps 文件读不出或 JSON 非法：{path}（{exc}）"
        ) from exc
    items = raw.get("gaps") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ContractError(f"当日 gaps 文件根既不是对象形也没有 gaps 数组：{path}")
    existing: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ContractError(f"当日 gaps 文件的缺口项不是对象：{path} → {item!r}")
        existing.append(
            {
                "code": str(item.get("code", "")),
                "field": str(item.get("field", "")),
                "error": str(item.get("error", "")),
            }
        )
    return existing


def _merge_with_existing_gaps(
    path: Path,
    fresh_gaps: Sequence[dict[str, str]],
) -> list[dict[str, str]]:
    """把本次缺口与当日既有缺口按 (code, field, error) 并集合并。

    功能：子集构建（`--only` 少于全部键）时保住本次未涉及数据集的缺口登记，
        同一缺口不重复计数；顺序为「既有在前、本次补充在后」，保证同输入同输出。

    参数：
        path: 当日 `gaps_<YYYYMMDD>.json` 路径（不存在视为空）。
        fresh_gaps: 本次构建产生的缺口（已去重）。

    返回：
        合并去重后的缺口列表。

    异常：
        `ContractError`: 既有文件损坏（由 `_read_gaps_payload` 抛出）。

    副作用：只读 `path`。
    """
    return _unique_gaps([*_read_gaps_payload(path), *fresh_gaps])


def _gaps_are_all_datasets(selected: Sequence[str]) -> bool:
    """判断本次选择是否覆盖全部数据集键（全量构建才允许覆盖 gaps 账本）。

    功能：设计 §4.6② 要求全量构建对 `gaps_<d>.json` 幂等覆盖；`--only` 子集或
        不带 `--only`（缺省三键）都属子集，只能并集追加，不能清掉别的数据集。

    参数：
        selected: 本次实际执行的数据集键列表。

    返回：
        True 表示选中了 `DATASETS` 全部键。

    异常：无。

    副作用：无。
    """
    return set(selected) >= set(DATASETS)


def read_gaps_count(path: Path) -> int:
    """读当日 gaps 文件的缺口条数；文件不存在返回 0。

    功能：供 `run_build` 汇报 `gaps=` 用——子集构建后账本可能是并集结果，
        直接加总本次各数据集条数会少报，必须以文件现值为准。

    参数：
        path: `gaps_<YYYYMMDD>.json` 路径。

    返回：
        文件里的缺口条数。

    异常：
        `ContractError`: 文件损坏（由 `_read_gaps_payload` 抛出）。

    副作用：只读 `path`。
    """
    return len(_read_gaps_payload(path))


def _finalize_gaps(
    path: Path,
    selected: Sequence[str],
    fresh_gaps: Sequence[dict[str, str]],
) -> list[dict[str, str]]:
    """决定当日 gaps 账本的最终内容：全量覆盖、子集并集。

    功能：把「是否覆盖」这一判断收在一处——覆盖 `DATASETS` 全部键时以本次结果
        为准（§4.6② 幂等），否则与当日既有账本按三元组并集，保住本次未涉及
        数据集的缺口登记。
    已知限制：并集只做「不删别人的」，缺口项不带数据集归属，故某数据集以后不再
        上报同一缺口时，旧条目会留到下一次全量键构建覆盖（生产每日即全量）。

    参数：
        path: 当日 `gaps_<YYYYMMDD>.json` 路径（子集时读取）。
        selected: 本次实际执行的数据集键列表。
        fresh_gaps: 本次构建产生的缺口（已去重）。

    返回：
        待写入账本的缺口列表。

    异常：
        `ContractError`: 子集模式下既有文件损坏（由 `_read_gaps_payload` 抛出）。

    副作用：子集模式下只读 `path`。
    """
    if _gaps_are_all_datasets(selected):
        return [dict(item) for item in fresh_gaps]
    return _merge_with_existing_gaps(path, fresh_gaps)


def _columns_for_day(key: str, day: date) -> tuple[str, ...]:
    """取某数据集在目标交易日的落盘列契约。

    功能：按目标日裁决列集。活动数据集只有 `snapshot`/`snapshot_etf` 在
        2027-01-04 起换新形态（末尾多 outer_vol、inner_vol 两列）；其余数据集
        一律返回 `DATASET_SPECS` 里登记的列契约，不随日期变化。

    参数：
        key: 数据集键（必须在 `DATASET_SPECS` 内）。
        day: 目标交易日。

    返回：
        该数据集当日的列契约元组。

    异常：
        `KeyError`: 键不在 `DATASET_SPECS` 内（与 `_write_dataset` 原行为一致）。

    副作用：无。
    """
    if key == "snapshot":
        return contracts.snapshot_columns_for(day)
    if key == "snapshot_etf":
        return contracts.snapshot_etf_columns_for(day)
    return DATASET_SPECS[key].columns


def _note_for_day(key: str, day: date) -> str:
    """取某数据集在目标交易日的 meta.note 口径注记。

    功能：`snapshot`/`snapshot_etf` 在 2027-01-04 起用扩展版注记（写明外盘/
        内盘取腾讯 f7/f8×100 转股、0 为真值、取不到为空、停牌行为空、生效日
        2027-01-04）；此前及以外的数据集仍用原注记（与现盘 meta 逐字一致）。

    参数：
        key: 数据集键（必须在 `DATASET_SPECS` 内）。
        day: 目标交易日。

    返回：
        该数据集当日的 meta.note 文本。

    异常：
        `KeyError`: 键不在 `DATASET_SPECS` 内。

    副作用：无。
    """
    if key == "snapshot":
        return (
            snapshot_a.SNAPSHOT_NOTE_EXTENDED
            if contracts.outer_inner_effective(day)
            else snapshot_a.SNAPSHOT_NOTE
        )
    if key == "snapshot_etf":
        return (
            etf_a.SNAPSHOT_ETF_NOTE_EXTENDED
            if contracts.outer_inner_effective(day)
            else etf_a.SNAPSHOT_ETF_NOTE
        )
    return DATASET_SPECS[key].note


def _source_for_day(key: str, day: date) -> str:
    """取某数据集在目标交易日的 meta.source 来源说明。

    功能：`snapshot`/`snapshot_etf` 在 2027-01-04 起用扩展版来源说明（追加
        「outer_vol/inner_vol 恒取腾讯 qt.gtimg f7/f8（手×100 转股）…」）；
        此前及以外的数据集仍用原来源说明（与现盘 meta 逐字一致）。

    参数：
        key: 数据集键（必须在 `DATASET_SPECS` 内）。
        day: 目标交易日。

    返回：
        该数据集当日的 meta.source 文本。

    异常：
        `KeyError`: 键不在 `DATASET_SPECS` 内。

    副作用：无。
    """
    if key == "snapshot":
        return (
            snapshot_a.SNAPSHOT_SOURCE_EXTENDED
            if contracts.outer_inner_effective(day)
            else snapshot_a.SNAPSHOT_SOURCE
        )
    if key == "snapshot_etf":
        return (
            etf_a.SNAPSHOT_ETF_SOURCE_EXTENDED
            if contracts.outer_inner_effective(day)
            else etf_a.SNAPSHOT_ETF_SOURCE
        )
    return DATASET_SPECS[key].source


def _write_dataset(
    out_dir: Path,
    day: date,
    key: str,
    rows: Sequence[dict[str, str]],
    checks: dict[str, object],
    gaps: Sequence[dict[str, str]],
) -> None:
    """把某数据集交给 writer 落盘（查表取前缀、子目录、列契约与口径串）。

    功能：`writer.write_dataset` 的唯一调用点，保证各数据集落盘口径一致。
    参数：
        out_dir: 派生层输出根。
        day: 目标交易日。
        key: 数据集键（必须在 `DATASET_SPECS` 内）。
        rows: 行字典列表。
        checks: 源侧校验计数字典（已含 elapsed_s）。
        gaps: 本数据集缺口列表。
    返回：无。
    异常：
        `ContractError`: 前缀未登记 BOM 约定或 manifest 冲突（由 writer 抛出）。
    副作用：在 `out_dir` 下写 CSV/meta 并可能更新 bom_manifest.json。
    """
    spec = DATASET_SPECS[key]
    writer.write_dataset(
        out_dir,
        day,
        key=key,
        prefix=spec.prefix,
        subdir=spec.subdir,
        # 列契约 / 来源 / 注记按目标日裁决（2027-01-04 起 snapshot 两集换新形态）
        columns=_columns_for_day(key, day),
        rows=rows,
        source=_source_for_day(key, day),
        checks=checks,
        gaps=len(gaps),
        note=_note_for_day(key, day),
    )


def _load_dataset(
    key: str,
    src_dir: Path,
    out_dir: Path,
    day: date,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """按数据集键调对应源模块的加载函数，统一成 `(src, out, day)` 三参入口。

    功能：`universe`/`tradable_pool` 在 `build` 内有复用逻辑，不走这里；其余各
        数据集各调自己的加载器。`valuation`/`moneyflow`/`f10` 需要读当日已落盘的
        快照/行情索引或输出目录上一份 f10，`pct_watchlist`/`audit` 需要读输出根下
        的名单请求文件与历史 audit 份，所以多传 `out_dir`。

    参数：
        key: 数据集键（必须在 `DATASETS` 内且不是 universe/tradable_pool）。
        src_dir: 行情层输入根。
        out_dir: 派生层输出根。
        day: 目标交易日。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `UsageError`: 键没有加载实现（编程错误，正常路径不会命中）。
        `DataMissingError`/`ContractError`: 由各加载器抛出。

    副作用：发起 HTTPS 请求、只读上游 CSV；不写文件。
    """
    if key == "price_index":
        return price_index_a.load_price_index(src_dir, day)
    if key == "snapshot":
        return snapshot_a.load_snapshot(src_dir, day)
    if key == "snapshot_etf":
        return etf_a.load_snapshot_etf(day)
    if key == "valuation":
        return valuation_a.load_valuation(src_dir, day, out_dir)
    if key == "pct_local":
        return pct_local_a.load_pct_local(src_dir, day)
    if key == "moneyflow":
        return moneyflow_a.load_moneyflow(src_dir, day, out_dir)
    if key == "f10":
        return f10_a.load_f10(src_dir, day, out_dir)
    if key == "indicators":
        return indicators_a.load_indicators(src_dir, day)
    if key == "lhb":
        return events_a.load_lhb(day)
    if key == "block":
        return events_a.load_block(day)
    if key == "pct_watchlist":
        return pct_watchlist_a.load_pct_watchlist(out_dir, day)
    if key == "audit":
        return audit_a.load_audit(out_dir, day)
    raise UsageError(f"数据集键 {key} 没有加载实现")


def build(
    day: date,
    out_root: Path | None = None,
    src_root: Path | None = None,
    only: str | None = None,
    skip: str | None = None,
    workers: int | None = None,
) -> list[BuildResult]:
    """执行一次 build-hub：守卫 → 校验上游 → 逐数据集算并落盘 → 写 gaps。

    功能：
        按 `DATASETS` 的固定顺序串行处理 `--only/--skip` 选中的数据集（未给
        `--only` 时只跑 `DEFAULT_DATASETS` 三个，W2 五个须显式点名）；
        `tradable_pool` 复用同一份 universe 加载结果（只读一次源）。`universe`
        的缺口归 universe 数据集；未选 universe 时归 tradable_pool，避免同一
        缺口在共享 gaps 文件里重复计数。所有守卫与上游校验在创建输出目录之前
        完成，失败时不会留下半成品目录。

    参数：
        day: 目标交易日。
        out_root: 输出根；None 取 `config.DATA_HUB_BUILT_DIR`。
        src_root: 行情层输入根；None 取 `config.COLLECT_OUT_DIR`。
        only: `--only` 原始值或 None。
        skip: `--skip` 原始值或 None。
        workers: 并发数；None 取 `DEFAULT_WORKERS`，≤0 报用法错误（数据集间串行）。

    返回：
        按执行顺序排列的 `BuildResult` 列表。

    异常：
        `UsageError`: 目录守卫命中、键非法、workers≤0 等（cli 层映射退出码 1）。
        `DataMissingError`: `--src` 缺失或 meta `as_of` 不符（退出码 3）。
        `ContractError`/`GateFailure`: 数据集取数或落盘校验失败（退出码 2）。

    副作用：写 `--out` 指向的目录（CSV、meta、bom_manifest、gaps）；`--src` 只读。
    """
    out_dir = Path(out_root) if out_root is not None else config.DATA_HUB_BUILT_DIR
    src_dir = Path(src_root) if src_root is not None else config.COLLECT_OUT_DIR
    resolved_workers = DEFAULT_WORKERS if workers is None else workers
    if resolved_workers <= 0:
        raise UsageError(
            f"build-hub 的 --workers 必须为正整数，收到 {resolved_workers}"
        )
    _reject_readonly(out_dir, "--out")
    _reject_readonly(src_dir, "--src")
    _reject_out_in_src(out_dir, src_dir)
    selected = _select_datasets(only, skip)
    _validate_src(src_dir, day)

    results: list[BuildResult] = []
    all_gaps: list[dict[str, str]] = []
    universe_cache: (
        tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]] | None
    ) = None

    for key in selected:
        started = time.perf_counter()
        if key == "universe":
            if universe_cache is None:
                universe_cache = universe_a.load_universe(src_dir)
            rows, checks, gaps = universe_cache
        elif key == "tradable_pool":
            if universe_cache is None:
                universe_cache = universe_a.load_universe(src_dir)
            rows, pool_checks = derived.apply_pool_rule(universe_cache[0])
            checks = pool_checks
            gaps = [] if "universe" in selected else list(universe_cache[2])
        else:
            rows, checks, gaps = _load_dataset(key, src_dir, out_dir, day)
        elapsed_s = round(time.perf_counter() - started, ELAPSED_DECIMALS)
        elapsed_ms = round(elapsed_s * 1000)
        checks_with_time = dict(checks)
        checks_with_time["elapsed_s"] = elapsed_s
        _write_dataset(out_dir, day, key, rows, checks_with_time, gaps)
        results.append(
            BuildResult(key=key, rows=len(rows), elapsed_ms=elapsed_ms, gaps=len(gaps))
        )
        all_gaps.extend(gaps)

    unique_gaps = _unique_gaps(all_gaps)
    gaps_path = out_dir / f"gaps_{day.strftime('%Y%m%d')}.json"
    # 全量键覆盖（§4.6② 幂等）；子集只做并集，别把其他数据集的缺口登记抹掉
    final_gaps = _finalize_gaps(gaps_path, selected, unique_gaps)
    hubmeta.write_json(gaps_path, hubmeta.gaps_payload(day, final_gaps))
    return results


def run_build(args: argparse.Namespace) -> int:
    """执行 `build-hub` 子命令：调用 `build` 并按 `--json` 或文本形态输出摘要。

    功能：把解析结果转成 `build()` 入参；成功时按模式打印摘要并返回 0。
        失败时项目异常原样上抛，由 `cli` 层统一映射退出码与失败 JSON。

    参数：
        args: 解析结果，含 `as_of`（date）、`out`、`src`、`only`、`skip`、
            `workers`、`json_output`。

    返回：
        进程退出码，成功恒为 0。

    异常：
        `UsageError`/`DataMissingError`/`GateFailure`/`ContractError`: 原样上抛。

    副作用：向标准输出写摘要行；写 `--out` 指向的目录。
    """
    day: date = args.as_of
    json_requested = bool(getattr(args, "json_output", False))
    started = time.perf_counter()
    results = build(
        day,
        out_root=Path(args.out) if args.out else None,
        src_root=Path(args.src) if args.src else None,
        only=args.only,
        skip=args.skip,
        workers=args.workers,
    )
    elapsed_s = round(time.perf_counter() - started, ELAPSED_DECIMALS)
    out_dir = Path(args.out) if args.out else config.DATA_HUB_BUILT_DIR
    # 账本可能是并集结果，`gaps=` 以文件现值为准（子集构建时本次条数会少于文件）
    gaps_total = read_gaps_count(out_dir / f"gaps_{day.strftime('%Y%m%d')}.json")
    if json_requested:
        payload: dict[str, object] = {
            "ok": True,
            "exit_code": 0,
            "as_of": day.isoformat(),
            "datasets": [
                {
                    "key": item.key,
                    "rows": item.rows,
                    "elapsed_ms": item.elapsed_ms,
                    "gaps": item.gaps,
                }
                for item in results
            ],
            "gaps_total": gaps_total,
            "out": str(out_dir),
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    for item in results:
        print(f"[build-hub] {item.key} rows={item.rows} elapsed={item.elapsed_ms}ms")
    rows_total = sum(item.rows for item in results)
    print(
        f"[build-hub] SUMMARY datasets={len(results)} rows_total={rows_total} "
        f"gaps={gaps_total} elapsed={elapsed_s:.2f}s out={out_dir}"
    )
    return 0

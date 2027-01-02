"""派生层数据门禁：`python -m stockgroup check <日期>` 的校验内核。

功能：
    把 `数据整理员/data/check_daily.py`（489 行，只读参照实现）的全部校验项
    搬进程序，产出契约要求的单行摘要
    `SUMMARY as_of=... rows=... mismatch=... gaps=... FAIL=...` 与 `--json` 形态。

    本模块**只读**：不写库、不写 CSV、不改 meta，只统计与报告。唯一的判定
    依据是 `FAIL == 0` 且 `mismatch == 0`（`cli-contracts.md` 命令 5「验收」）；
    `gaps` 是当日事实，**不设上限、不许据此判 FAIL**。

为什么逐条照搬旧脚本的特例：
    旧脚本里那些看起来「多余」的规则，每一条都对应一次真实事故——
    `latest` 与当日份逐字节比对（防文本重写把 CRLF 折成 LF，内容一样但 md5 不等，
    毁掉「md5 全等」这条验收口径）、当日份列数与前一日比对（防「行数对、st 数对、
    结构错」的中间态被读走）、`meta.gaps.total_in_file` 按 meta 自己指向的 gaps
    文件比（旧版一律拿当日 gaps 比所有历史 meta，误报 2 条）、整列空必须进 gaps
    （防「列在但全空」被当成有数据）。
    **这些不是 bug，是防回归用的，本模块原样保留，不做任何「顺手优化」。**

参数：
    见 `run_check` 签名。

返回：
    见 `CheckResult`。

异常：
    本模块自身不抛业务异常。缺文件、缺 meta、列数不符、md5 不等一律记进
    `CheckResult.failures`，由调用方（`cli/commands.py::cmd_check`）按契约
    翻成退出码 2——门禁失败是「数据在但不对」，不是「数据没到」，两者不许混。

副作用：
    只读 `data_hub/` 下的 CSV、meta、gaps 与 `bom_manifest.json`。

依据：
    `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 5（校验 10 项、
    期望输出、验收口径）、附录 A（日期归一化）、附录 B（退出码）；
    `contracts/csv-contracts.md` §3.1（各表列数）、§3.4（meta 必备字段）。
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.data import contracts

# ===== 阈值（全部沿用旧脚本，不许改写） =====

# 价对账容差，单位百分比：`snapshot.last` 与 `price_index.last_close` 相差超过它即算不一致
PRICE_TOLERANCE_PCT: float = 0.5

# meta.generated_at 允许比对应 CSV 的 mtime 早多少秒；超过即判「csv 重写、meta 时间不动」
META_LAG_TOLERANCE_SEC: int = 120

# meta.generated_at 允许比当前时间晚多少秒；超过即判「未来时间」
META_FUTURE_TOLERANCE_SEC: int = 60

# CSV 统一编码：utf-8-sig 有无 BOM 都能读，与 `csvio.CSV_ENCODING` 同值
CSV_ENCODING: str = "utf-8-sig"

# 历史份行尾风格不追改（按 as_of 分文件的规矩，已交付的历史不重写）
# 故行尾检查只针对「当日份」与「_latest」，此处集中定义该判定用的两种后缀
LATEST_SUFFIX: str = "_latest.csv"

# 当日份文件名里日期段的形状，供行尾与 BOM 检查识别「这一份是不是当日的」
_DAY_SUFFIX_TEMPLATE: str = "_{compact}.csv"

# 严格 `前缀_YYYYMMDD.csv` 形状，用于「当日份列数与前一日一致」比对
_DATED_CSV_RE: re.Pattern[str] = re.compile(r"^(?P<prefix>.*)_(?P<day>\d{8})\.csv$")

# BOM manifest 的键：把文件名尾部 `_YYYYMMDD` 或 `_latest` 剥掉后剩下的数据集名
_MANIFEST_KEY_RE: re.Pattern[str] = re.compile(r"(_\d{8}|_latest)$")

# 资金流状态列：从列契约里筛出所有 `*_status` 列，不手写列名
# （`contracts.MONEYFLOW_COLUMNS` 是唯一真源，加一列状态位这里自动跟上）
MONEYFLOW_STATUS_COLUMNS: tuple[str, ...] = tuple(
    column for column in contracts.MONEYFLOW_COLUMNS if column.endswith("_status")
)

# 资金流的六个窗口列（东财三组 + 共用的 days_20d）；整列为空必须写进 gaps
MONEYFLOW_WINDOW_COLUMNS: tuple[str, ...] = (
    "main_net",
    "main_net_5d",
    "main_net_20d",
    "main_net_20d_pct",
    "days_20d",
    "main_net_60d",
    "main_net_60d_pct",
    "days_60d",
)

# 资金流列数的历史允许值：13 列（2026-11-16 之前）、15 列（加状态位列）、
# 以及当前契约列数（另开 wind_ 六列后为 21）。历史份按各自交付时的列数不追改；
# 出现第四种列数才是口径变更，必须停下问人。当前值由契约现算，不写字面量
MONEYFLOW_ALLOWED_COLUMN_COUNTS: tuple[int, ...] = (
    13,
    15,
    len(contracts.MONEYFLOW_COLUMNS),
)

# 列数等于当前契约列数时必须齐全的 wind_ 六列（少一列说明「加了列但没填全」）
MONEYFLOW_WIND_COLUMNS: tuple[str, ...] = tuple(
    column for column in contracts.MONEYFLOW_COLUMNS if column.startswith("wind_")
)

# 收盘快照两数据集的外盘/内盘两列（2027-01-04 起生效的列名清单，真源在契约）
SNAPSHOT_OUTER_INNER_COLUMNS: tuple[str, ...] = contracts.SNAPSHOT_OUTER_INNER_COLUMNS

# 收盘快照两数据集的文件名前缀（当日份与 latest 都在「收盘快照」子目录下）
SNAPSHOT_OUTER_INNER_PREFIXES: tuple[str, ...] = ("snapshot", "snapshot_etf")

# 收盘快照子目录名（与 REQUIRED_TABLE_SPECS 里「收盘快照」那一行的子目录一致）
SNAPSHOT_SUBDIR_NAME: str = "收盘快照"

# 非停牌行「外盘 + 内盘」与「成交量」允许的差，单位股（BOT check_daily.py 同值）
SNAPSHOT_OUTER_INNER_TOLERANCE_SHARES: int = 100

# 2027-01-04 收盘快照换新形态时，当日份允许比前一份多出的列数（= 外盘/内盘两列）
SNAPSHOT_ALLOWED_COLUMN_COUNT_STEP: int = len(SNAPSHOT_OUTER_INNER_COLUMNS)

# 收盘快照外盘/内盘两列提前回填的生效份（需求 20270102 U-2：只回填 2026-12-31 这一天）
SNAPSHOT_OUTER_INNER_BACKFILL_DAY: str = "2026-12-31"

# 财务表列数：由契约现算，不写字面量（规范 §3.6 判据型数字不许写死）
INDICATORS_COLUMN_COUNT: int = len(contracts.INDICATORS_COLUMNS)

# 估值表列数：同上
VALUATION_COLUMN_COUNT: int = len(contracts.VALUATION_COLUMNS)

# 可选数据集（事件层与政策层是稀疏数据，缺当日文件只记 note，不判 FAIL）
OPTIONAL_TABLE_SPECS: tuple[tuple[str, str, str], ...] = (
    ("龙虎榜", "事件", "lhb"),
    ("大宗", "事件", "block"),
    ("政策", "政策", "policy"),
)

# 必查的八类数据集：标签、子目录、文件名前缀。顺序即 stdout 明细顺序，与旧脚本一致
REQUIRED_TABLE_SPECS: tuple[tuple[str, str, str], ...] = (
    ("标的池", "标的池", "universe"),
    ("收盘快照", "收盘快照", "snapshot"),
    ("资金流", "资金流", "moneyflow"),
    ("行情索引", "行情索引", "price_index"),
    ("财务", "财务/indicators", "indicators"),
    ("基础资料", "基础资料", "f10"),
    ("估值", "估值", "valuation"),
    ("估值本地分位", "估值", "pct_local"),
)


@dataclass
class CheckFinding:
    """一条门禁明细：`--json` 的 `details` 元素。

    功能：
        契约 `cli-contracts.md` D.5.2 规定 `details` 用单字段 `kind` 区分两类明细，
        且 `len(details) == fail + gaps` 是硬判据。一个 FAIL 消息对应一条
        `kind="mismatch"`，一条 gaps 记录对应一条 `kind="gap"`。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无（纯数据）。
    """

    # 明细类型：'mismatch' = 门禁不过，'gap' = 当日缺口
    kind: str
    # 人读一句话，含旧脚本的规则号（如 5.12），便于当场定位
    message: str
    # 数据集名；gaps 记录未标注归属时为空串
    dataset: str = ""
    # 股票代码；缺口是数据集级，按契约恒为 None
    code: str | None = None
    # 不一致的字段名
    field: str | None = None
    # 期望值（字符串化）
    expected: str | None = None
    # 实际值（字符串化）
    actual: str | None = None
    # 缺口原因：no_source / not_generated / failed；非缺口为 None
    missing_reason: str | None = None


@dataclass
class CheckResult:
    """一次门禁的全部产出。

    功能：
        收拢摘要行所需的四个数（rows / mismatch / gaps / FAIL）与三类明细
        （pass / fail / note），供调用方按文本或 JSON 输出。判据只看
        `fail == 0 and mismatch == 0`，`gaps` 不参与判定。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无（纯数据）。
    """

    # 校验日
    as_of: date
    # 全池只数，取当日 universe 的行数
    rows: int = 0
    # 价对账不一致只数，判据 = 0
    mismatch: int = 0
    # 当日缺口条数，当日事实、不设上限
    gaps: int = 0
    # 全部 FAIL 消息，一条一条对应旧脚本的 `FAIL.append(...)`
    failures: list[str] = field(default_factory=list)
    # 通过项（ok 行），只作人读参考，不参与判定
    passed: list[str] = field(default_factory=list)
    # 提示项（note 行），只作人读参考，不参与判定
    notes: list[str] = field(default_factory=list)
    # 机器可读明细，长度恒等于 fail + gaps
    details: list[CheckFinding] = field(default_factory=list)

    @property
    def fail(self) -> int:
        """FAIL 项数。

        功能：契约摘要行里的 `FAIL=` 取值，由 `failures` 现算，不另存一份。

        参数：无。

        返回：
            FAIL 消息条数。

        异常：无。

        副作用：无。
        """
        return len(self.failures)

    @property
    def is_ok(self) -> bool:
        """门禁是否通过。

        功能：契约「验收」的唯一判据——`FAIL=0` 且 `mismatch=0`。

        参数：无。

        返回：
            两项都为 0 时为 True。

        异常：无。

        副作用：无。
        """
        return self.fail == 0 and self.mismatch == 0

    def summary_line(self) -> str:
        """拼契约规定的单行摘要。

        功能：逐字复刻 `check_daily.py:487` 的格式与字段顺序，字段名与顺序都是
            验收项（`tests/integration/test_cli_contracts.py` 逐字段断言）。

        参数：无。

        返回：
            形如 `SUMMARY as_of=2026-12-04 rows=4606 mismatch=0 gaps=6 FAIL=0`。

        异常：无。

        副作用：无。
        """
        return (
            f"SUMMARY as_of={self.as_of.isoformat()} rows={self.rows} "
            f"mismatch={self.mismatch} gaps={self.gaps} FAIL={self.fail}"
        )


def _compact(day: date) -> str:
    """把日期转成紧凑八位。

    功能：文件名一律用紧凑格式（`universe_20261204.csv`），这是磁盘上的事实。

    参数：
        day: 目标日期。

    返回：
        `YYYYMMDD` 字符串。

    异常：无。

    副作用：无（纯函数）。
    """
    return day.strftime("%Y%m%d")


def _md5_of(path: Path) -> str:
    """算文件 md5 的前 12 位十六进制。

    功能：分块累计，避免整文件进内存；只取前 12 位是旧脚本的口径（`check_daily.py:29`），
        摘要行与明细行里出现的就是这 12 位，改了会让历史验收记录对不上。

    参数：
        path: 目标文件。

    返回：
        12 位小写十六进制字符串。

    异常：
        OSError: 文件不可读时抛出（调用方都在 `is_file()` 之后才调，正常不会触发）。

    副作用：只读文件。
    """
    digest = hashlib.md5()  # 分块累计的摘要器
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()[:12]


def _read_rows(path: Path) -> list[dict[str, str]]:
    """读一份 CSV 成字典列表。

    功能：固定 `utf-8-sig` 编码与 `newline=""`——BOM 风格各数据集不统一，
        裸 `open` 会把 BOM 当列名首字符，导致 `row["code"]` 直接 KeyError。

    参数：
        path: 目标 CSV。

    返回：
        每行一个字典，键为表头列名，值保持字符串（本模块只比对、不做金额运算）。

    异常：
        OSError: 文件不可读时抛出。

    副作用：只读文件。
    """
    with open(path, encoding=CSV_ENCODING, newline="") as handle:
        return list(csv.DictReader(handle))


def _column_count(path: Path) -> int:
    """数一份 CSV 表头的列数。

    功能：只读第一行，不整表读入——「当日份列数与前一日一致」要扫全部当日份，
        整表读会把 4606 行的表读几十遍。

    参数：
        path: 目标 CSV。

    返回：
        表头列数。

    异常：
        OSError: 文件不可读时抛出。
        StopIteration: 空文件（连表头都没有）时抛出。

    副作用：只读文件。
    """
    with open(path, encoding=CSV_ENCODING, newline="") as handle:
        return len(next(csv.reader(handle)))


def _load_json(path: Path) -> Any:
    """读一份 JSON。

    功能：固定 `utf-8-sig`；gaps 与 meta 的编码在历史份里不统一，用 sig 通吃。

    参数：
        path: 目标文件。

    返回：
        解析出的对象（dict / list / 标量）。

    异常：
        OSError: 文件不可读时抛出。
        json.JSONDecodeError: 内容不是合法 JSON 时抛出。

    副作用：只读文件。
    """
    with open(path, encoding=CSV_ENCODING) as handle:
        return json.load(handle)


def _has_bom(path: Path) -> bool:
    """判断文件是否带 UTF-8 BOM。

    功能：只读前三个字节，与 `bom_manifest.json` 的 `BOM`/`noBOM` 对照。

    参数：
        path: 目标文件。

    返回：
        前三字节等于 `\\xef\\xbb\\xbf` 时为 True。

    异常：
        OSError: 文件不可读时抛出。

    副作用：只读文件。
    """
    with open(path, "rb") as handle:
        return handle.read(3) == b"\xef\xbb\xbf"


def _parse_meta_time(text: Any) -> datetime | None:
    """解析 meta 里的 `generated_at`。

    功能：移植 `meta_now._parse`（旧脚本从只读区 import 的那个模块），规则逐条照搬：
        非字符串返回 None；`/` 归一成 `-`；结尾 `Z` 换成 `+00:00`；无时区按本机
        本地时间解释。**不许改成「解析失败就当现在」**——那会把未来时间洗成合规。

    参数：
        text: meta 里的原始取值。

    返回：
        带时区的 datetime；不可解析时 None。

    异常：无（内部已捕获 ValueError）。

    副作用：无（纯函数）。
    """
    if not isinstance(text, str):
        return None
    candidate = text.strip().replace("/", "-")
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _line_ending_tag(path: Path) -> str:
    """判定一份 CSV 的行尾风格。

    功能：区分 `CRLF` / `LF` / `MIXED` / `NONE`（空文件）。当日份之间风格必须一致，
        否则同一批产出里混了两种写法，下游按字节比对（md5）必然炸。

    参数：
        path: 目标 CSV。

    返回：
        四种标签之一。

    异常：
        OSError: 文件不可读时抛出。

    副作用：只读文件。
    """
    with open(path, "rb") as handle:
        content = handle.read()
    crlf_count = content.count(b"\r\n")  # CRLF 行数
    lf_count = content.count(b"\n") - crlf_count  # 纯 LF 行数（扣掉 CRLF 里的那个 LF）
    if crlf_count and not lf_count:
        return "CRLF"
    if lf_count and not crlf_count:
        return "LF"
    if crlf_count and lf_count:
        return "MIXED"
    return "NONE"


def _manifest_key(file_name: str) -> str:
    """把文件名折算成 BOM manifest 的键。

    功能：剥掉 `.csv` 与尾部 `_YYYYMMDD` / `_latest`，剩下的就是数据集名
        （`moneyflow_20261204.csv` → `moneyflow`）。

    参数：
        file_name: 文件名（不含目录）。

    返回：
        manifest 键。

    异常：无。

    副作用：无（纯函数）。
    """
    stem = file_name[:-4] if file_name.lower().endswith(".csv") else file_name
    return _MANIFEST_KEY_RE.sub("", stem)


def _check_meta_generated_at(
    result: CheckResult,
    label: str,
    meta: dict[str, Any],
    day_path: Path,
) -> None:
    """校验某份 meta 的 `generated_at` 不早于对应 CSV 的 mtime。

    功能：防「csv 重写、meta 时间不动」——那种情况下 md5 会变但时间戳看着正常，
        只有把两个时间摆在一起比才看得出来。容差 120 秒（旧脚本口径）。

    参数：
        result: 累积结果，通过项与失败项都写这里。
        label: 数据集标签，用于消息。
        meta: 已解析的 meta 字典。
        day_path: 对应的当日 CSV。

    返回：无。

    异常：无（内部捕获全部异常并转成 FAIL，与旧脚本行为一致）。

    副作用：向 `result` 追加一条通过项或失败项。
    """
    try:
        generated = _parse_meta_time(meta.get("generated_at"))  # meta 自报的生成时间
        csv_mtime = datetime.fromtimestamp(
            day_path.stat().st_mtime
        ).astimezone()  # 文件实际落盘时间
        if generated is None:
            # 旧脚本此处不报 FAIL：`generated_at` 缺失/非法由 5.5 的全量 meta 时间扫描统一兜，
            # 这里再报一次会让同一条故障计两次 FAIL。原样保留，不改。
            return
        lag = (csv_mtime - generated).total_seconds()  # 正数表示 meta 早于 csv
        if lag > META_LAG_TOLERANCE_SEC:
            result.failures.append(
                f"{label} meta.generated_at={meta.get('generated_at')} "
                f"早于 csv mtime={csv_mtime.strftime('%Y-%m-%dT%H:%M:%S')}（落后 {int(lag)} 秒）"
            )
        else:
            result.passed.append(
                f"{label} 时间戳 PASS（meta ≥ csv mtime，差 {lag:.0f}s）"
            )
    except Exception as err:  # noqa: BLE001 — 旧脚本同款兜底：时间戳断言自身异常也算 FAIL
        result.failures.append(f"{label} 时间戳断言异常 {err}")


def _check_dataset(
    result: CheckResult,
    label: str,
    subdir: str,
    prefix: str,
    hub_root: Path,
) -> list[dict[str, str]] | None:
    """校验一类数据集的当日份、latest、meta 与代码唯一性。

    功能：对应旧脚本 `table()`。缺当日份一律 FAIL，**没有任何「退回 latest」的路径**——
        2026-12-03 的开关让 `pct_local` 断档两天而三轮验收全过，此后该开关被删，
        本模块不重新引入。

    参数：
        result: 累积结果。
        label: 数据集标签（中文，写进消息与 ok 行）。
        subdir: `data_hub/` 下的子目录名。
        prefix: 文件名前缀。
        hub_root: 派生层根目录。

    返回：
        当日份的全部行；当日份缺失时返回 None（后续依赖它的校验跳过）。

    异常：无（缺文件、meta 坏都转成 FAIL 消息）。

    副作用：向 `result` 追加明细。
    """
    compact = _compact(result.as_of)  # 文件名用的紧凑日期
    expected_as_of = result.as_of.isoformat()  # meta 里比对的带横线日期
    directory = hub_root / subdir
    day_path = directory / f"{prefix}_{compact}.csv"  # 当日份
    latest_path = directory / f"{prefix}{LATEST_SUFFIX}"  # 滚动 latest
    meta_path = directory / f"{prefix}_{compact}.meta.json"  # 当日 meta

    if not day_path.is_file():
        result.failures.append(f"{label} 缺当日份 {day_path}（不允许退回 latest）")
        return None

    rows = _read_rows(day_path)
    codes = (
        [row["code"] for row in rows] if rows and "code" in rows[0] else []
    )  # 池内代码
    if codes and len(set(codes)) != len(codes):
        result.failures.append(f"{label} 代码重复")

    if not latest_path.is_file():
        result.failures.append(f"{label} 缺 latest")
    elif _md5_of(day_path) != _md5_of(latest_path):
        result.failures.append(f"{label} latest md5 不一致")

    if not meta_path.is_file():
        result.failures.append(f"{label} 缺 meta")
    else:
        meta = _load_json(meta_path)
        if not isinstance(meta, dict):
            result.failures.append(f"{label} meta 不是 JSON 对象")
        else:
            _check_meta_generated_at(result, label, meta, day_path)
            if meta.get("as_of") != expected_as_of:
                result.failures.append(
                    f"{label} meta as_of={meta.get('as_of')} ≠ {expected_as_of}"
                )

    result.passed.append(f"{label} rows={len(rows)} md5={_md5_of(day_path)}")
    return rows


def _check_column_contracts(
    result: CheckResult,
    indicators_rows: list[dict[str, str]] | None,
    valuation_rows: list[dict[str, str]] | None,
    moneyflow_rows: list[dict[str, str]] | None,
) -> None:
    """校验财务、估值、资金流三张表的列数与关键列。

    功能：对应旧脚本的三段列数检查。资金流允许 13/15/21 三种历史列数（列数随口径
        演进而增，历史份不追改）；21 列时必须齐 wind_ 六列；两个状态列必须存在且
        取值只能取 `real` / `zero_unverified` / `missing` 三值。

    参数：
        result: 累积结果。
        indicators_rows: 财务当日份行；None 表示缺档，跳过。
        valuation_rows: 估值当日份行；None 表示缺档，跳过。
        moneyflow_rows: 资金流当日份行；None 表示缺档，跳过。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项。
    """
    if indicators_rows and len(indicators_rows[0]) != INDICATORS_COLUMN_COUNT:
        result.failures.append(
            f"financial 列数={len(indicators_rows[0])} ≠ {INDICATORS_COLUMN_COUNT}"
        )
    if valuation_rows and len(valuation_rows[0]) != VALUATION_COLUMN_COUNT:
        result.failures.append(
            f"valuation 列数={len(valuation_rows[0])} ≠ {VALUATION_COLUMN_COUNT}"
        )
    if not moneyflow_rows:
        return

    moneyflow_columns = len(moneyflow_rows[0])  # 资金流当日份列数
    if moneyflow_columns not in MONEYFLOW_ALLOWED_COLUMN_COUNTS:
        result.failures.append(
            f"moneyflow 列数={moneyflow_columns} 不在允许值 13/15/21 内"
        )
    if moneyflow_columns == 21:
        header = moneyflow_rows[0]
        for column in MONEYFLOW_WIND_COLUMNS:
            if column not in header:
                result.failures.append(f"moneyflow 列数=21 但缺 wind_ 列 {column}")

    for column in MONEYFLOW_STATUS_COLUMNS:
        if column not in moneyflow_rows[0]:
            result.failures.append(f"moneyflow 缺状态位列 {column}")
            continue
        illegal = [
            row["code"]
            for row in moneyflow_rows
            if str(row.get(column) or "") not in contracts.MONEYFLOW_STATUS_VALUES
        ]
        if illegal:
            result.failures.append(
                f"moneyflow {column} 取值非法 {len(illegal)} 行（例 {illegal[:3]}）"
            )


def _check_price_reconcile(
    result: CheckResult,
    snapshot_rows: list[dict[str, str]] | None,
    price_index_rows: list[dict[str, str]] | None,
) -> None:
    """全量对账：快照末价 vs 行情索引 `last_close`。

    功能：逐只比对（不止抽样），容差 0.5%。对账缺一侧（停牌/新股）只记 note——
        那种情况两边本来就该有一边为空，判 FAIL 会天天误报。

    参数：
        result: 累积结果，写 `mismatch` 与通过/提示项。
        snapshot_rows: 收盘快照当日份行。
        price_index_rows: 行情索引当日份行。

    返回：无。

    异常：无。

    副作用：向 `result` 写 `mismatch` 与明细。
    """
    if not snapshot_rows or not price_index_rows:
        return

    index_by_code = {row["code"]: row for row in price_index_rows}  # 索引侧按代码建表
    mismatch = 0  # 超容差只数
    compared = 0  # 实际比到的只数
    missing: list[str] = []  # 缺一侧的只数
    for snapshot_row in snapshot_rows:
        code = snapshot_row["code"]
        index_row = index_by_code.get(code)
        if index_row is None or not index_row.get("last_close"):
            missing.append(code)
            continue
        try:
            snapshot_last = float(snapshot_row["last"])  # 快照末价
            index_last = float(index_row["last_close"])  # 索引末收
        except (TypeError, ValueError):
            missing.append(code)
            continue
        if index_last:
            compared += 1
            if abs(snapshot_last - index_last) / index_last * 100 > PRICE_TOLERANCE_PCT:
                mismatch += 1

    result.mismatch = mismatch
    if mismatch:
        result.failures.append(f"价对账 mismatch={mismatch}/{compared}")
    else:
        result.passed.append(
            f"价对账 compared={compared} mismatch=0 tol={PRICE_TOLERANCE_PCT:.1f}%"
        )
    if missing:
        result.notes.append(f"对账缺一侧 {len(missing)} 只（停牌/新股）")


def _check_optional_tables(result: CheckResult, hub_root: Path) -> None:
    """检查事件层与政策层的当日份（可选数据集）。

    功能：缺文件只记 note，不判 FAIL——这三类是稀疏数据，断言当日必有会让
        12-04 这类日子整轮 FAIL，而缺它们不影响任何判据。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加通过项或提示项。
    """
    compact = _compact(result.as_of)
    for label, subdir, prefix in OPTIONAL_TABLE_SPECS:
        path = hub_root / subdir / f"{prefix}_{compact}.csv"
        if path.is_file():
            result.passed.append(f"{label} rows={len(_read_rows(path))}")
        else:
            result.notes.append(f"{label} 当日无文件")


def _check_latest_bytes(result: CheckResult, hub_root: Path) -> None:
    """校验 `_latest` 与当日份逐字节相等（旧脚本 5.8）。

    功能：防「文本重写把 CRLF 折成 LF」——内容一样但 md5 不等，会毁掉「md5 全等」
        这条验收口径。只比两边的字节，不比解析后的值。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项或通过项。
    """
    compact = _compact(result.as_of)
    bad_pairs: list[str] = []  # 不一致的份
    total_pairs = 0  # 实际比到的组数
    for latest_path in sorted(hub_root.glob(f"**/*{LATEST_SUFFIX}")):
        day_name = latest_path.name.replace(LATEST_SUFFIX, f"_{compact}.csv")
        day_path = latest_path.with_name(day_name)
        if not day_path.is_file():
            continue
        total_pairs += 1
        day_bytes = day_path.read_bytes()
        latest_bytes = latest_path.read_bytes()
        if day_bytes != latest_bytes:
            bad_pairs.append(
                f"{day_name}(day {_md5_of(day_path)}/{len(day_bytes)}B "
                f"vs latest {_md5_of(latest_path)}/{len(latest_bytes)}B)"
            )
    if bad_pairs:
        for pair in bad_pairs:
            result.failures.append(f"latest 与当日份不是同一份字节 {pair}")
    else:
        result.passed.append(f"latest 与当日份逐字节一致 {total_pairs} 组")


def _is_today_csv(path: Path, compact: str) -> bool:
    """判断一份 CSV 是否属于当前 as_of 的「当日份」。

    功能：日期段等于 as_of 的 `前缀_YYYYMMDD.csv` 算当日份；`*_latest.csv`
        只有在其同目录同日份 `前缀_<compact>.csv` 真实存在时才随同纳入，
        避免历史 legacy 遗留的 `audit_latest.csv` 等（本仓已不生产、无同日份）
        被误当当日份与当日产物混比。

    参数：
        path: CSV 文件路径。
        compact: as_of 的紧凑八位日期。

    返回：是否属于当日份。

    异常：无。

    副作用：只读文件系统（查同日份是否存在）。
    """
    day_suffix = _DAY_SUFFIX_TEMPLATE.format(compact=compact)
    if path.name.endswith(LATEST_SUFFIX):
        # 只去掉末尾的 `_latest.csv` 再拼当日后缀，避免中段恰含 `_latest` 时被全量替换
        day_name = path.name[: -len(LATEST_SUFFIX)] + day_suffix
        return path.with_name(day_name).is_file()
    return day_suffix in path.name


def _check_line_endings(result: CheckResult, hub_root: Path) -> None:
    """校验当日份 CSV 的行尾风格一致（旧脚本 5.9）。

    功能：历史份不追改（按 as_of 分文件的规矩，已交付的历史不重写），故只比当日份
        与 `_latest`；历史份若与当日不同，只记 note 说明「不追改」。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项、通过项或提示项。
    """
    compact = _compact(result.as_of)
    today_tags: dict[str, list[str]] = {}  # 当日份：行尾标签 → 文件名列表
    history_tags: dict[str, list[str]] = {}  # 历史份：行尾标签 → 文件名列表
    for path in sorted(hub_root.glob("**/*.csv")):
        name = path.name
        is_today = _is_today_csv(path, compact)
        bucket = today_tags if is_today else history_tags
        bucket.setdefault(_line_ending_tag(path), []).append(name)

    if len(today_tags) > 1:
        detail = "；".join(
            f"{tag}={len(names)}({names[0]})" for tag, names in today_tags.items()
        )
        result.failures.append(f"当日 CSV 行尾风格不一致：{detail}")
    elif today_tags:
        tag = next(iter(today_tags))
        result.passed.append(f"当日 CSV 行尾一致 {tag}（{len(today_tags[tag])} 份）")

    if history_tags and len(set(history_tags) | set(today_tags)) > 1:
        result.notes.append(
            "历史份行尾不同（不追改，按 as_of 分文件不重写已交付历史）："
            + "；".join(f"{tag}={len(names)}" for tag, names in history_tags.items())
        )


def _check_bom_manifest(result: CheckResult, hub_root: Path) -> None:
    """校验当日份的 BOM 风格符合 `bom_manifest.json`（旧脚本 5.10）。

    功能：BOM 不统一会让下游 `csv.DictReader` 读出 `\\ufeffcode`，按 `row["code"]`
        取值直接 KeyError。约定记在 manifest 里，这里三方对照：当日份 == latest == 登记值。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项、通过项或提示项。
    """
    compact = _compact(result.as_of)
    manifest_path = hub_root / "bom_manifest.json"
    manifest = _load_json(manifest_path) if manifest_path.is_file() else {}
    if not isinstance(manifest, dict):
        manifest = {}

    bad: list[str] = []  # 偏离约定的份
    unregistered: list[str] = []  # manifest 未登记的数据集
    checked = 0  # 当日份份数
    for path in sorted(hub_root.glob("**/*.csv")):
        name = path.name
        if not _is_today_csv(path, compact):
            continue
        checked += 1
        tag = "BOM" if _has_bom(path) else "noBOM"
        key = _manifest_key(name)
        if key in manifest and manifest[key] != tag:
            bad.append(f"{name}={tag}(约定 {manifest[key]})")
        elif key not in manifest:
            unregistered.append(key)

    for latest_path in sorted(hub_root.glob(f"**/*{LATEST_SUFFIX}")):
        day_path = latest_path.with_name(
            latest_path.name.replace(LATEST_SUFFIX, f"_{compact}.csv")
        )
        if day_path.is_file() and _has_bom(day_path) != _has_bom(latest_path):
            bad.append(f"{day_path.name} 与 {latest_path.name} BOM 不一致")

    if bad:
        result.failures.append("BOM 偏离约定：" + "；".join(bad[:8]))
    else:
        registered = len([key for key in manifest if not key.startswith("_")])
        result.passed.append(
            f"BOM 约定一致 {checked} 份（manifest 登记 {registered} 个数据集）"
        )
    if unregistered:
        result.notes.append(
            "BOM manifest 未登记的新数据集（请跑 build_bom_manifest.py）："
            f"{sorted(set(unregistered))}"
        )


def _check_column_drift(result: CheckResult, hub_root: Path) -> None:
    """校验当日份列数与前一日份完全一致（旧脚本 5.14）。

    功能：12-04 的 universe 曾被误读成「4606 行、st 数都对」的回归，实为
        `build_baseline` 复制的 5 列中间态被 `build_tradable` 补成 6 列前读到——
        「数对但结构错」靠行数与 st 数看不出来，只能比列数。
        合理增列（如 moneyflow 15→21）属结构变更，必须人工显式处理，不静默放过。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项或通过项。
    """
    compact = _compact(result.as_of)
    bad: list[str] = []  # 列数与前一份不符的份
    checked = 0  # 实际比到的份数
    for day_path in sorted(hub_root.glob(f"**/*_{compact}.csv")):
        matched = _DATED_CSV_RE.match(day_path.name)
        if matched is None or matched.group("day") != compact:
            continue
        prefix = matched.group("prefix")  # 数据集前缀
        directory = day_path.parent
        earlier: list[Path] = []  # 同目录同前缀的更早日期份
        for candidate in directory.glob(f"{prefix}_*.csv"):
            candidate_match = _DATED_CSV_RE.match(candidate.name)
            if (
                candidate_match is not None
                and candidate_match.group("prefix") == prefix
                and candidate_match.group("day") < compact
            ):
                earlier.append(candidate)
        if not earlier:
            continue
        previous = max(earlier)  # 最近一份历史份
        day_columns = _column_count(day_path)  # 当日列数
        previous_columns = _column_count(previous)  # 前一份列数
        checked += 1
        if day_columns != previous_columns:
            previous_day = _DATED_CSV_RE.match(previous.name)  # 前一份的日期段
            day_text = matched.group("day")  # 当日日期段（八位紧凑）
            effective_text = contracts.SNAPSHOT_OUTER_INNER_EFFECTIVE_DATE.replace(
                "-", ""
            )  # 2027-01-04 的八位形态
            switch_at_effective = (
                prefix in SNAPSHOT_OUTER_INNER_PREFIXES
                and previous_day is not None
                and day_text == effective_text
                and previous_day.group("day") < effective_text
                and day_columns == previous_columns + SNAPSHOT_ALLOWED_COLUMN_COUNT_STEP
            )  # 2027-01-04 这一次 16→18 / 18→20 的显式放行
            backfill_text = SNAPSHOT_OUTER_INNER_BACKFILL_DAY.replace(
                "-", ""
            )  # 回填份八位形态
            switch_at_backfill = (
                prefix in SNAPSHOT_OUTER_INNER_PREFIXES
                and previous_day is not None
                and day_text == backfill_text
                and previous_day.group("day") < backfill_text
                and day_columns == previous_columns + SNAPSHOT_ALLOWED_COLUMN_COUNT_STEP
            )  # 2026-12-31 回填提前生效份的显式放行（只这一份）
            if switch_at_backfill:
                result.notes.append(
                    f"{day_path.name} 收盘快照外盘/内盘两列回填提前生效：{previous_columns}→"
                    f"{day_columns} 列（2026-12-31 回填提前生效份的显式放行）"
                )
            elif switch_at_effective:
                result.notes.append(
                    f"{day_path.name} 收盘快照加外盘/内盘两列：{previous_columns}→"
                    f"{day_columns} 列（2027-01-04 生效的显式放行）"
                )
            else:
                bad.append(
                    f"{day_path.name} 当日{day_columns}列 vs 前一份{previous.name} {previous_columns}列"
                )
    if bad:
        result.failures.append("当日份列数与前一日不一致：" + "；".join(bad))
    else:
        result.passed.append(f"当日份列数与前一日一致 {checked} 份")


def _header_columns(path: Path) -> list[str]:
    """读一份 CSV 的表头列名（只读第一行）。

    参数：
        path: 目标 CSV。

    返回：
        表头列名列表（按原序）。

    异常：
        OSError: 文件不可读时抛出。
        StopIteration: 空文件时抛出。

    副作用：只读文件。
    """
    with open(path, encoding=CSV_ENCODING, newline="") as handle:
        return next(csv.reader(handle))


def _outer_inner_row_problem(row: dict[str, str]) -> str:
    """判某行外盘/内盘两列是否不过，返回原因文本；过了返回空串。

    功能：停牌行（is_suspended=1）两列必须为空串；非停牌行三列必须都是数值，
        且 |outer_vol + inner_vol - vol| ≤ 100 股（与 BOT check_daily.py 同值）。

    参数：
        row: 一行快照字典（含 outer_vol/inner_vol/vol/is_suspended）。

    返回：
        不过的原因（含代码），过了为空串。

    异常：无（数值不可转按「非数值」处理）。

    副作用：无。
    """
    outer = row.get("outer_vol", "")
    inner = row.get("inner_vol", "")
    code = row.get("code", "")
    if row.get("is_suspended", "") == "1":
        if outer != "" or inner != "":
            return f"{code} 停牌但外盘/内盘非空"
        return ""
    try:
        outer_value = Decimal(outer)
        inner_value = Decimal(inner)
        vol_value = Decimal(row.get("vol", ""))
    except (InvalidOperation, ValueError):
        return f"{code} 外盘/内盘/vol 非数值"
    diff = abs(outer_value + inner_value - vol_value)
    if diff > Decimal(SNAPSHOT_OUTER_INNER_TOLERANCE_SHARES):
        return f"{code} 外盘+内盘 与 vol 差 {diff} 股"
    return ""


def _check_snapshot_outer_inner(result: CheckResult, hub_root: Path) -> None:
    """校验收盘快照两数据集 2027-01-04 起的外盘/内盘两列。

    功能：只对 as_of >= 2027-01-04 的当日份做三项校验（BOT check_daily.py 同款）：
        缺 outer_vol/inner_vol 两列判 FAIL；停牌行两列非空判 FAIL；非停牌行
        |outer+inner-vol| > 100 股判 FAIL（非数值也判 FAIL）。2027-01-04 之前
        的历史份不做这三项。snapshot 与 snapshot_etf 都读「收盘快照」子目录。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项、通过项或 note。
    """
    if result.as_of.isoformat() < contracts.SNAPSHOT_OUTER_INNER_EFFECTIVE_DATE:
        return
    compact = _compact(result.as_of)
    checked_files = 0  # 三项都查到的当日份数量
    bad: list[str] = []  # 行级不过明细（最多 8 条）
    for prefix in SNAPSHOT_OUTER_INNER_PREFIXES:
        path = hub_root / SNAPSHOT_SUBDIR_NAME / f"{prefix}_{compact}.csv"
        if not path.is_file():
            result.notes.append(f"{path.name} 当日份不存在，外盘/内盘校验跳过")
            continue
        header = _header_columns(path)
        absent = [
            column for column in SNAPSHOT_OUTER_INNER_COLUMNS if column not in header
        ]
        if absent:
            result.failures.append(
                f"{path.name} 当日份缺列 {','.join(absent)}（2027-01-04 起必须有）"
            )
            continue
        checked_files += 1
        for row in _read_rows(path):
            problem = _outer_inner_row_problem(row)
            if problem:
                bad.append(f"{path.name} {problem}")
                if len(bad) >= 8:
                    break
    if bad:
        result.failures.append("收盘快照外盘/内盘校验不过：" + "；".join(bad[:8]))
    elif checked_files:
        result.passed.append(
            f"收盘快照外盘/内盘一致 {checked_files} 份（2027-01-04 起）"
        )


def _read_gaps(hub_root: Path, day: date) -> tuple[list[dict[str, Any]], bool]:
    """读当日的 gaps 文件。

    功能：gaps 文件可能是 `{"gaps": [...]}` 也可能是裸数组（历史份两种都有），
        两种都要认；文件不存在或解析失败不算 FAIL（旧脚本记 note）。

    参数：
        hub_root: 派生层根目录。
        day: 目标日期。

    返回：
        (gaps 记录列表, 文件是否存在且可解析)。

    异常：无（解析失败按「不可用」返回）。

    副作用：只读文件。
    """
    path = hub_root / f"gaps_{_compact(day)}.json"
    if not path.is_file():
        return [], False
    try:
        raw = _load_json(path)
    except (OSError, json.JSONDecodeError):
        return [], False
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)], True
    if isinstance(raw, dict):
        records = raw.get("gaps", [])
        if isinstance(records, list):
            return [item for item in records if isinstance(item, dict)], True
    return [], True


def _check_gaps_count(result: CheckResult, hub_root: Path) -> list[dict[str, Any]]:
    """读 gaps 并校验 `count` 与 `len(gaps)` 自洽（旧脚本 5.11）。

    功能：`count` 必须由 `len(gaps)` 现算写出，不许手写；不自洽即 FAIL——
        「meta 自报 7、文件 6」这类跨文件不一致，在其余项全亮时查不出来。

    参数：
        result: 累积结果，写 `gaps`。
        hub_root: 派生层根目录。

    返回：
        gaps 记录列表，供后续「整列空」与「meta 自洽」检查复用。

    异常：无。

    副作用：向 `result` 写 `gaps` 与明细。
    """
    path = hub_root / f"gaps_{_compact(result.as_of)}.json"
    records, usable = _read_gaps(hub_root, result.as_of)
    result.gaps = len(records)

    for record in records:
        result.details.append(
            CheckFinding(
                kind="gap",
                dataset=str(record.get("dataset") or ""),
                code=None,
                field=str(record.get("field") or "") or None,
                missing_reason=str(record.get("missing_reason") or "") or None,
                message=f"当日缺口：{record.get('code', '')} {record.get('field', '')} "
                f"{record.get('error', '')}".strip(),
            )
        )

    if not path.is_file():
        result.notes.append("无 gaps 文件")
        return records
    if not usable:
        result.notes.append("gaps 解析失败")
        return records

    try:
        raw = _load_json(path)
    except (OSError, json.JSONDecodeError) as err:
        result.notes.append(f"gaps count 校验跳过: {err}")
        return records

    if isinstance(raw, dict):
        if "count" not in raw:
            result.notes.append("gaps 缺 count 字段（请由 len(gaps) 写出）")
        elif raw["count"] != len(records):
            result.failures.append(
                f"gaps count 不自洽：count={raw['count']}，实际 gaps 数组 {len(records)} 条"
            )
        else:
            result.passed.append(f"gaps count 自洽（{len(records)} 条）")
    return records


def _check_empty_columns(
    result: CheckResult,
    moneyflow_rows: list[dict[str, str]] | None,
    gaps_records: list[dict[str, Any]],
) -> None:
    """校验资金流整列为空的列必须写进 gaps（旧脚本 5.12）。

    功能：六个窗口列若整列为空，列名必须出现在 gaps 的 `field` 里。列在但全空
        会被下游当成「有数据」，是最难发现的一类口径故障（`fillna(0)` 的同源错误）。

    参数：
        result: 累积结果。
        moneyflow_rows: 资金流当日份行。
        gaps_records: 当日 gaps 记录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项或通过项。
    """
    if not moneyflow_rows:
        return
    gaps_text = " ".join(
        str(record.get("field", "")) + " " + str(record.get("error", ""))
        for record in gaps_records
    )
    header = moneyflow_rows[0]
    undeclared: list[str] = []  # 整列空但未登记进 gaps 的列
    for column in MONEYFLOW_WINDOW_COLUMNS:
        if column not in header:
            continue
        filled = sum(1 for row in moneyflow_rows if str(row.get(column) or "").strip())
        if filled == 0 and column not in gaps_text:
            undeclared.append(column)
    if undeclared:
        result.failures.append(
            f"整列空但未写进 gaps：{'/'.join(undeclared)}（{len(moneyflow_rows)} 行全空）"
        )
    else:
        result.passed.append("资金流整列空的列均已在 gaps 登记")


def _check_meta_gaps_total(
    result: CheckResult,
    hub_root: Path,
    today_gaps_count: int,
) -> None:
    """校验每份 meta 的 `gaps.total_in_file` 等于它自己指向的 gaps 文件条数（旧脚本 5.13）。

    功能：2026-11-20 修正过——旧版一律拿「当日」gaps 的条数去比所有历史 meta，
        历史 meta 指向的是各自的 `gaps_<历史日>.json`，必然不符（误报 2 条）。
        现在优先用 `meta.gaps.file` 定位，缺该字段的老 meta 退回当日文件。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。
        today_gaps_count: 当日 gaps 条数，供缺 `gaps.file` 的老 meta 兜底。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项或通过项。
    """
    bad: list[str] = []  # 不自洽的 meta
    scanned = 0  # 带 total_in_file 的 meta 份数
    length_cache: dict[Path, int | None] = {}  # gaps 文件 → 条数，避免同一文件反复解析

    def gaps_length(relative_name: str) -> int | None:
        """取某个 gaps 文件的条数。

        功能：`meta.gaps.file` 只存文件名，定位时按 basename 在派生层根目录找；
            找不到或不可解析返回 None（调用方据此判 FAIL）。

        参数：
            relative_name: meta 里记录的 gaps 文件名；空串表示缺该字段。

        返回：
            条数；不可用时为 None。

        异常：无。

        副作用：只读文件，结果写入 `length_cache`。
        """
        if not relative_name:
            return today_gaps_count
        path = hub_root / Path(str(relative_name)).name
        if not path.is_file():
            return None
        if path not in length_cache:
            try:
                raw = _load_json(path)
                if isinstance(raw, dict):
                    length_cache[path] = len(raw.get("gaps") or [])
                elif isinstance(raw, list):
                    length_cache[path] = len(raw)
                else:
                    length_cache[path] = None
            except (OSError, json.JSONDecodeError):
                length_cache[path] = None
        return length_cache[path]

    for meta_path in sorted(hub_root.glob("**/*.meta.json")):
        try:
            meta = _load_json(meta_path)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(meta, dict):
            continue
        meta_gaps = meta.get("gaps")
        if not isinstance(meta_gaps, dict) or "total_in_file" not in meta_gaps:
            continue
        scanned += 1
        reported = meta_gaps.get("total_in_file")  # meta 自报的条数
        gaps_file = str(meta_gaps.get("file") or "")  # meta 指向的 gaps 文件
        actual = gaps_length(gaps_file)
        relative = meta_path.relative_to(hub_root)
        if actual is None:
            bad.append(
                f"{relative}（meta={reported}，gaps 文件缺失或不可读：{Path(gaps_file).name}）"
            )
        elif reported != actual:
            bad.append(
                f"{relative}（meta={reported}，文件={actual}，{Path(gaps_file).name}）"
            )
    if bad:
        result.failures.append(
            "meta.gaps.total_in_file 与 gaps 文件条数不符：" + "；".join(bad)
        )
    else:
        result.passed.append(
            f"meta.gaps.total_in_file 与其 gaps 文件一致（{scanned} 份，当日 {today_gaps_count} 条）"
        )


def _check_meta_same_source(result: CheckResult, hub_root: Path) -> None:
    """校验 meta 与 CSV 同源（旧脚本 5.6）。

    功能：`meta.as_of` 必须等于 CSV 里价格实际所属的交易日。做法是以
        `snapshot_latest.csv` 的价格为基准日，逐份带价格列的 latest 比对命中率，
        命中率 ≥95% 的才算「这份是基准日的」，再比 meta——命中率低的（历史文件）
        直接跳过，否则会把所有历史份都误判成不同源。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项、通过项或提示项。
    """
    snapshot_latest = hub_root / "收盘快照" / f"snapshot{LATEST_SUFFIX}"
    snapshot_meta_path = hub_root / "收盘快照" / "snapshot_latest.meta.json"
    if not snapshot_latest.is_file() or not snapshot_meta_path.is_file():
        result.notes.append("meta 同源 跳过：缺 snapshot_latest")
        return

    snapshot_rows = _read_rows(snapshot_latest)
    snapshot_meta = _load_json(snapshot_meta_path)
    base_day = snapshot_meta.get("as_of") if isinstance(snapshot_meta, dict) else None
    last_by_code = {
        row["code"]: row.get("last", "") for row in snapshot_rows
    }  # 基准末价
    checked = 0  # 命中率达标、参与比对的份数

    for latest_path in sorted(hub_root.glob(f"**/*{LATEST_SUFFIX}")):
        rows = _read_rows(latest_path)
        if not rows or "code" not in rows[0]:
            continue
        price_column = (
            "close" if "close" in rows[0] else ("last" if "last" in rows[0] else None)
        )
        if price_column is None:
            continue
        hit = 0  # 与基准末价相等的只数
        total = 0  # 两边都有值的只数
        for row in rows:
            value = (row.get(price_column) or "").strip()
            reference = (last_by_code.get(row["code"]) or "").strip()
            if not value or not reference:
                continue
            try:
                numeric_value = float(value)
                numeric_reference = float(reference)
            except ValueError:
                continue
            total += 1
            if abs(numeric_value - numeric_reference) <= max(
                0.005, abs(numeric_reference) * 0.001
            ):
                hit += 1
        if not total or hit / total < 0.95:
            continue  # 价格不是基准日的（如历史文件），跳过
        checked += 1
        meta_path = latest_path.with_suffix(".meta.json")
        if not meta_path.is_file():
            result.failures.append(f"meta 同源 {latest_path.name} 缺 meta")
            continue
        meta = _load_json(meta_path)
        meta_as_of = meta.get("as_of") if isinstance(meta, dict) else None
        if meta_as_of != base_day:
            result.failures.append(
                f"meta 与 csv 不同源 {latest_path.name}：meta.as_of={meta_as_of}，"
                f"csv 价格={base_day}（{hit}/{total} 命中）"
            )

    compact = _compact(result.as_of)
    for day_meta_path in sorted(hub_root.glob(f"**/*_{compact}.meta.json")):
        latest_meta_path = day_meta_path.with_name(
            day_meta_path.name.replace(f"_{compact}.meta.json", "_latest.meta.json")
        )
        if not latest_meta_path.is_file():
            continue
        day_meta = _load_json(day_meta_path)
        latest_meta = _load_json(latest_meta_path)
        day_as_of = day_meta.get("as_of") if isinstance(day_meta, dict) else None
        latest_as_of = (
            latest_meta.get("as_of") if isinstance(latest_meta, dict) else None
        )
        if day_as_of != latest_as_of:
            result.failures.append(
                f"meta 不同源 {day_meta_path.name} vs latest：{day_as_of} ≠ {latest_as_of}"
            )

    result.passed.append(
        f"meta 同源 校验 {checked} 份带价格列的 latest（基准日 {base_day}）"
    )


def _check_meta_times(result: CheckResult, hub_root: Path) -> None:
    """校验全部 meta 的 `generated_at` 不是未来时间、不晚于自身 mtime（旧脚本 5.5）。

    功能：全量扫所有 `.meta.json`（不止当日），因为「未来时间」这种错误一旦写进
        历史份就永久错下去，只查当日发现不了。

    参数：
        result: 累积结果。
        hub_root: 派生层根目录。

    返回：无。

    异常：无。

    副作用：向 `result` 追加失败项或通过项。
    """
    now = datetime.now().astimezone()  # 当前本机时间（带时区）
    bad: list[str] = []  # 异常份
    scanned = 0  # 扫到的 meta 份数
    for meta_path in sorted(hub_root.glob("**/*.meta.json")):
        scanned += 1
        name = meta_path.name
        try:
            meta = _load_json(meta_path)
        except (OSError, json.JSONDecodeError):
            bad.append(f"{name} 解析失败")
            continue
        generated_text = meta.get("generated_at") if isinstance(meta, dict) else None
        if not generated_text:
            bad.append(f"{name} 缺 generated_at")
            continue
        generated = _parse_meta_time(generated_text)
        meta_mtime = datetime.fromtimestamp(meta_path.stat().st_mtime).astimezone()
        if generated is None:
            bad.append(f"{name} 非法 {generated_text!r}")
        elif (generated - now).total_seconds() > META_FUTURE_TOLERANCE_SEC:
            bad.append(f"{name} 未来时间 {generated_text}")
        elif (generated - meta_mtime).total_seconds() > META_LAG_TOLERANCE_SEC:
            bad.append(f"{name} 晚于 mtime")
    if bad:
        result.failures.append(
            f"meta 时间 {len(bad)}/{scanned} 异常：{'; '.join(bad[:4])}"
        )
    else:
        result.passed.append(f"meta 时间 扫描 {scanned} 个全部合规（无未来时间）")


def _check_details_balance(result: CheckResult) -> None:
    """断言 `len(details) == fail + gaps`。

    功能：契约 D.5.2 把这条列为**硬判据**（「实现时必须断言」）。它是自洽检查：
        若某个 FAIL 忘了配明细，或某条 gap 被漏记，这里立刻炸，而不是等到下游
        按 details 数明细时才发现对不上。

    参数：
        result: 已完成全部检查的结果。

    返回：无。

    异常：
        AssertionError: 明细条数与 `fail + gaps` 不等时抛出。这是实现缺陷，
            不是数据问题，故用断言而不是记 FAIL。

    副作用：无。
    """
    assert len(result.details) == result.fail + result.gaps, (
        f"details 条数 {len(result.details)} ≠ fail({result.fail}) + gaps({result.gaps})，"
        "契约 D.5.2 要求两者恒等"
    )


def gate_enabled() -> bool:
    """判断程序门禁是否启用。

    功能：
        G-03 `gate` 键的唯一裁决点：读 `config.source_of("gate")`，
        只有 `program` 才允许调用 `run_check`；`legacy` 及缺失回落一律视为停用。

    参数：无。

    返回：
        `True` 表示启用程序门禁，`False` 表示走 legacy 跳过路径。

    异常：无。

    副作用：只读 `switches.json`，不写任何文件。
    """
    return config.source_of("gate") == "program"


def run_check(as_of: date, hub_root: Path | None = None) -> CheckResult:
    """跑一遍全部十项门禁。

    功能：按旧脚本的执行顺序逐项校验，产出摘要与明细。顺序本身不影响计数，
        但保留顺序能让「新实现 vs 旧脚本」的 ok/BAD 行逐行对照，便于验收。

        十项与旧脚本的对应：
        ①文件存在 → `_check_dataset`（八类逐份）
        ②代码不重 → `_check_dataset`
        ③latest md5 → `_check_dataset` 与 `_check_latest_bytes`（逐字节）
        ④meta as_of → `_check_dataset`
        ⑤generated_at 不晚于 CSV mtime → `_check_meta_generated_at` 与 `_check_meta_times`
        ⑥列数契约 → `_check_column_contracts` 与 `_check_column_drift`
        ⑦价对账 → `_check_price_reconcile`
        ⑧行尾/BOM → `_check_line_endings` 与 `_check_bom_manifest`
        ⑨gaps 自洽 → `_check_gaps_count` 与 `_check_meta_gaps_total`
        ⑩整列空必须在 gaps → `_check_empty_columns`

    参数：
        as_of: 校验日（已由 CLI 入口归一化的 `date`）。
        hub_root: 派生层根目录；None 时取 `config.hub_root()`（按 hub 开关
            裁决 legacy=只读区 / program=data/hub）。测试要指向临时夹具目录，
            故留这个口子。

    返回：
        校验结果；`is_ok` 即契约的验收结论。

    异常：
        AssertionError: 明细条数与 `fail + gaps` 不等（实现缺陷）。

    副作用：
        只读磁盘，不写任何文件。
    """
    root = config.hub_root() if hub_root is None else hub_root
    result = CheckResult(as_of=as_of)

    dataset_rows: dict[str, list[dict[str, str]] | None] = {}  # 数据集标签 → 当日份行
    for label, subdir, prefix in REQUIRED_TABLE_SPECS:
        dataset_rows[label] = _check_dataset(result, label, subdir, prefix, root)

    _check_column_contracts(
        result,
        dataset_rows.get("财务"),
        dataset_rows.get("估值"),
        dataset_rows.get("资金流"),
    )
    _check_price_reconcile(
        result, dataset_rows.get("收盘快照"), dataset_rows.get("行情索引")
    )
    _check_optional_tables(result, root)
    _check_latest_bytes(result, root)
    _check_line_endings(result, root)
    _check_bom_manifest(result, root)
    _check_column_drift(result, root)
    _check_snapshot_outer_inner(result, root)

    universe_rows = dataset_rows.get("标的池")
    result.rows = len(universe_rows) if universe_rows else 0

    gaps_records = _check_gaps_count(result, root)
    _check_empty_columns(result, dataset_rows.get("资金流"), gaps_records)
    _check_meta_gaps_total(result, root, result.gaps)
    _check_meta_same_source(result, root)
    _check_meta_times(result, root)

    for message in result.failures:
        result.details.append(CheckFinding(kind="mismatch", message=message))
    _check_details_balance(result)
    return result

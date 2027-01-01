"""CSV 读取层：全仓库读写 CSV 的唯一入口。

功能：
    统一编码、统一列校验、统一错误口径。规范与契约（`csv-contracts.md` §二）
    要求所有 CSV 读取必须经本模块，内部固定 `encoding='utf-8-sig'`——BOM 风格在
    各数据集之间并不统一（`moneyflow` 带 BOM、`snapshot` 不带、`price_index_latest`
    带），用裸 `open(path, 'r')` 读会把 BOM 当成列名首字符，导致「列对不上」这种
    极难定位的故障。

为什么值一律保持字符串：
    金额与价格必须由 `stockgroup/data/money.py` 的 `yuan_to_cents()` 转整数分，
    而它们从 CSV 里出来是 `'12.1900'` 这样的十进制字面量。一旦在读取层私自
    `float()`，`2.675` 这类值会先被 IEEE 754 污染成 `2.67499999...`，再走
    `ROUND_HALF_UP` 就会舍错（规范 3.2-11 明令禁 float 参与金额运算）。
    所以本模块只做「字符串进、字符串出」，不猜测任何列的类型。

参数：
    见各函数签名。

返回：
    见各函数签名。

异常：
    `ContractError`: CSV 列名、列数或行结构不符合契约时抛出。它继承
    `GateFailure`，语义正是「数据在但结构不对」，由 `cli.main()` 翻成退出码 2。

副作用：
    只读文件，不写任何东西。

依据：
    `specs/001-stockgroup-pipeline/contracts/csv-contracts.md` §二（BOM 与读取
    约束）、§3.1（`trade_data/daily|etf|index/<code>.csv` 结构）；
    `contracts/coding-standard-compliance.md` 第 95 行（显式 `encoding`、禁字符串拼路径）。
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import TYPE_CHECKING

from stockgroup import config
from stockgroup.errors import ContractError

if TYPE_CHECKING:  # 类型检查期才需要，运行时零开销
    from collections.abc import Iterator, Sequence

# 统一编码：utf-8-sig 会自动吞掉可能存在的 BOM，也能正常读无 BOM 的文件
CSV_ENCODING: str = "utf-8-sig"

# 单只 K 线 CSV 的列契约，逐字取自 csv-contracts.md §3.1「daily/<code>.csv」
# 注意 trade_data 里的 K 线是 6 列，且没有 BOM；它是唯一没有日期后缀的数据集
KLINE_COLUMNS: tuple[str, ...] = ("date", "open", "high", "low", "close", "vol")

# 三个 K 线子目录名，同时也是 bar 表 kind 列的取值域
KLINE_KINDS: tuple[str, ...] = ("daily", "etf", "index")

# K 线 CSV 里必须逐字匹配的日期形状；格式不对的行计为坏行，不做「尽力解析」
_KLINE_DATE_LENGTH: int = 10


def dataset_dir(kind: str) -> Path:
    """给出某个 K 线类别的源目录。

    功能：
        把 `kind` 映射到 `trade_data/<kind>/`。`kind` 只接受
        `daily` / `etf` / `index` 三个值，其他一律报契约错——写错目录名会让
        「文件数 0」被误读成「今天没数据」，白白浪费一次抓数。

    参数：
        kind: 类别名，取值见 `KLINE_KINDS`。

    返回：
        该类别目录的绝对路径。

    异常：
        `ContractError`: `kind` 不在 `KLINE_KINDS` 内。

    副作用：无。
    """
    if kind not in KLINE_KINDS:
        raise ContractError(f"K 线类别只能是 {'/'.join(KLINE_KINDS)}，收到 {kind!r}")
    return config.TRADE_DATA_DIR / kind


def kline_path(kind: str, code: str) -> Path:
    """给出单只证券的 K 线 CSV 路径。

    功能：
        用 `pathlib` 拼路径，不用字符串拼接（规范 3.2-13）。

    参数：
        kind: 类别名，`daily` / `etf` / `index`。
        code: 6 位证券代码，如 `'600941'`。

    返回：
        `<trade_data>/<kind>/<code>.csv`。

    异常：
        `ContractError`: `kind` 非法或 `code` 不是 6 位数字。

    副作用：无。
    """
    if len(code) != 6 or not code.isdigit():
        raise ContractError(f"证券代码必须是 6 位数字，收到 {code!r}")
    return dataset_dir(kind) / f"{code}.csv"


def list_kline_codes(kind: str) -> list[str]:
    """列出某个类别目录下的全部证券代码。

    功能：
        只认 `.csv` 后缀，按代码升序返回，便于输出可复现（文件系统枚举顺序
        在不同机器上不一致，会让同样的数据跑出不同的日志顺序）。

    参数：
        kind: 类别名，`daily` / `etf` / `index`。

    返回：
        6 位代码字符串列表；目录不存在时返回空列表（由调用方判「没数据」）。

    异常：
        `ContractError`: `kind` 非法。

    副作用：无，只读目录。
    """
    directory = dataset_dir(kind)
    if not directory.is_dir():
        return []
    return sorted(item.stem for item in directory.glob("*.csv") if item.stem.isdigit())


def validate_columns(
    actual: Sequence[str], expected: Sequence[str], label: str
) -> None:
    """逐字比对列名与列数，不符即抛契约错。

    功能：
        既比列数也比顺序与拼写。历史事故里出现过的正是「列数对、含义错」：
        `universe.csv` 被误读成 6 列中间态，行数与 ST 数全都看着对，实际结构
        已经错了（`csv-contracts.md:29` 记的 5.14 项）。因此这里不接受子集匹配。

    参数：
        actual: 文件里读到的列名。
        expected: 契约要求的列名。
        label: 出错时用于定位的文件标识（相对路径即可）。

    返回：
        无。校验通过即正常返回。

    异常：
        `ContractError`: 列数或列名不一致，消息里同时给出期望与实际的完整列清单。

    副作用：无。
    """
    if tuple(actual) == tuple(expected):
        return
    raise ContractError(
        f"{label} 列契约不符：期望 {len(expected)} 列：{list(expected)}；"
        f"实际 {len(actual)} 列：{list(actual)}"
    )


def validate_columns_any(
    actual: Sequence[str], variants: Sequence[Sequence[str]], label: str
) -> tuple[str, ...]:
    """校验列名是否逐字等于任一份登记形态，命中即返回该形态。

    功能：用于「一个数据集有两种合法列形」的场景（如收盘快照 2027-01-04 前
        16 列、之后 18 列）。**逐字整表比对**每一份登记形态，列数、列名、列序
        都要完全相等才算命中；19 列、列序错、未知列都不命中，仍抛契约错，
        不放开成子集匹配。

    参数：
        actual: 文件里读到的列名。
        variants: 合法的列形态清单（每项是一份完整列名元组）。
        label: 出错时用于定位的文件标识。

    返回：
        命中的那一份列名元组。

    异常：
        ContractError: 不逐字等于任何一份登记形态。

    副作用：无。
    """
    for expected in variants:
        if tuple(actual) == tuple(expected):
            return tuple(expected)
    raise ContractError(
        f"{label} 列契约不符：期望以下任一形态 {[list(v) for v in variants]}；"
        f"实际 {len(actual)} 列：{list(actual)}"
    )


def read_header(csv_path: Path) -> tuple[str, ...]:
    """只读表头，用于灌库前的结构预检。

    功能：
        一次只读一行，避免为了「看一眼列名」把整份文件读进来。

    参数：
        csv_path: CSV 文件路径。

    返回：
        列名元组，已去掉 BOM。

    异常：
        `ContractError`: 文件不存在或空文件。

    副作用：
        打开并读取该文件。
    """
    if not csv_path.is_file():
        raise ContractError(f"CSV 文件不存在：{csv_path}")
    # 本仓库唯一允许直接 open 的 CSV 位置：业务代码一律经本模块读 .csv
    with open(csv_path, encoding=CSV_ENCODING, newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
    if not header:
        raise ContractError(f"CSV 文件没有表头：{csv_path}")
    return tuple(header)


def iter_rows(csv_path: Path, expected_columns: Sequence[str]) -> Iterator[list[str]]:
    """逐行产出 CSV 数据行（表头已跳过并校验）。

    功能：
        灌库时按行流式消费，不把 60 万行的文件整体读进内存。值一律保持
        字符串，不做任何类型猜测；空行（全字段为空）跳过，不算坏行。

    参数：
        csv_path: CSV 文件路径。
        expected_columns: 契约要求的列名，用于表头校验。

    返回：
        迭代器，每项是一条数据行的字段列表（长度恒等于 `len(expected_columns)`）。

    异常：
        `ContractError`: 文件不存在、没有表头，或列名不符。

    副作用：
        打开并按需读取该文件。
    """
    if not csv_path.is_file():
        raise ContractError(f"CSV 文件不存在：{csv_path}")
    # 本仓库唯一允许直接 open 的 CSV 位置：业务代码一律经本模块读 .csv
    with open(csv_path, encoding=CSV_ENCODING, newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if not header:
            raise ContractError(f"CSV 文件没有表头：{csv_path}")
        validate_columns(header, expected_columns, str(csv_path))
        width = len(expected_columns)
        for row in reader:
            if not row or (width == 1 and not row[0].strip()):
                continue
            yield row


def read_csv(
    csv_path: Path, expected_columns: Sequence[str] | None = None
) -> list[dict[str, str]]:
    """把单份 CSV 读成 `list[dict[str, str]]`。

    功能：
        契约要求的标准读取接口：键是列名，值一律是原始字符串（含空串），
        不转数字、不 trim、不 fillna。列校验收到的 `expected_columns`；
        不传时用文件自身的表头，仅用于探查，正式读取都应显式传契约列。

    参数：
        csv_path: CSV 文件路径。
        expected_columns: 契约要求的列名；None 表示用文件表头做键。

    返回：
        行字典列表，顺序与文件一致。

    异常：
        `ContractError`: 文件不存在、没有表头，或列名与契约不符。

    副作用：
        打开并读取该文件。
    """
    if expected_columns is None:
        header = read_header(csv_path)
        columns = list(header)
    else:
        columns = list(expected_columns)
    result: list[dict[str, str]] = []
    for row in iter_rows(csv_path, columns):
        if len(row) != len(columns):
            raise ContractError(
                f"{csv_path} 数据行字段数不符：期望 {len(columns)} 个字段，实际 {len(row)} 个：{row}"
            )
        result.append(dict(zip(columns, row, strict=True)))
    return result


def read_csv_any(
    csv_path: Path, variants: Sequence[Sequence[str]]
) -> list[dict[str, str]]:
    """把单份 CSV 按「多种登记形态之一」读成 `list[dict[str, str]]`。

    功能：表头必须逐字等于 `variants` 中的某一份（列数、列名、列序全等），
        否则抛契约错；读到哪一份就用哪一份的列名做键。用于收盘快照这类
        「新旧两种形态并存」的数据集，历史份与新份都能读，未知列仍被拒。

    参数：
        csv_path: CSV 文件路径。
        variants: 合法的列形态清单。

    返回：
        行字典列表，顺序与文件一致；新形态的键比旧形态多出末尾两列。

    异常：
        ContractError: 文件不存在、没有表头、列不符任何形态或数据行字段数不符。

    副作用：
        打开并读取该文件。
    """
    if not csv_path.is_file():
        raise ContractError(f"CSV 文件不存在：{csv_path}")
    # 本仓库唯一允许直接 open 的 CSV 位置：业务代码一律经本模块读 .csv
    with open(csv_path, encoding=CSV_ENCODING, newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if not header:
            raise ContractError(f"CSV 文件没有表头：{csv_path}")
        columns = validate_columns_any(header, variants, str(csv_path))
        width = len(columns)
        result: list[dict[str, str]] = []
        for row in reader:
            if not row or (width == 1 and not row[0].strip()):
                continue
            if len(row) != width:
                raise ContractError(
                    f"{csv_path} 数据行字段数不符：期望 {width} 个字段，"
                    f"实际 {len(row)} 个：{row}"
                )
            result.append(dict(zip(columns, row, strict=True)))
    return result


def read_kline(kind: str, code: str) -> list[dict[str, str]]:
    """读单只证券的 K 线 CSV。

    功能：
        表头逐字校验为 `date,open,high,low,close,vol`，值保持字符串。价格是
        四位小数（如 `'12.1900'`），交给 `money.yuan_to_cents()` 转分时精度无损。

    参数：
        kind: 类别名，`daily` / `etf` / `index`。
        code: 6 位证券代码。

    返回：
        行字典列表，按文件原序（升序）。

    异常：
        `ContractError`: 路径非法、文件缺失或列契约不符。

    副作用：
        读取该文件。
    """
    return read_csv(kline_path(kind, code), KLINE_COLUMNS)


def is_kline_date(value: str) -> bool:
    """判断一个字符串是否符合 `YYYY-MM-DD` 的基本形状。

    功能：
        只做形状检查（长度与分隔符位置、各位是否数字），不判日历合法性——
        日历校验由 `cli.schema.parse_date()` 统一负责，避免两套真相源。

    参数：
        value: 待检查的字段值。

    返回：
        形状符合返回 True，否则 False。

    异常：无。

    副作用：无。
    """
    if len(value) != _KLINE_DATE_LENGTH:
        return False
    if value[4] != "-" or value[7] != "-":
        return False
    digits = value[:4] + value[5:7] + value[8:]
    return digits.isdigit()

"""`screen=legacy` 正向适配器：旧 Bot `tiered_<d>.json` → 程序两份筛选产物。

功能：
    把只读区旧 Bot 的 `tiered_<YYYYMMDD>.json`（裸数组，4,422 条）按 N-1 定稿
    转换为程序 `screen_<d>.json` 与 `全量明细_<d>.csv`。转换只做字段转写与
    计数复算（档位用程序 `grade()` 复核），不实例化任何筛选器、不改旧产物。

参数：无（由 `run_legacy_screen(args)` 收命名空间）。
返回：`run_legacy_screen` 返回进程退出码 0。
异常：
    `DataMissingError`: 旧 Bot 产物不存在（退 3）。
    `GateFailure`: 产物存在但解析失败 / 必需字段缺失 / 一致性校验不过（退 2）。
副作用：
    成功时写 `OUTPUTS_DIR/<YYYYMMDD>/screen_<YYYYMMDD>.json` 与
    `全量明细_<YYYYMMDD>.csv`；给定 `--detail-csv` 时再写一份副本。失败时零写入。
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NoReturn

from stockgroup import config
from stockgroup.cli.schema import _display_path
from stockgroup.data.contracts import board_price_limit_pct, limit_prices
from stockgroup.errors import DataMissingError, GateFailure
from stockgroup.screener.tier import detail_columns, grade
from stockgroup.screener.types import (
    KNOWN_BOARDS,
    M1_FULL,
    M1_LITE,
    M1_NONE,
    TIER_A,
    TIER_B,
    TIER_C,
    TIER_D,
)

# 四档字面量顺序：与程序 `TIERS` 一致，用于计数与校验
_TIERS: tuple[str, str, str, str] = (TIER_A, TIER_B, TIER_C, TIER_D)
# 金额/价格换算基准：1 元 = 100 分，整数分用 0.01 乘 100 后的整数表示
_CENT_STEP: Decimal = Decimal(1)
# 每条记录必需字段：缺任一即按「必需字段缺失」退 2
_REQUIRED_KEYS: tuple[str, ...] = (
    "code",
    "name",
    "board",
    "close",
    "high",
    "low",
    "prev_close",
    "is_suspended",
    "F",
    "M",
    "P",
    "m1_mode",
    "tier",
    "tier_east",
    "m_pass",
    "m_pass_east",
    "m1_east",
)
# 允许的 m1_mode 取值
_MODES: frozenset[str] = frozenset({M1_FULL, M1_LITE, M1_NONE})
# 程序判据组 F/M/P 的动态键：每组必须齐全且类型正确
_F_KEYS: tuple[str, ...] = ("F1", "F2", "F3", "F4")
_M_KEYS: tuple[str, ...] = ("M1", "M2", "M3")
_P_KEYS: tuple[str, ...] = ("P1", "P2", "P3")


def _fail(message: str) -> NoReturn:
    """抛出带 `screen=legacy` 前缀的门禁失败。"""
    raise GateFailure(f"screen=legacy：{message}")


def _to_decimal(value: Any, what: str) -> Decimal:
    """把 JSON 数值转成有限 Decimal，坏值按门禁失败处理。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        _fail(f"{what} 不是数值：{value!r}")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        _fail(f"{what} 无法解析为数值：{value!r}")
    if not number.is_finite():
        _fail(f"{what} 不是有限数：{value!r}")
    return number


def _money_to_cents_exact(value: Any, what: str) -> int:
    """金额字段乘 100 后必须恰为整数分；多于两位小数按门禁失败处理。"""
    cents = _to_decimal(value, what) * Decimal(100)
    if cents != cents.to_integral_value():
        _fail(f"{what} 不是整数分：{value!r}")
    return int(cents)


def _price_to_cents(value: Any, what: str) -> int:
    """价格字段乘 100 后 ROUND_HALF_UP 到整数分。"""
    cents = _to_decimal(value, what) * Decimal(100)
    return int(cents.quantize(_CENT_STEP, rounding=ROUND_HALF_UP))


def _require_bool(value: Any, what: str) -> bool:
    """校验布尔值；JSON 里只有 true/false 才算合法。"""
    if not isinstance(value, bool):
        _fail(f"{what} 不是布尔值：{value!r}")
    return value


def _require_tri(value: Any, what: str) -> bool | None:
    """校验三态判据值：True / False / None 合法。"""
    if value is None or isinstance(value, bool):
        return value
    _fail(f"{what} 不是布尔或 null：{value!r}")


def _require_group(
    record: dict[str, Any], group: str, keys: tuple[str, ...]
) -> dict[str, Any]:
    """取记录内的 F/M/P 判据字典并校验键齐全。"""
    raw = record.get(group)
    if not isinstance(raw, dict):
        _fail(f"{group} 不是对象")
    for key in keys:
        if key not in raw:
            _fail(f"{group}.{key} 缺失")
    return raw


def _require_key(record: dict[str, Any], key: str, index: int) -> Any:
    """取单条记录的必需键；缺失即门禁失败。"""
    if key not in record:
        _fail(f"第 {index} 条记录缺少字段 {key}")
    return record[key]


def _tri_text(value: bool | None) -> str:
    """三态布尔转 CSV 文本：True→1，False→0，None→空串。"""
    if value is None:
        return ""
    return "1" if value else "0"


def _bool_text(value: bool) -> str:
    """布尔值转 CSV 文本：True→1，False→0。"""
    return "1" if value else "0"


def _load_records(path: Path) -> list[dict[str, Any]]:
    """读取旧 Bot JSON 并校验顶层为对象数组。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
        _fail(f"读取旧 Bot 筛选产物失败：{path}：{err}")
    if not isinstance(raw, list):
        _fail("旧 Bot 筛选产物顶层不是 JSON 数组")
    if not raw:
        _fail("旧 Bot 筛选产物为空数组")
    records: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            _fail(f"第 {index} 条记录不是对象")
        records.append(item)
    return records


def _check_record(
    record: dict[str, Any], index: int
) -> tuple[list[str], dict[str, int], dict[str, int]]:
    """校验并转换一条记录，返回 (CSV 行, main 计数, east 计数)。"""
    # 先校验必需键，后续再按类型取值
    values: dict[str, Any] = {}
    for key in _REQUIRED_KEYS:
        values[key] = _require_key(record, key, index)
    code = values["code"]
    name = values["name"]
    board = values["board"]
    if not isinstance(code, str) or not code:
        _fail(f"第 {index} 条 code 不是非空字符串")
    if not isinstance(name, str) or not name:
        _fail(f"第 {index} 条 name 不是非空字符串")
    if not isinstance(board, str) or not board:
        _fail(f"第 {index} 条 board 不是非空字符串")

    # 价格与收盘价按元转分；涨跌停判定用同一套分口径
    close_cents = _price_to_cents(values["close"], f"第 {index} 条 close")
    high_cents = _price_to_cents(values["high"], f"第 {index} 条 high")
    low_cents = _price_to_cents(values["low"], f"第 {index} 条 low")
    prev_cents = _price_to_cents(values["prev_close"], f"第 {index} 条 prev_close")
    prev_yuan = str(Decimal(prev_cents) / Decimal(100))
    up_yuan, down_yuan = limit_prices(prev_yuan, board_price_limit_pct(board))
    up_cents = int(up_yuan * Decimal(100))
    down_cents = int(down_yuan * Decimal(100))
    # 涨停 = 收在最高价且不低于涨停价；跌停 = 收在最低价且不高于跌停价
    is_limit_up = close_cents == high_cents and close_cents >= up_cents
    is_limit_down = close_cents == low_cents and close_cents <= down_cents

    # 三组判据：F/P 必须布尔，M1 允许 None，M2/M3 必须布尔
    f_group = _require_group(record, "F", _F_KEYS)
    m_group = _require_group(record, "M", _M_KEYS)
    p_group = _require_group(record, "P", _P_KEYS)
    f1 = _require_bool(f_group["F1"], f"第 {index} 条 F.F1")
    f2 = _require_bool(f_group["F2"], f"第 {index} 条 F.F2")
    f3 = _require_bool(f_group["F3"], f"第 {index} 条 F.F3")
    f4 = _require_bool(f_group["F4"], f"第 {index} 条 F.F4")
    m1 = _require_tri(m_group["M1"], f"第 {index} 条 M.M1")
    m2 = _require_bool(m_group["M2"], f"第 {index} 条 M.M2")
    m3 = _require_bool(m_group["M3"], f"第 {index} 条 M.M3")
    p1 = _require_bool(p_group["P1"], f"第 {index} 条 P.P1")
    p2 = _require_bool(p_group["P2"], f"第 {index} 条 P.P2")
    p3 = _require_bool(p_group["P3"], f"第 {index} 条 P.P3")

    mode = values["m1_mode"]
    if mode not in _MODES:
        _fail(f"第 {index} 条 m1_mode 非法：{mode!r}")
    tier_main = values["tier"]
    tier_east = values["tier_east"]
    if tier_main not in _TIERS:
        _fail(f"第 {index} 条 tier 非法：{tier_main!r}")
    if tier_east not in _TIERS:
        _fail(f"第 {index} 条 tier_east 非法：{tier_east!r}")

    # m_pass 由 M1~M3 复算，必须与记录自带值一致（0 不符）
    raw_m_pass = values["m_pass"]
    if isinstance(raw_m_pass, bool) or not isinstance(raw_m_pass, int):
        _fail(f"第 {index} 条 m_pass 不是整数：{raw_m_pass!r}")
    computed_m_pass = int(m1 is True) + int(m2) + int(m3)
    if computed_m_pass != raw_m_pass:
        _fail(f"第 {index} 条 m_pass 不一致：记录 {raw_m_pass}，复算 {computed_m_pass}")
    raw_m_pass_east = values["m_pass_east"]
    if isinstance(raw_m_pass_east, bool) or not isinstance(raw_m_pass_east, int):
        _fail(f"第 {index} 条 m_pass_east 不是整数：{raw_m_pass_east!r}")
    raw_m1_east = values["m1_east"]
    if raw_m1_east is None or isinstance(raw_m1_east, bool):
        m1_east: bool | None = raw_m1_east
    elif isinstance(raw_m1_east, int) and raw_m1_east in (0, 1):
        # 附录实测：m1_east 为 null 或 int 0/1（不是 JSON bool），按 1→True 归一
        m1_east = bool(raw_m1_east)
    else:
        _fail(f"第 {index} 条 m1_east 不是 0/1/null：{raw_m1_east!r}")

    # 用程序 grade() 复核两套档位；不一致说明记录被改坏或口径漂移
    f_all = f1 and f2 and f3 and f4
    p_short = p1 or p2
    p_any = p1 or p2 or p3
    expected_main = grade(
        f_all=f_all,
        m_pass=raw_m_pass,
        p_short=p_short,
        p_any=p_any,
        m1_known=m1 is not None,
    )
    if expected_main != tier_main:
        _fail(
            f"第 {index} 条 tier 不一致：记录 {tier_main}，grade() 复算 {expected_main}"
        )
    expected_east = grade(
        f_all=f_all,
        m_pass=raw_m_pass_east,
        p_short=p_short,
        p_any=p_any,
        m1_known=m1_east is not None,
    )
    if expected_east != tier_east:
        _fail(
            f"第 {index} 条 tier_east 不一致：记录 {tier_east}，grade() 复算 {expected_east}"
        )

    m1_known = m1 is not None
    csv_row = [
        code,
        name,
        board,
        str(close_cents),
        str(mode),
        _bool_text(m1_known),
        _bool_text(f1),
        _bool_text(f2),
        _bool_text(f3),
        _bool_text(f4),
        _tri_text(m1),
        _bool_text(m2),
        _bool_text(m3),
        _bool_text(p1),
        _bool_text(p2),
        _bool_text(p3),
        str(computed_m_pass),
        _bool_text(p_any),
        str(tier_main),
        str(tier_east),
        _bool_text(is_limit_up),
        _bool_text(is_limit_down),
        "",
    ]
    return csv_row, {str(tier_main): 1}, {str(tier_east): 1}


def _convert_records(
    records: list[dict[str, Any]], as_of_text: str
) -> tuple[dict[str, Any], list[list[str]]]:
    """转换全部记录，返回程序 screen payload 与 CSV 数据行。"""
    main_counts: dict[str, int] = {tier: 0 for tier in _TIERS}
    east_counts: dict[str, int] = {tier: 0 for tier in _TIERS}
    # m1_mode 三支计数与 none 两成因计数
    mode_counts: dict[str, int] = {M1_FULL: 0, M1_LITE: 0, M1_NONE: 0}
    none_suspended = 0
    none_no_source = 0
    board_other = 0
    rows: list[list[str]] = []
    for index, record in enumerate(records):
        csv_row, main_delta, east_delta = _check_record(record, index)
        rows.append(csv_row)
        for tier, count in main_delta.items():
            main_counts[tier] += count
        for tier, count in east_delta.items():
            east_counts[tier] += count
        mode = str(record["m1_mode"])
        mode_counts[mode] += 1
        if mode == M1_NONE:
            # none 成因：停牌（is_suspended==1）与无源，二选一且必居其一
            suspended = _to_decimal(
                record["is_suspended"], f"第 {index} 条 is_suspended"
            )
            if suspended == Decimal(1):
                none_suspended += 1
            else:
                none_no_source += 1
        if str(record["board"]) not in KNOWN_BOARDS:
            board_other += 1

    pool = len(records)
    if sum(main_counts.values()) != pool or sum(east_counts.values()) != pool:
        _fail(f"档位计数合计不等于 pool：pool={pool}")
    if mode_counts[M1_NONE] != none_suspended + none_no_source:
        _fail("m1_mode.none 与 none_suspended + none_no_source 不一致")

    payload: dict[str, Any] = {
        "as_of": as_of_text,
        "pool": pool,
        "main": {
            "A": main_counts[TIER_A],
            "B": main_counts[TIER_B],
            "C": main_counts[TIER_C],
            "D": main_counts[TIER_D],
            "sum": pool,
        },
        "east": {
            "A": east_counts[TIER_A],
            "B": east_counts[TIER_B],
            "C": east_counts[TIER_C],
            "D": east_counts[TIER_D],
            "sum": pool,
        },
        "m1_mode": {
            "full": mode_counts[M1_FULL],
            "lite": mode_counts[M1_LITE],
            "none": mode_counts[M1_NONE],
            "none_suspended": none_suspended,
            "none_no_source": none_no_source,
        },
        "board_other": board_other,
        "detail_csv": None,
    }
    return payload, rows


def run_legacy_screen(args: argparse.Namespace) -> int:
    """`screen` 在 `screen=legacy` 时的完整处理：读旧产物、转换、写两份产物。"""
    # 延迟导入 commands 以复用落盘与只读区守卫，避免模块顶层循环依赖
    from stockgroup.cli import commands as cli_commands

    compact = args.as_of.strftime(config.DATE_FORMAT_COMPACT)
    as_of_text = args.as_of.strftime(config.DATE_FORMAT_DASHED)
    legacy_path = (
        config.BOT_ROOT
        / "groups"
        / "股票投资组"
        / "股票筛选员"
        / "data"
        / f"tiered_{compact}.json"
    )
    if not legacy_path.is_file():
        raise DataMissingError(
            f"screen=legacy：旧 Bot 筛选产物不存在：{_display_path(legacy_path)}"
        )

    records = _load_records(legacy_path)
    payload, csv_lines = _convert_records(records, as_of_text)
    if len(detail_columns()) != 23:
        _fail("程序明细列数不是 23 列，拒绝写出与定稿不一致的产物")

    day_dir = config.OUTPUTS_DIR / compact
    detail_path = Path(args.detail_csv) if args.detail_csv else None
    # 只读区红线在 mkdir/写文件之前判：失败时一个目录都不创建
    cli_commands._reject_readonly_out(day_dir)
    if detail_path is not None:
        cli_commands._reject_readonly_out(detail_path.parent)

    # 校验全部通过后才落盘：先写 CSV 与副本，再写 JSON（JSON 内含 detail_csv 路径）
    csv_path = day_dir / f"全量明细_{compact}.csv"
    json_path = day_dir / f"screen_{compact}.json"
    payload["detail_csv"] = (
        _display_path(detail_path) if detail_path is not None else None
    )
    cli_commands._write_detail_csv(csv_path, csv_lines)
    if detail_path is not None:
        cli_commands._write_detail_csv(detail_path, csv_lines)
    cli_commands._write_screen_json(json_path, payload)

    main = payload["main"]
    east = payload["east"]
    mode = payload["m1_mode"]
    lines = [
        f"[screen] as_of={payload['as_of']} pool={payload['pool']}",
        (
            f"[screen] main  : A={main['A']}  B={main['B']}  "
            f"C={main['C']}  D={main['D']}  sum={main['sum']} OK"
        ),
        (
            f"[screen] east  : A={east['A']}  B={east['B']}  "
            f"C={east['C']}  D={east['D']}  sum={east['sum']} OK"
        ),
        (
            f"[screen] m1_mode: full={mode['full']} lite={mode['lite']} "
            f"none={mode['none']}  (suspended={mode['none_suspended']} / "
            f"no_source={mode['none_no_source']})"
        ),
        f"[screen] board_other: {payload['board_other']}",
    ]
    if args.json_output:
        for line in lines:
            print(line, file=sys.stderr)
        output_payload: dict[str, Any] = dict(payload)
        output_payload["ok"] = True
        output_payload["exit_code"] = 0
        print(json.dumps(output_payload, ensure_ascii=False))
        return 0
    for line in lines:
        print(line)
    return 0

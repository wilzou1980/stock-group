"""`caliber-diff` 子命令的实现：逐项比对两个交易日的口径版本并判定可比性。

功能：
    按 `cli-contracts.md` 命令 10 的五类归类，把 `caliber` 表里每一个 `item`
    在两日的有效取值分类成 `ABSENT` / `SAME` / `CHANGED` / `APPEARED` /
    `DISAPPEARED`，据此判整体 `IDENTICAL`（退出码 0）或 `NOT COMPARABLE`
    （退出码 2）。口径相同时才去读当日 `screen` 产物，输出 A/B/C/D 变化表与
    标的进出——**绝不重跑 `screen`**。

    三条硬约束写在这里供改代码的人看：

    1. `item` 集合一律现查 `SELECT DISTINCT item FROM caliber`，本模块里
       **没有任何 `item` 名常量**：口径项会随拍板增长，写死一个名字就等于
       给自己埋一颗「明天少比一项」的雷。
    2. 取值规则是「`effective_date <= 该日` 的最新一行」——同一 `item` 在
       历史上有四行是常态（`m1_20d_source` 就是四天四口径），不许假设只有一行。
    3. 五类是**分区**：任意一个 `item` 必落在且只落在一类里，所以
       `SAME + CHANGED + APPEARED + DISAPPEARED + ABSENT == items_total`
       必须成立；不成立说明本模块漏了项，按门禁失败退 2，不许静默通过。

参数：
    见 `run_caliber_diff`；命令行入口在 `stockgroup/cli/parser.py` 的
    `caliber-diff` 子命令。

返回：
    各函数返回值见各自 docstring；`run_caliber_diff` 返回进程退出码。

异常：
    `DataMissingError`（退出码 3）：库文件不存在、`caliber` 表缺失或空表、
    口径相同分支所需的当日产物缺失。
    `GateFailure`（退出码 2）：五类分区自检不成立、产物结构不符、两日都早于
    `caliber` 表首个 `effective_date`（口径无从判定）。

副作用：
    只读库与 `data/outputs/` 下的产物；只往标准输出/标准错误写文本。

依据：`contracts/cli-contracts.md` 命令 10（第 698~771 行）与附录 D.2/D.3。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.cli.report_io import load_json_object
from stockgroup.cli.schema import _display_path
from stockgroup.data import csvio, db
from stockgroup.errors import DataMissingError, GateFailure
from stockgroup.screener.types import TIER_A, TIER_B, TIER_C, TIER_D

# 五类归类的取值字面量，与 cli-contracts.md 命令 10 的归类表逐字一致
_STATE_ABSENT: str = "ABSENT"
_STATE_SAME: str = "SAME"
_STATE_CHANGED: str = "CHANGED"
_STATE_APPEARED: str = "APPEARED"
_STATE_DISAPPEARED: str = "DISAPPEARED"

# 某 item 在某日没有生效行时打印的占位符；契约示例的输出里就是这个短横线
_MISSING_VALUE: str = "-"

# 四档分档的打印顺序：A/B/C/D 加总行，与 screen 的 stdout 顺序一致
_TIER_ORDER: tuple[str, ...] = (TIER_A, TIER_B, TIER_C, TIER_D, "sum")

# 契约命令 10 要求「口径相同」分支必须读到的两份产物名模板（只读，不重跑）
_SCREEN_JSON_TEMPLATE: str = "screen_{day}.json"
_DETAIL_CSV_TEMPLATE: str = "全量明细_{day}.csv"


@dataclass(slots=True)
class ItemDiff:
    """一个口径项在两日的比对结果。

    功能：
        承载 `item` 名、两日有效取值与五类归类，供计数、打印与 `--json` 共用。
        同一个对象只描述「这一项」的状态，不比期的判定留给 `_is_comparable`。

    参数：
        item: 口径项名，取自 `caliber.item`，本模块不预设任何取值。
        left: 左日有效取值；无生效行为占位符 `-`。
        right: 右日有效取值；无生效行为占位符 `-`。
        state: 五类之一，取值见模块顶部常量。

    返回：无（数据类）。
    异常：无。
    副作用：无。
    """

    item: str
    left: str
    right: str
    state: str


def run_caliber_diff(args: argparse.Namespace) -> int:
    """`caliber-diff` 的对外入口：把项目异常翻成契约要求的输出形态。

    功能：
        文本模式下让 `cli.main()` 照旧把异常翻成退出码；`--json` 模式下契约
        附录 D.3 要求「退出码非 0 时必有 JSON」，而 `main()` 只会往标准错误
        打中文，所以本函数自己捕获两种项目异常、先出 JSON 再返回退出码。

    参数：
        args: 含 `date_left`（date）、`date_right`（date）、`db`（可选库路径）、
            `json_output`（是否 `--json`）。

    返回：
        进程退出码：0 口径一致；2 不可比或门禁不过；3 数据缺失。

    异常：
        无。项目异常都在本函数内翻成契约形态；文本模式重新抛出交给
        `cli.main()`，以保持既有命令的错误文案不变。

    副作用：
        读库与产物；向标准输出/标准错误写文本。
    """
    try:
        return _caliber_diff_impl(args)
    except DataMissingError as err:
        if args.json_output:
            return _emit_failure(args, "data_missing", str(err), 3)
        raise
    except GateFailure as err:
        if args.json_output:
            return _emit_failure(args, "gate_failure", str(err), 2)
        raise


def _caliber_diff_impl(args: argparse.Namespace) -> int:
    """比对主流程：读表 → 归类 → 自检 → 分枝输出。

    功能：
        把「取数并求两日有效值」交给 `_load_two_days`、「归类并自检」交给
        `_diff_two_days`，本函数只负责串联与错误文案，便于每段单独测。

    参数：
        args: 见 `run_caliber_diff`。

    返回：
        0 或 2，具体见 `run_caliber_diff`。

    异常：
        `DataMissingError`: 库文件不存在、`caliber` 表缺失或空表、产物缺失。
        `GateFailure`: 分区自检不成立、产物结构不符、某日早于首个生效日。

    副作用：
        读库与产物；向标准输出/标准错误写文本。
    """
    # 库文件必须先判存在：`db.connect()` 会顺手把不存在的库建出来，
    # 那样「库没初始化」会被伪装成「空库」，后续报错就指错了方向
    db_path = Path(args.db) if args.db else config.DB_PATH
    if not db_path.exists():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )
    item_names, left_values, right_values = _load_two_days(db_path, args)
    diffs, counts = _diff_two_days(item_names, left_values, right_values)
    return _emit_result(args, diffs, counts, _is_comparable(counts))


def _load_two_days(
    db_path: Path, args: argparse.Namespace
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """读出 `item` 全集与两日各自的生效取值。

    功能：
        连接只用来读表，读完立刻关：WAL 下长期挂着连接会影响别人的 checkpoint。
        「某日在表内没有任何生效行」必须在这里拒掉——那不是「口径未变」，
        而是比了一段没有口径记录的时段，放过去会让 `-` 与 `-` 判成 `SAME`。

    参数：
        db_path: 目标库路径（已确认存在）。
        args: 含 `date_left` / `date_right`。

    返回：
        `(item 名列表, 左日取值表, 右日取值表)`。

    异常：
        `DataMissingError`: 库内无 `caliber` 表，或表为空。
        `GateFailure`: 任一日早于表内首个 `effective_date`。

    副作用：只读该库。
    """
    conn = db.connect(db_path)
    try:
        caliber_rows = _load_caliber_rows(conn)
        item_names = _distinct_items(conn)
    finally:
        conn.close()

    # 表在但没有一行初值：口径完全无从判定，属于「数据没到」而不是「口径未变」
    if not item_names:
        raise DataMissingError(
            "caliber 表为空：004_建口径表.sql 的初值未落库，口径不可判定"
        )
    left_values = _effective_values(caliber_rows, args.date_left)
    right_values = _effective_values(caliber_rows, args.date_right)
    # 任一日一项生效行都没有 = 该日口径无从判定；两日都没有时优先报两日皆无
    if not left_values or not right_values:
        _raise_no_effective_row(args, left_values, right_values)
    return item_names, left_values, right_values


def _raise_no_effective_row(
    args: argparse.Namespace,
    left_values: dict[str, str],
    right_values: dict[str, str],
) -> None:
    """某一日（或两日）在 `caliber` 表内没有任何生效行时抛门禁失败。

    功能：
        分类表里 `ABSENT` 不判不可比，指的是「某一个 item 缺」；而**整日一项
        都没有**说明比的是没有口径记录的时段，必须显式拒判，不能拿
        `changed=N` 或 `IDENTICAL` 冒充真实结论。两日都无与只有一侧无分别给
        不同文案，便于排错时直接看出是哪天超出历史。

    参数：
        args: 含 `date_left` / `date_right`。
        left_values: 左日取值表。
        right_values: 右日取值表。

    返回：无（恒抛异常）。

    异常：
        `GateFailure`: 始终抛出（退出码 2，与「数据在但不对」同义）。

    副作用：无。
    """
    left_text = args.date_left.isoformat()
    right_text = args.date_right.isoformat()
    if not left_values and not right_values:
        raise GateFailure(
            f"两日（{left_text}、{right_text}）都早于 caliber 表首个 "
            "effective_date，没有任何口径项可判定，拒绝判 IDENTICAL"
        )
    empty_side = left_text if not left_values else right_text
    raise GateFailure(
        f"{empty_side} 早于 caliber 表首个 effective_date，"
        "该日在表内没有任何生效行，口径无从判定，拒绝跨日比较"
    )


def _diff_two_days(
    item_names: list[str],
    left_values: dict[str, str],
    right_values: dict[str, str],
) -> tuple[list[ItemDiff], dict[str, int]]:
    """归类两日的每个 `item` 并做分区自检。

    功能：
        归类与计数拆开后，输出层不必再关心自检；自检不过一律按门禁失败报，
        绝不静默通过（契约第 728 行明令）。

    参数：
        item_names: `item` 全集。
        left_values: 左日取值表。
        right_values: 右日取值表。

    返回：
        `(归类结果, 五类计数)`。

    异常：
        `GateFailure`: 分区自检不成立（实现 bug）。

    副作用：无（纯函数）。
    """
    diffs = _classify(item_names, left_values, right_values)
    counts = _count_states(diffs)
    problems = _self_check(counts, len(item_names))
    if problems:
        raise GateFailure(
            "口径比对自检不成立（实现 bug，不许静默通过）：" + "；".join(problems)
        )
    return diffs, counts


def _is_comparable(counts: dict[str, int]) -> bool:
    """按契约归类表判整体可比性。

    功能：
        `CHANGED` / `APPEARED` / `DISAPPEARED` 三类都判不可比，只有 `SAME`
        与 `ABSENT` 不判。**不许只看 `CHANGED`**——12-03 vs 12-04 正是只有
        `APPEARED`（`snapshot_price_cols` 首次生效）而无 `CHANGED`，漏判会
        把它当成「口径未变」，恰好抹掉换源这件事。

    参数：
        counts: 五类计数。

    返回：
        可比为 True，否则 False。

    异常：无。
    副作用：无（纯函数）。
    """
    return (
        counts[_STATE_CHANGED] == 0
        and counts[_STATE_APPEARED] == 0
        and counts[_STATE_DISAPPEARED] == 0
    )


def _load_caliber_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """读出 `caliber` 表全部行，按生效日与主键升序。

    功能：
        「取 `effective_date <= 该日` 的最新一行」依赖行序，所以这里一次性
        按 `(effective_date, id)` 升序取全表，后面用「后写覆盖前写」求有效值，
        不必为每个日期再跑一次 SQL。

    参数：
        conn: 已开外键的连接。

    返回：
        行列表，每行含 `effective_date` / `item` / `value` 三列。

    异常：
        `DataMissingError`: 库里没有 `caliber` 表（`004_建口径表.sql` 未落库）。

    副作用：只读该表。
    """
    # 表存在性单独查一次：直接 SELECT 的话报错是底层 sqlite3.OperationalError，
    # 被 main() 当未预期异常冒泡，看不出「迁移没跑」这个真实原因
    existed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'caliber'"
    ).fetchone()
    if existed is None:
        raise DataMissingError(
            "库内没有 caliber 表：请先执行 init 并确认 004_建口径表.sql 已落库"
        )
    return list(
        conn.execute(
            "SELECT effective_date, item, value FROM caliber ORDER BY effective_date, id"
        )
    )


def _distinct_items(conn: sqlite3.Connection) -> list[str]:
    """现查要比对的 `item` 全集。

    功能：
        契约明令「`item` 集合必须现查，不许写死」——口径项随拍板增长，实现里
        一旦出现名字常量或固定个数，新拍板的口径项就会被静默漏比。

    参数：
        conn: 已开外键的连接。

    返回：
        `item` 名列表，按名称升序（保证输出行序稳定，连跑两次逐字一致）。

    异常：
        `sqlite3.Error`: 查询失败时抛出（表缺失已由 `_load_caliber_rows` 先拦）。

    副作用：只读该表。
    """
    return [
        str(row["item"])
        for row in conn.execute("SELECT DISTINCT item FROM caliber ORDER BY item")
    ]


def _effective_values(rows: list[sqlite3.Row], day: date) -> dict[str, str]:
    """求某日每个 `item` 的有效取值。

    功能：
        同一个 `item` 在表里可能有多行（历史上 `m1_20d_source` 就有四行），
        按契约取值规则取「`effective_date <= 该日` 的最新一行」。行已按生效日
        升序，故顺序扫描、后写覆盖前写即得最新值。

    参数：
        rows: `_load_caliber_rows()` 的返回值（必须已按生效日升序）。
        day: 目标交易日。

    返回：
        `item` → 当日有效取值的字典；该日之前没有任何生效行的 `item` 不在键里。

    异常：无。
    副作用：无（纯函数）。
    """
    # 日期是定长 'YYYY-MM-DD' 文本，字符串比较与日期比较等价，不必转 date
    day_text = day.isoformat()
    values: dict[str, str] = {}
    for row in rows:
        if str(row["effective_date"]) <= day_text:
            values[str(row["item"])] = str(row["value"])
    return values


def _classify(
    item_names: list[str],
    left_values: dict[str, str],
    right_values: dict[str, str],
) -> list[ItemDiff]:
    """按契约五类归类表给每一项定状态。

    功能：
        逐字照 `cli-contracts.md` 命令 10 的归类表：两日都无→`ABSENT`；
        都有且值同→`SAME`；都有且值异→`CHANGED`；左无右有→`APPEARED`；
        左有右无→`DISAPPEARED`。

    参数：
        item_names: 要比对的 `item` 全集。
        left_values: 左日有效取值。
        right_values: 右日有效取值。

    返回：
        与 `item_names` 同序的 `ItemDiff` 列表。

    异常：无。
    副作用：无（纯函数）。
    """
    diffs: list[ItemDiff] = []
    for name in item_names:
        # 两日各自的取值；缺项用占位符填，占位符只用于打印，不参与相等判断
        left_value = left_values.get(name)
        right_value = right_values.get(name)
        if left_value is None and right_value is None:
            state = _STATE_ABSENT
        elif left_value is None:
            state = _STATE_APPEARED
        elif right_value is None:
            state = _STATE_DISAPPEARED
        elif left_value == right_value:
            state = _STATE_SAME
        else:
            state = _STATE_CHANGED
        diffs.append(
            ItemDiff(
                item=name,
                left=left_value if left_value is not None else _MISSING_VALUE,
                right=right_value if right_value is not None else _MISSING_VALUE,
                state=state,
            )
        )
    return diffs


def _count_states(diffs: list[ItemDiff]) -> dict[str, int]:
    """按五类统计只数。

    功能：
        输出行与退出码判定共用这一份计数，避免「打印用一套、判定用另一套」。

    参数：
        diffs: `_classify()` 的结果。

    返回：
        键为五类字面量的计数字典，五类键恒存在（没有就为 0）。

    异常：无。
    副作用：无（纯函数）。
    """
    counts: dict[str, int] = {
        _STATE_ABSENT: 0,
        _STATE_SAME: 0,
        _STATE_CHANGED: 0,
        _STATE_APPEARED: 0,
        _STATE_DISAPPEARED: 0,
    }
    for diff in diffs:
        counts[diff.state] += 1
    return counts


def _self_check(counts: dict[str, int], total: int) -> list[str]:
    """校验五类是不是一个完整分区。

    功能：
        契约第 728 行与派工要求 3 都要求 `items_compared + items_absent ==
        items_total`，但那条恒等式只在「没有 APPEARED / DISAPPEARED」时成立：
        `APPEARED`/`DISAPPEARED` 只计入 `changed`、不计入 `compared`，却仍占
        `items_total` 一格。契约自己的 12-03 vs 12-04 示例（`total=7
        compared=1 changed=1 absent=5`，另有一项 `APPEARED`；1+5=6≠7）就是
        反例。故本函数卡两道：
        1. **五类分区**（无条件）：`SAME + CHANGED + APPEARED + DISAPPEARED
           + ABSENT == items_total`，且五类计数键必须齐 5 个；
        2. **派工恒等式**（仅当 `APPEARED + DISAPPEARED == 0` 时卡）：
           `compared + absent == items_total`。这样既满足派工要求 3，又不会
           把外观类占比高的真实数据判成实现 bug。

        不做「无 CHANGED 却有 APPEARED 即矛盾」这类额外推断——`APPEARED`
        本身就是「口径首次生效」，与「值变了」是两件事，两者同时为 0 或
        只有其一都是合法组合。

    参数：
        counts: `_count_states()` 的结果。
        total: `SELECT COUNT(DISTINCT item)` 的只数。

    返回：
        问题描述列表；空列表表示全部成立。

    异常：无。
    副作用：无（纯函数）。
    """
    problems: list[str] = []
    # 第一道：五类之和必须等于现查出的 item 总数（五类是分区，恒成立）
    summed = sum(counts.values())
    if summed != total:
        problems.append(f"五类之和 {summed} ≠ items_total {total}")
    # 反向再卡一次：归类条数必须与遍历过的 item 数相等（防止遍历提前 break）
    if len(counts) != 5:
        problems.append(f"五类计数键只有 {len(counts)} 个，应为 5 个")
    # 第二道：派工与契约都写的 `compared + absent == items_total`。这条只在
    # 没有 APPEARED/DISAPPEARED 时才成立（那两类只计入 changed、不计入
    # compared，却也占着 items_total 的一格），所以按条件卡而不是无条件卡
    side_only = counts[_STATE_APPEARED] + counts[_STATE_DISAPPEARED]
    if side_only == 0:
        compared = counts[_STATE_SAME] + counts[_STATE_CHANGED]
        if compared + counts[_STATE_ABSENT] != total:
            problems.append(
                f"compared {compared} + absent {counts[_STATE_ABSENT]} "
                f"≠ items_total {total}（无 APPEARED/DISAPPEARED 时应恒等）"
            )
    return problems


def _emit_result(
    args: argparse.Namespace,
    diffs: list[ItemDiff],
    counts: dict[str, int],
    comparable: bool,
) -> int:
    """按可比与不可比两条分支打印结果并返回退出码。

    功能：
        不可比分支只打比对结论，**不读任何产物**——口径都不可比了，再输出
        一张对比表就是自相矛盾的证据。可比分支才去读当日 `screen` 产物，
        且任一天缺产物一律退 3，绝不输出空表冒充「无变化」。

    参数：
        args: 见 `run_caliber_diff`。
        diffs: 归类结果。
        counts: 五类计数。
        comparable: 是否整体可比。

    返回：
        0（可比）或 2（不可比）。

    异常：
        `DataMissingError`: 可比分支下当日产物缺失（退出码 3）。

    副作用：
        读产物；向标准输出/标准错误写文本。
    """
    # compared / changed / absent 三个口径在 `_count_fields()` 里算一次，两个
    # 输出分支共用，避免打印与判定各算一套
    fields = _count_fields(diffs, counts)
    left_text = args.date_left.isoformat()
    right_text = args.date_right.isoformat()
    lines: list[str] = [
        f"[caliber-diff] {left_text} vs {right_text}",
        (
            f"[caliber-diff] items_total={fields['items_total']} "
            f"compared={fields['items_compared']} changed={fields['changed']} "
            f"absent={fields['items_absent']}"
        ),
    ]
    lines.extend(_change_lines(diffs, left_text, right_text))
    if not comparable:
        lines.append(
            f"[caliber-diff] RESULT: NOT COMPARABLE — {fields['changed']} 项口径在 "
            f"{left_text} 与 {right_text} 之间不同，拒绝输出对比表"
        )
        return _print(args, lines, _payload(args, diffs, fields, comparable))

    # 口径一致：补「IDENTICAL」结论行，再去读两日产物算分档与进出
    lines.append("[caliber-diff] RESULT: IDENTICAL — 口径逐项一致，可跨日比较")
    left_block, left_tiers = _load_day(args.date_left)
    right_block, right_tiers = _load_day(args.date_right)
    lines.extend(_tier_lines(left_block, right_block))
    lines.extend(_mover_lines(left_tiers, right_tiers))
    return _print(args, lines, _payload(args, diffs, fields, True))


def _count_fields(diffs: list[ItemDiff], counts: dict[str, int]) -> dict[str, int]:
    """把五类计数折算成契约里的四个字段值。

    功能：
        `items_total` = 现查出的 item 数；`items_compared` = `SAME + CHANGED`；
        `changed` = `CHANGED + APPEARED + DISAPPEARED`；`items_absent` = `ABSENT`。
        这四个字段在 stdout 摘要行、`--json` 里各出现一次，只在这里算一遍。

    参数：
        diffs: 归类结果，用于取 `items_total`。
        counts: 五类计数。

    返回：
        四个键的字典。

    异常：无。
    副作用：无（纯函数）。
    """
    return {
        "items_total": len(diffs),
        "items_compared": counts[_STATE_SAME] + counts[_STATE_CHANGED],
        "changed": (
            counts[_STATE_CHANGED]
            + counts[_STATE_APPEARED]
            + counts[_STATE_DISAPPEARED]
        ),
        "items_absent": counts[_STATE_ABSENT],
    }


def _change_lines(
    diffs: list[ItemDiff], left_text: str, right_text: str
) -> list[str]:
    """输出变化明细，按「CHANGED → APPEARED → DISAPPEARED」固定顺序。

    功能：
        三类各用契约示例的格式：`CHANGED: x 'a' -> 'b'`，
        `APPEARED(<右日>): x '-' -> 'b'`，`DISAPPEARED(<左日>): x 'a' -> '-'`。
        顺序固定是为了连跑两次逐字一致；哪个日期标在括号里由类别决定，
        左日有值故 DISAPPEARED 标左日、APPEARED 标右日。

    参数：
        diffs: 归类结果。
        left_text: 左日文本。
        right_text: 右日文本。

    返回：
        变化行文本列表；无变化时返回空列表。

    异常：无。
    副作用：无（纯函数）。
    """
    lines: list[str] = []
    for state, tail in (
        (_STATE_CHANGED, ""),
        (_STATE_APPEARED, f"({right_text})"),
        (_STATE_DISAPPEARED, f"({left_text})"),
    ):
        for diff in diffs:
            if diff.state != state:
                continue
            lines.append(
                f"[caliber-diff] {state}{tail}: {diff.item} "
                f"'{diff.left}' -> '{diff.right}'"
            )
    return lines


def _print(args: argparse.Namespace, lines: list[str], payload: dict[str, Any]) -> int:
    """按 `--json` 与否写出结果并返回退出码。

    功能：
        契约 D.1 要求 `--json` 时标准输出只有一行 JSON、人读文本一律改写
        标准错误；不加 `--json` 时行为不变。退出码由 `payload["exit_code"]`
        给出，保证「`ok` 与退出码同向」。

    参数：
        args: 含 `json_output`。
        lines: 人读输出行。
        payload: `--json` 的完整载荷（含 ok/exit_code）。

    返回：
        载荷里的 `exit_code`。

    异常：无。
    副作用：向标准输出/标准错误写文本。
    """
    exit_code = int(payload["exit_code"])
    if args.json_output:
        for line in lines:
            print(line, file=sys.stderr)
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for line in lines:
            print(line)
    return exit_code


def _payload(
    args: argparse.Namespace,
    diffs: list[ItemDiff],
    fields: dict[str, int],
    comparable: bool,
) -> dict[str, Any]:
    """组装 `--json` 的载荷。

    功能：
        字段名逐个取自契约附录 D.5.2 命令 10 的字段表（`date_left` /
        `date_right` / `items_compared` / `changed` / `comparable` / `items`）
        与本命令正文定义的 `items_total` / `items_absent`，不新增未发布过的键；
        `items[]` 元素只用表里列明的四个键 `{item,left,right,comparable}`。
        失败形态按 D.2 补 `code`/`message`，与退出码同向补 `ok`/`exit_code`。

    参数：
        args: 见 `run_caliber_diff`。
        diffs: 归类结果，用于生成 `items[]`。
        fields: `_count_fields()` 的四个计数字段。
        comparable: 是否整体可比。

    返回：
        可直接 `json.dumps` 的字典（单行，不 pretty print）。

    异常：无。
    副作用：无（纯函数）。
    """
    payload: dict[str, Any] = {
        # 退出码与 ok 同向：可比为 0，不可比为 2（附录 B：2 = 数据在但不对）
        "ok": comparable,
        "exit_code": 0 if comparable else 2,
        "date_left": args.date_left.isoformat(),
        "date_right": args.date_right.isoformat(),
        **fields,
        "comparable": comparable,
        "items": [_item_payload(diff) for diff in diffs],
    }
    if not comparable:
        payload["code"] = "gate_failure"
        payload["message"] = (
            f"{fields['changed']} 项口径在 {args.date_left.isoformat()} 与 "
            f"{args.date_right.isoformat()} 之间不同，拒绝跨日比较"
        )
    return payload


def _item_payload(diff: ItemDiff) -> dict[str, Any]:
    """把一条归类结果转成 `items[]` 元素。

    功能：
        元素只用契约 D.5.2 列明的四个键；`comparable` 按归类表「是」列推导，
        与整体判据同一口径（`CHANGED`/`APPEARED`/`DISAPPEARED` 三类为 False）。

    参数：
        diff: 单条归类结果。

    返回：
        四个键的字典。

    异常：无。
    副作用：无（纯函数）。
    """
    return {
        "item": diff.item,
        "left": diff.left,
        "right": diff.right,
        "comparable": diff.state
        not in (_STATE_CHANGED, _STATE_APPEARED, _STATE_DISAPPEARED),
    }


def _emit_failure(
    args: argparse.Namespace, code: str, message: str, exit_code: int
) -> int:
    """输出 `--json` 的失败形态并返回退出码。

    功能：
        契约附录 D.2/D.3 要求「只要带了 `--json`，任何退出路径都要输出失败
        形态 JSON，不许只退码不打 JSON」。文本模式不走本函数（由 `main()`
        照旧打中文到标准错误），以保持既有命令文案不变。

    参数：
        args: 含 `json_output`。
        code: 契约 D.2 的封闭集合之一。
        message: 面向人的中文原因。
        exit_code: 与 `code` 配对的退出码。

    返回：
        传入的 `exit_code`。

    异常：无。
    副作用：向标准输出写一行 JSON。
    """
    payload: dict[str, Any] = {
        "ok": False,
        "code": code,
        "message": message,
        "exit_code": exit_code,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return exit_code


def _load_day(day: date) -> tuple[dict[str, Any], dict[str, tuple[str, str]]]:
    """读某日的两份 `screen` 产物。

    功能：
        契约命令 10 规定「口径相同」分支的数据来源固定为
        `data/outputs/<YYYYMMDD>/screen_<YYYYMMDD>.json` 与
        `全量明细_<YYYYMMDD>.csv`，**不许重新跑 `screen`**——重跑会换一批
        数据，两张表就不再是同一天的东西。任一份缺失一律退 3。

    参数：
        day: 目标交易日。

    返回：
        `(筛选摘要字典, code → (简称, 主口径档位))`。

    异常：
        `DataMissingError`: 两份产物任一不存在（`load_json_object` 负责 JSON 侧）。
        `GateFailure`: 产物结构不符（缺 `main`/`east` 块或缺 `code`/`tier_main` 列）。

    副作用：只读两个文件。
    """
    # 产物目录按紧凑日期命名，与 cmd_screen 的落盘口径一致
    day_compact = day.strftime(config.DATE_FORMAT_COMPACT)
    day_dir = config.OUTPUTS_DIR / day_compact
    screen_path = day_dir / _SCREEN_JSON_TEMPLATE.format(day=day_compact)
    detail_path = day_dir / _DETAIL_CSV_TEMPLATE.format(day=day_compact)

    # 缺产物说明当日 screen 没跑或产物被清，属「数据没到」，不许输出空表
    if not detail_path.is_file():
        raise DataMissingError(
            f"缺当日全量明细：{_display_path(detail_path)}，请先跑 screen {day.isoformat()}"
        )
    screen_block = load_json_object(screen_path, "筛选摘要")
    for key in ("main", "east"):
        if not isinstance(screen_block.get(key), dict):
            raise GateFailure(
                f"筛选摘要缺 {key} 分档块：{_display_path(screen_path)}"
            )
    return screen_block, _load_tiers(detail_path)


def _load_tiers(csv_path: Path) -> dict[str, tuple[str, str]]:
    """读全量明细，取每只票的简称与主口径档位。

    功能：
        只取三列（`code` / `name` / `tier_main`）参与比对，其余判据列一概不读。
        列期望值取文件自身表头、不传契约列元组：历史产物可能少列（早期只有
        22 列），拿今天的列元组去校验昨天的文件会把「老产物」判成「结构坏」。

    参数：
        csv_path: 全量明细 CSV 路径。

    返回：
        `code` → `(简称, tier_main 档位)`。

    异常：
        `GateFailure`: 表头缺三列之一，或某行档位为空。

    副作用：只读该文件。
    """
    header = list(csvio.read_header(csv_path))
    for required in ("code", "name", "tier_main"):
        if required not in header:
            raise GateFailure(
                f"全量明细缺列 {required}：{_display_path(csv_path)}"
            )
    tiers: dict[str, tuple[str, str]] = {}
    for row in csvio.read_csv(csv_path, header):
        # 档位为空说明该行没分档，属结构不符；不许当 '-' 混进进出统计
        if not row["tier_main"]:
            raise GateFailure(
                f"全量明细有行缺 tier_main：{_display_path(csv_path)} code={row['code']}"
            )
        tiers[row["code"]] = (row["name"], row["tier_main"])
    return tiers


def _tier_lines(
    left_block: dict[str, Any], right_block: dict[str, Any]
) -> list[str]:
    """拼两日 A/B/C/D 分档变化表。

    功能：
        `main` 与 `east` 各一行，形如
        `main: A 8 -> 8  B 39 -> 39  C 40 -> 40  D 4336 -> 4336  sum 4423 -> 4423`，
        数字全部取自当日 `screen_<d>.json`，不重算、不写死。

    参数：
        left_block: 左日 `screen` 摘要字典。
        right_block: 右日 `screen` 摘要字典。

    返回：
        若干行文本（`main`、`east` 各一行）。

    异常：
        `GateFailure`: 某个档位键缺失（产物结构与契约不符）。

    副作用：无（纯函数）。
    """
    lines: list[str] = []
    for key in ("main", "east"):
        left_tiers = left_block[key]
        right_tiers = right_block[key]
        parts: list[str] = []
        for tier in _TIER_ORDER:
            if tier not in left_tiers or tier not in right_tiers:
                raise GateFailure(f"筛选摘要的 {key} 分档缺 {tier} 键")
            parts.append(f"{tier} {left_tiers[tier]} -> {right_tiers[tier]}")
        lines.append(f"[caliber-diff] {key}: " + "  ".join(parts))
    return lines


def _mover_lines(
    left_tiers: dict[str, tuple[str, str]],
    right_tiers: dict[str, tuple[str, str]],
) -> list[str]:
    """拼标的进出明细：只逐只列 A 档进出，其余档位只计只数。

    功能：
        A 档是下游唯一消费的名单，逐只列出它才有用；B/C/D 的逐只变动没有
        消费者，列出来会把 stdout 撑到几千行而无人读。所以这里先打一行汇总
        只数（含「全部档位变化」），再逐只列 A 档进出，并明写这条取舍，
        避免读者误以为明细被隐藏。

        某只票只在单日产物里出现时，缺失侧按 `-` 参与比对——进出统计要能
        反映「当日停牌/新上市导致不在名单里」这种真实差异。

    参数：
        left_tiers: 左日 `code → (简称, 档位)`。
        right_tiers: 右日同形。

    返回：
        若干行文本。

    异常：无。
    副作用：无（纯函数）。
    """
    # 两日代码的并集，按字典序输出保证连跑两次逐字一致
    codes = sorted(set(left_tiers) | set(right_tiers))
    into_a: list[tuple[str, str, str, str]] = []
    out_of_a: list[tuple[str, str, str, str]] = []
    moved = 0
    for code in codes:
        left_entry = left_tiers.get(code)
        right_entry = right_tiers.get(code)
        left_tier = left_entry[1] if left_entry is not None else _MISSING_VALUE
        right_tier = right_entry[1] if right_entry is not None else _MISSING_VALUE
        if left_tier == right_tier:
            continue
        moved += 1
        # 简称优先取右日，右日没有（当日退市/停牌）就取左日
        name = right_entry[0] if right_entry is not None else left_entry[0]  # type: ignore[index]
        if right_tier == TIER_A:
            into_a.append((code, name, left_tier, right_tier))
        elif left_tier == TIER_A:
            out_of_a.append((code, name, left_tier, right_tier))
    lines = [
        (
            f"[caliber-diff] 标的进出（main 档）: A 档新增 {len(into_a)} 只 / "
            f"移出 {len(out_of_a)} 只；全部档位变化 {moved} 只"
        ),
        "[caliber-diff] note: 逐只明细只列 A 档进出，B/C/D 档位变化只计只数",
    ]
    for code, name, left_tier, right_tier in into_a:
        lines.append(f"[caliber-diff] + {code} {name}  {left_tier} -> {right_tier}")
    for code, name, left_tier, right_tier in out_of_a:
        lines.append(f"[caliber-diff] - {code} {name}  {left_tier} -> {right_tier}")
    return lines

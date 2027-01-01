"""买入落库：把 `plan_buy` 的成交计划写进五处持久状态。

功能：
    与 `account/settle.py::settle_sells`（卖出侧）并列，负责买入侧的三件事：
    ①`trade` 新增一行买入成交；②`holding` 首批 INSERT / 加仓 UPDATE 同一行；
    ③`ratchet` 与 `stopcount` 建初值，最后调 `settle._sync_cash` 按流水重放现金。

    **每笔买入一个 `BEGIN IMMEDIATE`**（契约 §十一 P-6 拍板「逐笔独立事务」），
    不是整批一个事务——每一笔买入在业务上就是一次独立成交，整批回滚等于抹掉
    真实发生过的成交，允许「部分建仓」。

    **落库段只读计划 dict**：不调 `compute_fees`、不调 `position_limit`、
    不调 `affordable_qty`、不重算两条结构线（红线 5）。加仓的三个合并值
    （`qty_new` / `cost_total_new_cents` / `cost_px_new_cents`）一律由
    `traders/addposition.py::merge_cost` 产出，本模块**不得自己加**。

参数：见各函数。
返回：见各函数。
异常：见各函数；计划缺键、账户未知、持仓行状态不符一律抛 `GateFailure`。
副作用：写 `trade` / `holding` / `ratchet` / `stopcount` 四表与 `account.cash_cents`。

依据：`specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md`
      §2.3（P-4 正文：形态、五表映射、现金等式、判重键、加仓、红线）、
      §十四 T-1~T-10 验收判据。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from stockgroup.account import ledger
from stockgroup.account import ratchet as _ratchet
from stockgroup.account import settle as _settle
from stockgroup.account.models import (
    LINE_TYPES,
    OP_TYPE_BUY,
    SIDE_BUY,
    Account,
)
from stockgroup.data import db
from stockgroup.errors import GateFailure

# 首批计划的八个必填键（契约 §2.3.2 缺键处置表上半）
REQUIRED_PLAN_KEYS: tuple[str, ...] = (
    "code",
    "name",
    "qty",
    "price_cents",
    "cost_total_cents",
    "fee_cents",
    "tax_cents",
    "trade_date",
)

# 加仓计划额外的三个必填键：合并后的股数、合并后的总额、合并后的含费单价
ADD_POSITION_KEYS: tuple[str, ...] = (
    "qty_new",
    "cost_total_new_cents",
    "cost_px_new_cents",
)

# 取整刻度：金额一律整数分，`Decimal` 只出现在取整那一行
_CENT_STEP: Decimal = Decimal(1)

# 三个账户的标识常量：用于 `stop_price_cents` / `neckline_cents` 的分流判断
_ACCOUNT_RIGHT: str = "right"
_ACCOUNT_RIGHTLONG: str = "rightlong"
_ACCOUNT_LEFTLONG: str = "leftlong"


def _plan_int(value: Any, key: str, index: int) -> int:
    """把计划里的一个值转成整数分/股数，转不了就拒绝落库。

    功能：
        契约要求金额与股数一律整数分；JSON 里若写成字符串或浮点，
        静默转换会把「3.5 股」变成「3 股」，故只接受能无损转 `int` 的值。

    参数：
        value: 计划里的原始值。
        key: 键名，只用于报错文案。
        index: 计划在数组里的下标（从 0 起），只用于报错文案。

    返回：整数值。

    异常：`GateFailure`：值无法转成整数。

    副作用：无。
    """
    if isinstance(value, bool) or not isinstance(value, (int, str, float)):
        raise GateFailure(f"--plan 第 {index + 1} 个元素的 {key} 不是数值：{value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as err:
        raise GateFailure(
            f"--plan 第 {index + 1} 个元素的 {key} 转不成整数：{value!r}"
        ) from err


def is_add_position(plan: dict[str, Any]) -> bool:
    """判断一条计划是加仓还是首批建仓。

    功能：
        契约 §2.3.2：`is_add_position` 首批**不得出现**，加仓必填 `True`；
        **缺省按首批走**，故只用 `bool(plan.get(...))` 判断真值，不做严格键校验。

    参数：
        plan: 一条买入计划。

    返回：`True` 表示加仓。

    异常：无。

    副作用：无。
    """
    return bool(plan.get("is_add_position"))


def validate_plan(plan: Any, index: int) -> None:
    """校验一条买入计划的键与股数（契约 §2.3.2 缺键处置表）。

    功能：
        只校验「键在不在、股数是否为正」两件事，**不校验金额之间的算术关系**——
        契约明确禁止断言 `cost_px × qty == cost_total`（`cost_px` 是取整后的量，
        实测差 398 分），也不许在这里重算任何决策量。

    参数：
        plan: 待校验的计划，元素形态由 `--plan` 文件给出。
        index: 在数组里的下标（从 0 起）。

    返回：无。

    异常：
        `GateFailure`：元素不是对象、缺必填键、股数非正、加仓缺三个合并键。

    副作用：无。
    """
    if not isinstance(plan, dict):
        raise GateFailure(
            f"--plan 第 {index + 1} 个元素不是 JSON 对象：{type(plan).__name__}"
        )
    missing = [key for key in REQUIRED_PLAN_KEYS if key not in plan]
    if missing:
        raise GateFailure(
            f"--plan 第 {index + 1} 个元素缺必填键 {missing}（契约 §2.3.2）"
        )
    if _plan_int(plan["qty"], "qty", index) <= 0:
        raise GateFailure(
            f"--plan 第 {index + 1} 个元素的 qty 必须为正（ck_trade_qty 要求 > 0）"
        )
    if not is_add_position(plan):
        return
    missing = [key for key in ADD_POSITION_KEYS if key not in plan]
    if missing:
        raise GateFailure(f"--plan 第 {index + 1} 个元素是加仓，但缺合并键 {missing}")


def cost_px_cents(cost_total_cents: int, qty: int) -> int:
    """由含费总成本与股数反算含费成本价（分/股）。

    功能：
        首批计划**不带** `cost_px_cents`（`buy.py:149-158` 只有 8 键），故由落库段
        按 `ROUND_HALF_UP(cost_total / qty)` 现算；禁用内置 `round()`（银行家舍入）。

    参数：
        cost_total_cents: 含费总成本（分）。
        qty: 本批股数。

    返回：含费成本价（分/股）。

    异常：`GateFailure`：股数非正。

    副作用：无。
    """
    if qty <= 0:
        raise GateFailure(f"股数必须为正才算成本价，收到 {qty}")
    return int(
        (Decimal(cost_total_cents) / Decimal(qty)).quantize(
            _CENT_STEP, rounding=ROUND_HALF_UP
        )
    )


def stop_and_neckline(account_id: str, plan: dict[str, Any]) -> tuple[int, int]:
    """按账户分流 `holding` 的两条结构线（契约 §2.3.3(2a)，最易写错的一处）。

    功能：
        `Candidate.structure_cents` 在三个交易员里装的是三个不同的东西，
        因此落库时不能一律写进同一列：

        · `right`（右交）：`structure_cents` 是颈线 → `stop_price_cents` 落 `0`；
        · `rightlong`（右长）：`structure_cents` 是 `close − 2×ATR14` 止损价，
          颈线落 `plan["neckline_cents"]`（买入信号日 MA60，2026-12-31 裁定 #4）；
        · `leftlong`（左长）：`structure_cents` 是初始止损价，颈线另取
          `plan["neckline_cents"]`。

        两列绝不能填同一个值：`_pending_stop_line`（`traders/base.py:371`）对
        「止损价 / 颈线 / 吊灯」三条线**各自独立计数**，两列同值会让
        「止损价破 2 日 + 颈线破 1 日」被误判成已满 3 日。

    参数：
        account_id: 账户标识（三个之一）。
        plan: 买入计划，可能带 `structure_cents` / `neckline_cents` 两个可选键。

    返回：`(stop_price_cents, neckline_cents)`；键缺失按 `0`（「该线不设」）处理。

    异常：`GateFailure`：账户标识不在三个之内。

    副作用：无。
    """
    structure = int(plan.get("structure_cents") or 0)
    neckline = int(plan.get("neckline_cents") or 0)
    if account_id == _ACCOUNT_RIGHT:
        return 0, structure
    if account_id == _ACCOUNT_RIGHTLONG:
        # 2026-12-31 裁定 #4：右长颈线落当日 MA60（经 plan 透传），不再恒为 0
        return structure, neckline
    if account_id == _ACCOUNT_LEFTLONG:
        return structure, neckline
    raise GateFailure(f"未知账户 {account_id}，无法决定两条结构线落哪一列")


def buy_trade_exists(conn: Any, account_id: str, plan: dict[str, Any]) -> bool:
    """按七元组判断该笔买入是否已在库里（契约 §2.3.5 判重键）。

    功能：
        判重键 = `(account_id, code, trade_date, side, qty, price_raw_cents, op_type)`，
        买入时 `side='买入'`、`op_type='买入'`。

        **另写而不复用 `settle._trade_exists`**：那个函数的 SQL 把 `side` 写死常量
        `SIDE_SELL`，且从计划里取 `op_type` 键——买入计划没有 `op_type` 键。
        `trade` 表零唯一约束（同一笔插两次真产生两行），判重键是唯一防线。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        plan: 买入计划。

    返回：已存在返回 `True`。

    异常：无。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT 1 FROM trade WHERE account_id = ? AND code = ? AND trade_date = ?"
        " AND side = ? AND qty = ? AND price_raw_cents = ? AND op_type = ? LIMIT 1",
        (
            account_id,
            str(plan["code"]),
            str(plan["trade_date"]),
            SIDE_BUY,
            int(plan["qty"]),
            int(plan["price_cents"]),
            OP_TYPE_BUY,
        ),
    ).fetchone()
    return row is not None


def _holding_row(conn: Any, account_id: str, code: str) -> Any:
    """读某账户某只股票的持仓行。

    功能：首批 INSERT 与加仓 UPDATE 的分流依据，也是「行状态不符就拒绝」的依据。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        code: 6 位股票代码。

    返回：`sqlite3.Row` 或 `None`。

    异常：无。

    副作用：只读一次数据库。
    """
    return conn.execute(
        "SELECT qty, cost_total_cents, cost_px_cents, stop_price_cents, neckline_cents, buy_date"
        " FROM holding WHERE code = ? AND account_id = ?",
        (code, account_id),
    ).fetchone()


def _batch_no(conn: Any, account_id: str, code: str) -> int:
    """数该账户该票此前已有几笔买入，作为本批的批号。

    功能：
        `reason` 里加仓要写「加仓第N批」，N 由 `trade` 表里已有的买入笔数 + 1 得出。
        幂等重跑会先命中判重键并跳过，故同一库状态下批号是确定的。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。
        code: 6 位股票代码。

    返回：本批批号（从 1 起）。

    异常：无。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM trade WHERE account_id = ? AND code = ? AND side = ?",
        (account_id, code, SIDE_BUY),
    ).fetchone()
    return int(row["n"]) + 1


def _insert_buy_trade(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    display_name: str,
    now_utc: str,
) -> None:
    """写一行买入成交流水（契约 §2.3.3(1)）。

    功能：
        与卖出侧 `settle._insert_trade` 的差异逐列写死：`side` 用常量 `'买入'`、
        `op_type` 也用常量 `'买入'`（不发明 `'加仓'`，`ck_trade_op_type` 只有三值）、
        `cost_total_cents` 取计划值（非 NULL）、`net_proceeds_cents` 与
        `close_reason` **必须 NULL**（买入不是离场）。

    参数：
        conn: 已打开的连接（调用方已在写事务内）。
        account_id: 账户标识。
        plan: 买入计划。
        display_name: 交易员中文名，拼 `reason` 用。
        now_utc: 行时间戳，`created_at` 与 `updated_at` 相等。

    返回：无。

    异常：
        `sqlite3.IntegrityError`: 列约束或外键被违反时由 SQLite 抛出，本函数不吞，
        交由 `db.transaction` 回滚。

    副作用：向 `trade` 插一行。
    """
    batch_no = _batch_no(conn, account_id, str(plan["code"]))
    if is_add_position(plan):
        head = f"加仓第{batch_no}批"
    else:
        head = "建仓"
    reason = (
        f"{display_name} {head}：{int(plan['qty'])} 股 @{int(plan['price_cents'])} 分"
    )
    conn.execute(
        "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents,"
        " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date,"
        " op_type, reason, created_at, updated_at, close_reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            account_id,
            str(plan["code"]),
            str(plan["name"]),
            SIDE_BUY,
            int(plan["qty"]),
            int(plan["price_cents"]),
            int(plan["cost_total_cents"]),
            None,
            int(plan["fee_cents"]),
            int(plan["tax_cents"]),
            str(plan["trade_date"]),
            OP_TYPE_BUY,
            reason,
            now_utc,
            now_utc,
            None,
        ),
    )


def _insert_holding(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    now_utc: str,
) -> None:
    """首批建仓：向 `holding` 插一行（契约 §2.3.3(2)）。

    功能：
        `cost_px_cents` 由 `cost_px_cents()` 现算；`stop_price_cents` 与
        `neckline_cents` 由 `stop_and_neckline()` 按账户分流；`buy_date` 取计划交易日。

    参数：
        conn: 已打开的连接（调用方已在写事务内）。
        account_id: 账户标识。
        plan: 买入计划。
        now_utc: 行时间戳。

    返回：无。

    异常：`sqlite3.IntegrityError`: 唯一索引冲突等由 SQLite 抛出。

    副作用：向 `holding` 插一行。
    """
    qty = int(plan["qty"])
    cost_total = int(plan["cost_total_cents"])
    stop_cents, neckline = stop_and_neckline(account_id, plan)
    conn.execute(
        "INSERT INTO holding (code, account_id, name, qty, cost_total_cents, cost_px_cents,"
        " stop_price_cents, buy_date, created_at, updated_at, neckline_cents)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(plan["code"]),
            account_id,
            str(plan["name"]),
            qty,
            cost_total,
            cost_px_cents(cost_total, qty),
            stop_cents,
            str(plan["trade_date"]),
            now_utc,
            now_utc,
            neckline,
        ),
    )


def _update_holding(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    now_utc: str,
) -> None:
    """加仓：改现有 `holding` 行，不新增行（契约 §2.3.6）。

    功能：
        三个合并值全部取计划里的值（由 `addposition.merge_cost` 产出）；
        `buy_date` / `stop_price_cents` / `neckline_cents` **一律不动**——加仓不上调
        止损，也不改首次建仓日。

    参数：
        conn: 已打开的连接（调用方已在写事务内）。
        account_id: 账户标识。
        plan: 加仓计划。
        now_utc: 行时间戳。

    返回：无。

    异常：
        `GateFailure`: 该账户没有这只票的持仓行（加仓无从合并）。

    副作用：更新一行 `holding`。
    """
    cursor = conn.execute(
        "UPDATE holding SET qty = ?, cost_total_cents = ?, cost_px_cents = ?, updated_at = ?"
        " WHERE code = ? AND account_id = ?",
        (
            int(plan["qty_new"]),
            int(plan["cost_total_new_cents"]),
            int(plan["cost_px_new_cents"]),
            now_utc,
            str(plan["code"]),
            account_id,
        ),
    )
    if cursor.rowcount != 1:
        raise GateFailure(
            f"{account_id} 没有 {plan['code']} 的持仓行，加仓计划无从合并"
            "（首批建仓请去掉 is_add_position）"
        )


def _insert_ratchet(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    peak_close_cents: int,
    atr_cents: int,
    now_utc: str,
) -> int:
    """首次买入：向 `ratchet` 插一行初值（契约 §2.3.3(3)）。

    功能：
        峰值取**买入日收盘价**（不是买入价），吊灯线 = `峰值 − 3×ATR14`，由
        `account/ratchet.py::chandelier_cents` 算（一份逻辑只有一个实现）。

        **ATR 无值 fail-closed**：`_atr14` 在 bar 不足 15 根时返回 0，而
        `chandelier_cents(peak, 0)` 返回 `peak` 本身——那是「吊灯线 = 峰值」的
        危险值，一有回撤就触发。故 ATR 为 0 时落 `0`（表示该线未生成）。

    参数：
        conn: 已打开的连接（调用方已在写事务内）。
        account_id: 账户标识。
        plan: 买入计划。
        peak_close_cents: 买入日收盘价（分），必须为正。
        atr_cents: 买入日 ATR14（分），0 表示算不出来。
        now_utc: 行时间戳。

    返回：实际落库的吊灯线（分），供回执文案使用。

    异常：
        `GateFailure`: 买入日收盘价非正（无行情）。
        `sqlite3.IntegrityError`: 唯一索引冲突等由 SQLite 抛出。

    副作用：向 `ratchet` 插一行。
    """
    if peak_close_cents <= 0:
        raise GateFailure(
            f"{plan['code']} 买入日 {plan['trade_date']} 没有有效收盘价，棘轮初值无从建立"
        )
    line_cents = (
        0 if atr_cents <= 0 else _ratchet.chandelier_cents(peak_close_cents, atr_cents)
    )
    conn.execute(
        "INSERT INTO ratchet (code, account_id, peak_close_cents, peak_date, chandelier_cents,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            str(plan["code"]),
            account_id,
            peak_close_cents,
            str(plan["trade_date"]),
            line_cents,
            now_utc,
            now_utc,
        ),
    )
    return line_cents


def _insert_stopcount(
    conn: Any,
    account_id: str,
    plan: dict[str, Any],
    now_utc: str,
) -> None:
    """首次买入：向 `stopcount` 写三行计数初值（契约 §2.3.3(4)）。

    功能：
        每持仓**固定三行**（`LINE_TYPES` 的「止损价 / 颈线 / 吊灯」），
        **即使线价为 0 也要写**——唯一索引 `uk_stopcount_code_account_id_line_type`
        以「三行齐」为结构约定；`below_days=0` 本身就是「买入当日未跌破」的真实语义。

    参数：
        conn: 已打开的连接（调用方已在写事务内）。
        account_id: 账户标识。
        plan: 买入计划。
        now_utc: 行时间戳。

    返回：无。

    异常：`sqlite3.IntegrityError`: 唯一索引冲突等由 SQLite 抛出。

    副作用：向 `stopcount` 插三行。
    """
    for line_type in LINE_TYPES:
        conn.execute(
            "INSERT INTO stopcount (code, account_id, line_type, below_days, last_date,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                str(plan["code"]),
                account_id,
                line_type,
                0,
                str(plan["trade_date"]),
                now_utc,
                now_utc,
            ),
        )


def trade_key(account_id: str, plan: dict[str, Any]) -> str:
    """把一笔买入计划拼成人读的判重键文本。

    功能：与卖出侧 `settle._plan_key` 同格式，方向改「买入」。

    参数：
        account_id: 账户标识。
        plan: 买入计划。

    返回：形如 `right 600036 2026-12-04 买入 1500 股 @4218`。

    异常：无。副作用：无。
    """
    return (
        f"{account_id} {plan['code']} {plan['trade_date']}"
        f" {SIDE_BUY} {int(plan['qty'])} 股 @{int(plan['price_cents'])}"
    )


def plan_receipts(
    account_id: str, plan: dict[str, Any], applied: bool = True
) -> list[dict[str, Any]]:
    """构造一笔买入的落库回执（文本与 JSON 共用，§5.3 四键）。

    功能：
        首批给四条回执：`trade` / `holding` / `ratchet` / `stopcount`（三线合并成一行，
        否则一次建仓要打 6 行）；加仓给两条：`trade` / `holding`（`update`）——
        加仓时 `ratchet` 与 `stopcount` 的行按契约「不动」，不产生回执。

        `applied` 决定 `line` 的措辞：真（已落库）用 §5.3 的「已写入」；假（预览）
        用「拟写入（未加 --commit）」。**JSON 的 `action` 两种情况都不变**，
        因为 §5.3 的 `action` 只有 insert/skip/update/delete 四值，预览不另立一值。

    参数：
        account_id: 账户标识。
        plan: 买入计划。
        applied: 是否真的写库（`--commit` 为真）。

    返回：回执项列表，每项四键 `table` / `action` / `key` / `line`。

    异常：无。副作用：无。
    """
    key = trade_key(account_id, plan)
    head = "inserted" if applied else "pending "
    tail = "已写入" if applied else "拟写入（未加 --commit）"
    items: list[dict[str, Any]] = [
        {
            "table": "trade",
            "action": "insert",
            "key": key,
            "line": f"{head}  trade  {key} {tail}",
        }
    ]
    qty = int(plan["qty"])
    cost_total = int(plan["cost_total_cents"])
    if is_add_position(plan):
        note = f"加仓，合并后 {int(plan['qty_new'])} 股"
        items.append(_settle._line_result("holding", "update", account_id, plan, note))
        return items
    items.append(
        _settle._line_result(
            "holding",
            "insert",
            account_id,
            plan,
            f"建仓 {qty} 股，成本 {cost_total} 分",
        )
    )
    items.append(
        _settle._line_result(
            "ratchet", "insert", account_id, plan, f"峰值与吊灯线初值{tail}"
        )
    )
    items.append(
        _settle._line_result(
            "stopcount", "insert", account_id, plan, f"三线计数行各一行{tail}"
        )
    )
    return items


def skip_receipt(account_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    """构造「该笔买入已存在、已跳过」的回执（§5.3 `skip`）。

    功能：重跑同一计划时打印一行 `skipped`，不拒绝、不产生第二行、不静默。

    参数：
        account_id: 账户标识。
        plan: 买入计划。

    返回：回执项。

    异常：无。副作用：无。
    """
    key = trade_key(account_id, plan)
    return {
        "table": "trade",
        "action": "skip",
        "key": key,
        "line": f"skipped  trade  {key} 已存在，未重复写入",
    }


def write_one_plan(
    conn: Any,
    account: Account,
    plan: dict[str, Any],
    display_name: str,
    now_utc: str,
    quotes: dict[str, tuple[int, int]],
) -> None:
    """把一笔买入写进四表并回写现金（一笔一个 `BEGIN IMMEDIATE`，契约 P-6）。

    功能：
        写入顺序固定 `trade` → `holding` → `ratchet` → `stopcount` → `account`；
        前四表的外键都指向 `account.id`。现金不增量算，写完 `trade` 调一次
        `settle._sync_cash` 按流水重放（契约 §2.3.4）。

        首批与加仓的写入集合不同：加仓不碰 `ratchet` / `stopcount`（行已存在，
        棘轮只随新高上移、`below_days` 不清零）。

    参数：
        conn: 已打开的连接。
        account: 账户（用 `account_id` 与 `principal_cents`）。
        plan: 买入计划（已通过 `validate_plan`）。
        display_name: 交易员中文名，拼 `reason` 用。
        now_utc: 行时间戳。
        quotes: `code -> (买入日收盘价, ATR14)`，只首批用到。

    返回：无。

    异常：
        `GateFailure`: 首批计划遇到已有持仓行；加仓计划找不到持仓行；无有效收盘价。
        `sqlite3.IntegrityError`: 约束冲突由 SQLite 抛出，本函数不吞。

    副作用：写四表与 `account.cash_cents`；本笔提交或整体回滚。
    """
    account_id = str(account.account_id)
    code = str(plan["code"])
    add = is_add_position(plan)
    row = _holding_row(conn, account_id, code)
    if not add and row is not None:
        raise GateFailure(
            f"{account_id} 已有 {code} 持仓（{int(row['qty'])} 股），首批建仓会撞唯一索引；"
            "该票的下一笔请用加仓计划（is_add_position=true）"
        )
    if add and row is None:
        raise GateFailure(
            f"{account_id} 没有 {code} 的持仓行，加仓计划无从合并"
            "（首批建仓请去掉 is_add_position）"
        )
    close_cents, atr_cents = quotes.get(code, (0, 0))
    with db.transaction(conn):
        _insert_buy_trade(conn, account_id, plan, display_name, now_utc)
        if add:
            _update_holding(conn, account_id, plan, now_utc)
        else:
            _insert_holding(conn, account_id, plan, now_utc)
            _insert_ratchet(conn, account_id, plan, close_cents, atr_cents, now_utc)
            _insert_stopcount(conn, account_id, plan, now_utc)
        _settle._sync_cash(conn, account, str(plan["trade_date"]), now_utc)


def settle_buys(
    conn: Any,
    account: Account,
    plans: list[dict[str, Any]],
    display_name: str,
    as_of_text: str,
    now_utc: str,
    quotes: dict[str, tuple[int, int]],
    commit: bool,
) -> list[dict[str, Any]]:
    """把一串买入计划落库（`settle-buys` 的唯一入口）。

    功能：
        按**计划数组的顺序**逐笔处理，**不重排**（按 code 排序会改变谁先占到现金）。
        每笔先过键校验，再看判重键：命中即 `skip` 并继续；未命中且 `commit` 为真
        则落库，为假只产出「打算写什么」的回执，一行都不写（契约 §2.3.1）。

        `plans` 为空数组时直接返回空列表——**不许**改成去遍历候选池自动建仓
        （红线 1，T-8）。

    参数：
        conn: 已打开的连接。
        account: 账户。
        plans: 买入计划数组（CLI 层从 `--plan` 文件读出，本层只收 list[dict]）。
        display_name: 交易员中文名。
        as_of_text: 结算日 `'YYYY-MM-DD'`。
        now_utc: 行时间戳。
        quotes: `code -> (收盘价, ATR14)`。
        commit: `False` 时只预览不写库。

    返回：落库回执列表，每项四键 `table` / `action` / `key` / `line`。

    异常：
        `GateFailure`: 计划缺键、股数非正、交易日与结算日不一致、或持仓行状态不符。
        `sqlite3.IntegrityError`: 约束冲突由 SQLite 抛出。

        **没钱买不是异常**：现金按 `trade` 流水重放，重放结果允许为负（初建库只拷
        部分历史时必然出现，种子库的 `leftlong` 就是一例）。此时照常写入、
        `account.cash_cents` 按负值原样回写，不抛 `GateFailure`——负现金是
        「流水不完整」的信号，不是「钱不够所以拒绝落库」。要挡超额买入只能用
        `plan_buy` 的 `affordable_qty`，不要指望落库段拦。

    副作用：
        `commit` 为真时逐笔写 `trade` / `holding` / `ratchet` / `stopcount` 与
        `account.cash_cents`；为假时只读库。
    """
    # ledger=legacy 时只在 commit 链路拒绝；预览（commit=False）不触发
    if commit:
        ledger.require_ledger_writable()
    results: list[dict[str, Any]] = []
    for index, plan in enumerate(plans):
        validate_plan(plan, index)
        # 现金按结算日重放，计划日与结算日不一致会让「当日现金」口径错位，直接拒绝
        if str(plan["trade_date"]) != as_of_text:
            raise GateFailure(
                f"--plan 第 {index + 1} 个元素 trade_date={plan['trade_date']}"
                f" 与命令结算日 {as_of_text} 不一致，拒绝落库（现金按结算日重放）"
            )
        if buy_trade_exists(conn, account.account_id, plan):
            results.append(skip_receipt(str(account.account_id), plan))
            continue
        if commit:
            write_one_plan(conn, account, plan, display_name, now_utc, quotes)
        results.extend(plan_receipts(str(account.account_id), plan, applied=commit))
    return results


# 本模块对外导出的名字
__all__ = [
    "ADD_POSITION_KEYS",
    "REQUIRED_PLAN_KEYS",
    "buy_trade_exists",
    "cost_px_cents",
    "is_add_position",
    "plan_receipts",
    "settle_buys",
    "skip_receipt",
    "stop_and_neckline",
    "trade_key",
    "validate_plan",
    "write_one_plan",
]

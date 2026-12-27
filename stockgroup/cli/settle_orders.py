"""`settle-orders` 子命令：执行上一交易日挂单计划（契约 cli-contracts.md 命令 15）。

功能：
    读上一交易日 `data/outputs/<prev>/trader_<id>_<prev>.json` 的 `orders` 与
    `d <= prev` 中日期最大的一份 `orders_carry_<id>_<d>.json`，按
    `ledger-write-contracts.md` §2.4.7 判成交（判定与落库段在
    `cli/settle_orders_fill.py`，本文件管输入、口径拒比、去重、carry 与输出）；
    执行日停牌（末根 `trade_date` 不等于执行日）顺延。`--commit` 时先落库
    （卖出走 `cli/trader_run.py:327 _commit_sells`，买入走
    `account/settle_buys.py:697 settle_buys`，两份实现一行不改），库提交成功后
    再原子写当日 carry 文件；缺省只判不写。

参数：
    命令行：`python -m stockgroup settle-orders <trader_id> <YYYY-MM-DD>
    [--db PATH] [--json] [--commit]`。

返回：
    `run_settle_orders()` 返回进程退出码：0 判定完成；2 门禁失败；3 数据缺失。

异常：
    无（`--json` 时 `DataMissingError` / `GateFailure` 在本模块翻成四字段失败
    JSON 并返回退出码；文本模式重新抛出，由 `cli.main()` 翻码）。

副作用：
    `--commit` 时写 `trade` / `holding` / `ratchet` / `stopcount` 与
    `account.cash_cents`，并在库提交成功后原子写
    `data/outputs/<执行日紧凑>/orders_carry_<id>_<执行日紧凑>.json`；
    不加 `--commit` 时库与 carry 文件零写入。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §15（L1456-1569）；
      `specs/001-stockgroup-pipeline/contracts/ledger-write-contracts.md` §2.4.7（L386-611）。
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.cli import settle_orders_fill, trader_run
from stockgroup.cli.report_io import load_json_object
from stockgroup.cli.schema import _display_path
from stockgroup.data import db
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import DataMissingError, GateFailure

# 上一交易日 trader 文件与 carry 文件的文件名模板（契约 §2.4.7.3 / §2.4.7.6）
_TRADER_FILE_TEMPLATE: str = "trader_{trader_id}_{day}.json"
_CARRY_FILE_TEMPLATE: str = "orders_carry_{trader_id}_{day}.json"


def run_settle_orders(args: argparse.Namespace) -> int:
    """`settle-orders` 的对外入口：把项目异常翻成契约要求的输出形态。

    功能：
        `--json` 模式下契约附录 D.2 要求失败也出 JSON，本函数自己捕获
        `DataMissingError` / `GateFailure` 并输出四字段失败形态；文本模式
        重新抛出，交给 `cli.main()` 打中文到标准错误并返回同一退出码。

    参数：
        args: 含 `trader_id`、`as_of`（已归一化 `date`）、`commit`（bool，缺省
            False）、`db`（可为 None）、`json_output`（bool）。

    返回：
        进程退出码：0 判定完成；2 门禁失败；3 数据缺失。

    异常：
        无（文本模式重新抛出原异常，由上层翻码）。

    副作用：
        读库与 outputs 产物；`--commit` 时写库与 carry 文件；打印文本或 JSON。
    """
    try:
        return _run_impl(args)
    except DataMissingError as err:
        if bool(getattr(args, "json_output", False)):
            return _emit_failure("data_missing", str(err), 3)
        raise
    except GateFailure as err:
        if bool(getattr(args, "json_output", False)):
            return _emit_failure("gate_failure", str(err), 2)
        raise


def _emit_failure(code: str, message: str, exit_code: int) -> int:
    """输出 `--json` 的失败形态并返回退出码（契约附录 D.2 四字段）。

    功能：
        失败时标准输出只写一行 `{"ok": false, "code", "message", "exit_code"}`，
        不写第二行；`code` 只用附录 D.2 的封闭集合。

    参数：
        code: 失败码（本节用 `gate_failure` / `data_missing`）。
        message: 面向人的中文原因。
        exit_code: 与 `code` 配对的退出码（2 或 3）。

    返回：
        传入的 `exit_code`，供调用方直接 `return`。

    异常：
        无。

    副作用：
        向标准输出写一行 JSON。
    """
    payload: dict[str, Any] = {
        "ok": False,
        "code": code,
        "message": message,
        "exit_code": exit_code,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return exit_code


def _run_impl(args: argparse.Namespace) -> int:
    """`settle-orders` 主流程：开连接与行情端口 → 判定/落库 → 打印回执。

    功能：
        库不存在先退 3（`db.connect` 会新建空文件，不能直接连）；连接与
        `HubDataPort` 都在本函数内关闭，落库事务必须在关闭前完成。

    参数：
        args: 已解析的命名空间。

    返回：
        进程退出码 0（失败由调用方 `run_settle_orders` 捕获转码）。

    异常：
        `DataMissingError`: 库文件不存在。
        `GateFailure`: 缺表、账户行缺、口径变更、carry 重复、买单缺 plan 等。

    副作用：
        打开并关闭 SQLite 连接与行情端口；`--commit` 时写库与 carry 文件。
    """
    db_path = Path(args.db) if args.db else config.DB_PATH
    if not db_path.exists():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )
    trader_id = str(args.trader_id)
    as_of_text = args.as_of.strftime(config.DATE_FORMAT_DASHED)
    commit = bool(getattr(args, "commit", False))
    conn = db.connect(db_path)
    port: HubDataPort | None = None
    try:
        trader_run.require_tables(conn, db_path)
        account = trader_run.load_account(conn, trader_id)
        port = HubDataPort(db_path)
        payload, skipped_lines = _settle_step(
            conn, port, account, trader_id, args.as_of, as_of_text, commit
        )
    finally:
        if port is not None:
            port.close()
        conn.close()
    _print_payload(payload, skipped_lines, commit, bool(args.json_output))
    return 0


def _settle_step(
    conn: Any,
    port: HubDataPort,
    account: Any,
    trader_id: str,
    as_of: Any,
    as_of_text: str,
    commit: bool,
) -> tuple[dict[str, Any], list[str]]:
    """读输入 → 口径拒比 → 冲突去重 → 判定 → 可选落库与写 carry → 组装回执。

    功能：
        按 §2.4.7 的判定顺序执行；口径拒比在去重与判定之前，先于任何落库动作。
        `--commit` 时先落库、库提交成功后再写 carry。

    参数：
        conn: 已打开的连接（`db.connect`）。
        port: 行情端口。
        account: 当前交易员的账户。
        trader_id: 账户标识。
        as_of: 执行日（`date`）。
        as_of_text: 执行日 `'YYYY-MM-DD'`。
        commit: 是否真落库并写 carry。

    返回：
        `(回执字典, 被 skip 的回执行文本列表)`。

    异常：
        `DataMissingError`: 取不到上一交易日、上一交易日 trader 文件缺文件或缺
            `orders` 键。
        `GateFailure`: 口径变更日拒比、carry 内部重复、买单缺 `plan`、落库失败、
            carry 写失败。

    副作用：
        `commit` 为真时写库四表与现金并写 carry 文件；否则只读库与 outputs。
    """
    prev = _require_prev(conn, as_of_text)
    new_orders = _load_prev_orders(trader_id, prev)
    carry_from, carry_orders = _load_carry(trader_id, prev)
    _reject_caliber_change(conn, prev, as_of_text)
    kept_carry, superseded = _drop_superseded(new_orders, carry_orders)
    all_orders = list(new_orders) + kept_carry
    verdict = settle_orders_fill.judge_orders(port, all_orders, as_of_text)
    payload = _build_payload(
        trader_id, as_of_text, commit, prev, carry_from, superseded, all_orders, verdict
    )
    skipped_lines: list[str] = []
    if commit:
        filled, skipped, skipped_lines, inserted = settle_orders_fill.commit_fills(
            conn, port, account, trader_id, as_of, as_of_text, verdict
        )
        payload["filled"] = filled
        payload["skipped"] = skipped
        _write_carry(trader_id, as_of_text, carry_from, verdict["carry"], inserted)
    return payload, skipped_lines


def _require_prev(conn: Any, as_of_text: str) -> str:
    """取上一交易日；取不到统一抛 `DataMissingError`（退 3）。

    功能：
        只复用 `cli/trader_run.py:663 prev_trading_day`（§2.4.7.2 不许另写第
        二份），把 None 翻成带日期的可读错误。

    参数：
        conn: 已打开的连接（`bar` 表已确认存在）。
        as_of_text: 执行日 `'YYYY-MM-DD'`。

    返回：
        上一交易日 `'YYYY-MM-DD'`。

    异常：
        `DataMissingError`: 库里没有更早的行情行。

    副作用：
        只读一次数据库。
    """
    prev = trader_run.prev_trading_day(conn, as_of_text)
    if prev is None:
        raise DataMissingError(
            f"取不到 {as_of_text} 的上一交易日：bar 表里没有更早的日线，无法承接挂单"
        )
    return prev


def _build_payload(
    trader_id: str,
    as_of_text: str,
    commit: bool,
    prev: str,
    carry_from: str,
    superseded: list[str],
    all_orders: list[dict[str, Any]],
    verdict: dict[str, Any],
) -> dict[str, Any]:
    """组装 §15.4 的 13 键回执（键序照契约，`filled`/`skipped` 先占位）。

    功能：
        纯组装，不落库；`--commit` 时调用方再用真实落库回执替换
        `filled` 与 `skipped`，未 `--commit` 时 `filled` 是判定成交的明细、
        `skipped` 恒为空数组（没有写库就没有被七元组拦下的）。

    参数：
        trader_id: 账户标识。
        as_of_text: 执行日 `'YYYY-MM-DD'`。
        commit: 是否 `--commit`。
        prev: 上一交易日。
        carry_from: 实际读到的 carry 日期或 `"none"`。
        superseded: 被新挂单作废的 `<code>/<side>` 列表。
        all_orders: 参与判定的挂单列表（决定 `orders` 数）。
        verdict: `judge_orders` 的结果。

    返回：
        回执字典。

    异常：
        无。

    副作用：
        无。
    """
    return {
        "ok": True,
        "trader_id": trader_id,
        "as_of": as_of_text,
        "committed": commit,
        "prev_trading_day": prev,
        "carry_from": carry_from,
        "orders": len(all_orders),
        "filled": verdict["filled"],
        "untouched": verdict["untouched"],
        "deferred": verdict["deferred"],
        "superseded": superseded,
        "will_carry": len(verdict["carry"]),
        "skipped": [],
    }


def _load_prev_orders(trader_id: str, prev_text: str) -> list[dict[str, Any]]:
    """读上一交易日 trader 文件的 `orders` 数组（缺文件或缺键 → 退 3）。

    功能：
        路径固定 `config.OUTPUTS_DIR/<prev 紧凑>/trader_<id>_<prev 紧凑>.json`；
        文件不存在、解析失败、顶层非对象、缺 `orders` 键或不是数组一律
        `DataMissingError`（不许静默当空集退 0）。数组元素不是对象属「数据在
        但不对」，抛 `GateFailure`。

    参数：
        trader_id: 账户标识。
        prev_text: 上一交易日 `'YYYY-MM-DD'`。

    返回：
        挂单数组的浅拷贝列表。

    异常：
        `DataMissingError`: 文件缺失、解析失败、缺 `orders` 数组。
        `GateFailure`: 某条挂单不是 JSON 对象。

    副作用：
        只读一个 JSON 文件。
    """
    prev_compact = _compact_date(prev_text)
    path = (
        config.OUTPUTS_DIR
        / prev_compact
        / _TRADER_FILE_TEMPLATE.format(trader_id=trader_id, day=prev_compact)
    )
    payload = load_json_object(path, "上一交易日挂单计划")
    # trader=legacy 的产物不进程序执行链；预览路径也经此函数，故一并拒绝
    if payload.get("legacy_artifact") is True:
        raise GateFailure("trader=legacy：旧 Bot 产物不进入程序执行链")
    orders = payload.get("orders")
    if not isinstance(orders, list):
        raise DataMissingError(
            f"上一交易日挂单计划缺 orders 数组：{_display_path(path)}"
        )
    for index, order in enumerate(orders):
        if not isinstance(order, dict):
            raise GateFailure(
                f"上一交易日挂单计划第 {index + 1} 条不是对象：{_display_path(path)}"
            )
    return [dict(order) for order in orders]


def _load_carry(trader_id: str, prev_text: str) -> tuple[str, list[dict[str, Any]]]:
    """找 `d <= prev` 中日期最大的一份 carry 文件并读出其 orders。

    功能：
        候选目录名必须是 8 位数字日期目录，文件名 `orders_carry_<id>_<同名>.json`
        必须与目录名一致（防止把别的日期的文件当成这天的）；一份都没有返回
        `("none", [])`，回执里打 `carry_from=none`。

    参数：
        trader_id: 账户标识。
        prev_text: 上一交易日 `'YYYY-MM-DD'`。

    返回：
        `(carry_from, orders)`；`carry_from` 是实际读到的日期 `'YYYY-MM-DD'`
        或 `"none"`。

    异常：
        `DataMissingError`: carry 文件缺 `orders` 数组或解析失败。
        `GateFailure`: 某条 carry 挂单不是 JSON 对象。

    副作用：
        遍历 `config.OUTPUTS_DIR` 只读目录项，至多读一个 JSON 文件。
    """
    prev_compact = _compact_date(prev_text)
    best_day = ""
    best_path: Path | None = None
    base = config.OUTPUTS_DIR
    if base.is_dir():
        for day_dir in sorted(base.iterdir()):
            day = day_dir.name
            if not day_dir.is_dir() or len(day) != 8 or not day.isdigit():
                continue
            if day > prev_compact:
                continue
            candidate = day_dir / _CARRY_FILE_TEMPLATE.format(
                trader_id=trader_id, day=day
            )
            if candidate.is_file() and day > best_day:
                best_day = day
                best_path = candidate
    if best_path is None:
        return "none", []
    payload = load_json_object(best_path, "历史顺延 carry 文件")
    orders = payload.get("orders")
    if not isinstance(orders, list):
        raise DataMissingError(
            f"历史顺延 carry 文件缺 orders 数组：{_display_path(best_path)}"
        )
    for index, order in enumerate(orders):
        if not isinstance(order, dict):
            raise GateFailure(
                f"历史顺延 carry 文件第 {index + 1} 条不是对象：{_display_path(best_path)}"
            )
    return _dashed_date(best_day), [dict(order) for order in orders]


def _reject_caliber_change(conn: Any, prev_text: str, as_of_text: str) -> None:
    """口径变更日拒比：prev 之后、执行日及之前有任何 caliber 行即门禁失败。

    功能：
        照抄 `ledger-write-contracts.md` §2.4.5 / §2.4.7.8 的 SQL：
        `effective_date > prev AND effective_date <= as_of` 非空 → `GateFailure`，
        `message` 逐项点明变更的 `item` 与 `effective_date`；本检查先于任何
        落库与写盘，失败即零写入。

    参数：
        conn: 已打开的连接。
        prev_text: 上一交易日 `'YYYY-MM-DD'`。
        as_of_text: 执行日 `'YYYY-MM-DD'`。

    返回：无（无变更即返回）。

    异常：
        `GateFailure`: 库缺 `caliber` 表，或区间内存在口径变更行。

    副作用：
        只读一次数据库。
    """
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'caliber'"
    ).fetchone()
    if row is None:
        raise GateFailure(
            "库缺 caliber 表，无法核对跨日口径变更（请先执行 init 与迁移）"
        )
    rows = conn.execute(
        "SELECT effective_date, item FROM caliber"
        " WHERE effective_date > ? AND effective_date <= ?"
        " ORDER BY effective_date, item",
        (prev_text, as_of_text),
    ).fetchall()
    if not rows:
        return
    detail = "、".join(f"{item}@{effective_date}" for effective_date, item in rows)
    raise GateFailure(
        f"跨日口径变更拒绝执行：{prev_text} 之后、{as_of_text} 及之前存在 "
        f"{len(rows)} 条口径变更：{detail}"
    )


def _drop_superseded(
    new_orders: list[dict[str, Any]], carry_orders: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """当日新挂单与 carry 同 `(code, side)` 时保留新单、作废旧 carry 条目。

    功能：
        冲突维度是 `(code, side)` 不是 `code`；carry 内部同一键出现两条 →
        `GateFailure`（不能替它选一条）。被作废的 carry 条目不判、不落库、
        不进新 carry，回执以 `<code>/<side>` 形态记入 `superseded`。

    参数：
        new_orders: 上一交易日 trader 文件的新挂单。
        carry_orders: 历史 carry 读出的挂单。

    返回：
        `(保留下来的 carry 挂单, superseded 文本列表)`。

    异常：
        `GateFailure`: carry 内部同 `(code, side)` 重复。

    副作用：
        无（只读内存列表）。
    """
    seen: set[tuple[str, str]] = set()
    for order in carry_orders:
        key = _order_key(order)
        if key in seen:
            raise GateFailure(
                f"历史 carry 里同一 (code, side) 出现两条：{key[0]}/{key[1]}，拒绝替它选一条"
            )
        seen.add(key)
    new_keys = {_order_key(order) for order in new_orders}
    kept = [order for order in carry_orders if _order_key(order) not in new_keys]
    superseded = [f"{code}/{side}" for code, side in sorted(seen & new_keys)]
    return kept, superseded


def _order_key(order: dict[str, Any]) -> tuple[str, str]:
    """取一条挂单的冲突键 `(code, side)`。

    功能：冲突判定与去重都只认这两列（契约 §2.4.7.6）。

    参数：
        order: 单条挂单计划。

    返回：
        `(code, side)` 字符串二元组；缺键按空串。

    异常：
        无。

    副作用：
        无。
    """
    return (str(order.get("code", "")), str(order.get("side", "")))


def _write_carry(
    trader_id: str,
    as_of_text: str,
    carry_from: str,
    carry_orders: list[dict[str, Any]],
    inserted: int,
) -> None:
    """原子写当日 carry 文件（先 `*.tmp` 再 `os.replace`）；写失败不回滚库、退 2。

    功能：
        路径 `config.OUTPUTS_DIR/<执行日紧凑>/orders_carry_<id>_<执行日紧凑>.json`；
        顶层对象 `{"trader_id","as_of","carry_from","orders"}`；累积整份覆盖，
        本日全结清也照写 `orders: []`。写失败改抛 `GateFailure`，`message`
        写明已落库笔数与 carry 目标路径（库已提交不回滚）。

    参数：
        trader_id: 账户标识。
        as_of_text: 执行日 `'YYYY-MM-DD'`。
        carry_from: 实际读到的 carry 日期或 `"none"`。
        carry_orders: 执行日结束后仍未结的挂单列表。
        inserted: 本次已落库成交笔数（只用于失败文案）。

    返回：无。

    异常：
        `GateFailure`: 目录创建、临时文件写入或替换失败。

    副作用：
        创建目录并写一个 JSON 文件（先写 `*.tmp` 再替换）。
    """
    day_compact = _compact_date(as_of_text)
    out_dir = config.OUTPUTS_DIR / day_compact
    path = out_dir / _CARRY_FILE_TEMPLATE.format(trader_id=trader_id, day=day_compact)
    payload: dict[str, Any] = {
        "trader_id": trader_id,
        "as_of": as_of_text,
        "carry_from": carry_from,
        "orders": carry_orders,
    }
    tmp = path.with_name(path.name + ".tmp")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(tmp, path)
    except OSError as err:
        raise GateFailure(
            f"库已落库 {inserted} 笔、carry 未写，需补写：{_display_path(path)}（{err}）"
        ) from err


def _print_payload(
    payload: dict[str, Any], skipped_lines: list[str], commit: bool, json_output: bool
) -> None:
    """按 `--json` 或文本形态打印回执（非 `--commit` 用未来式 `will_carry`）。

    功能：
        `--json` 只写一行整包（键序照 §15.4：13 键）；文本先打一行摘要
        （含 prev_trading_day / carry_from / orders / filled / untouched /
        deferred / superseded / will_carry|carried / skipped），`carry_from=none`
        时单独再打一行，随后逐条明细与被 skip 的回执行。

    参数：
        payload: 回执字典。
        skipped_lines: 被 skip 的回执行文本。
        commit: 是否真写库（决定用 `carried=` 还是 `will_carry=`）。
        json_output: 是否 `--json`。

    返回：无。

    异常：无。

    副作用：
        写标准输出。
    """
    if json_output:
        print(json.dumps(payload, ensure_ascii=False))
        return
    carry_label = "carried" if commit else "will_carry"
    print(
        f"settle-orders trader={payload['trader_id']} as_of={payload['as_of']} "
        f"prev_trading_day={payload['prev_trading_day']} carry_from={payload['carry_from']} "
        f"orders={payload['orders']} filled={len(payload['filled'])} "
        f"untouched={len(payload['untouched'])} deferred={len(payload['deferred'])} "
        f"superseded={len(payload['superseded'])} {carry_label}={payload['will_carry']} "
        f"skipped={len(payload['skipped'])}"
    )
    if payload["carry_from"] == "none":
        print("carry_from=none")
    for item in payload["filled"]:
        print(
            f"filled  {item['code']}/{item['side']}  price_cents={item['price_cents']} "
            f"qty={item.get('qty', 0)}"
        )
    for item in payload["untouched"]:
        print(
            f"untouched  {item['code']}/{item['side']}  price_cents={item['price_cents']}"
        )
    for item in payload["deferred"]:
        print(
            f"deferred  {item['code']}/{item['side']}  cause={item.get('cause', '停牌顺延')}"
        )
    for text in payload["superseded"]:
        print(f"superseded={text}")
    for line in skipped_lines:
        print(line)
    if not commit:
        print("（未加 --commit，以上为判定预览，库与 carry 文件均未写入）")


def _compact_date(dashed: str) -> str:
    """把 `YYYY-MM-DD` 转成紧凑 `YYYYMMDD`（与 outputs 子目录名一致）。

    功能：仅做格式转换，不校验日期合法性（入参来自 `prev_trading_day` 或
        `parse_date` 归一化结果，格式已知为带横线）。

    参数：
        dashed: 带横线日期文本。

    返回：
        8 位紧凑日期文本。

    异常：
        `ValueError`: 文本不是合法 `YYYY-MM-DD`。

    副作用：
        无。
    """
    return datetime.strptime(dashed, config.DATE_FORMAT_DASHED).strftime(
        config.DATE_FORMAT_COMPACT
    )


def _dashed_date(compact: str) -> str:
    """把紧凑 `YYYYMMDD` 转成 `YYYY-MM-DD`。

    功能：`carry_from` 在回执里用带横线格式（契约 §15.4 示例 `"2026-12-10"`）。

    参数：
        compact: 8 位紧凑日期文本。

    返回：
        带横线日期文本。

    异常：
        `ValueError`: 文本不是合法 `YYYYMMDD`。

    副作用：
        无。
    """
    return datetime.strptime(compact, config.DATE_FORMAT_COMPACT).strftime(
        config.DATE_FORMAT_DASHED
    )

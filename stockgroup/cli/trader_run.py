"""`trader` 子命令的实现：单个交易员跑一次决策并出复盘四段。

功能：
    把 `commands.py` 里 `cmd_trader` 的函数体搬到这里，只为守住 `plan.md` Q-23
    的「Python 单文件 ≤ 600 行」（`coding-standard-compliance.md:123`，
    开发经理 2026-12-05 裁定）——`commands.py` 已 603 行，再往里写两百行就超限。

    本模块按顺序做五件事：
    ㈠ 读账户（`account`）、在手持仓（`holding`）、截至当日的成交（`trade`）；
    ㈡ 按成交流水重放，算当日与前一日各自的总资产；
    ㈢ 过四等式校验（不平即抛，绝不出不平的账）；
    ㈣ 用 `HubDataPort` 跑该交易员的 `apply_stops`（次日挂单）与 `scan_candidates`；
    ㈤ 交给 `cli/trader_view.py` 渲染成 JSON 或中文文本。

    **默认只读**：不加 `--commit` 时 `trade` / `holding` 的落库一条都不会发生，
    本模块一条 `INSERT` / `UPDATE` 都不走（契约 `cli-contracts.md:197` 原文
    「不写数据库，只读复盘」）。加 `--commit` 时才转调
    `account/settle.py::settle_sells`，在一个 `BEGIN IMMEDIATE` 里写
    `trade` / `holding` / `ratchet` / `stopcount` 四表并回写 `account.cash_cents`
    （口径见 `contracts/ledger-write-contracts.md`）。

参数：无（由 `run_trader(namespace)` 收一个 `argparse.Namespace`）。
返回：`run_trader` 返回进程退出码。
异常：`DataMissingError`（库文件不在）、`GateFailure`（缺表、账户行缺失、四等式不平、
      落库时持仓行缺失或现金重放为负）。
副作用：打开一个 SQLite 连接与一个 `HubDataPort`；向标准输出打印；
      仅当 `--commit` 为真时写四表与 `account.cash_cents`，否则不写任何表。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 6、
      `trader-contracts.md` §2.2~§2.6、`data-model.md` §2.2~§2.3。
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.account import ledger
from stockgroup.account.models import SIDE_SELL, Account, Holding
from stockgroup.account.ratchet_refresh import (
    refresh_neckline,
    refresh_ratchet,
    refresh_stopcount,
)
from stockgroup.account.settle import settle_sells
from stockgroup.account.settle_buys import settle_buys
from stockgroup.cli import trader_view
from stockgroup.cli.buy_orders import build_buy_orders
from stockgroup.cli.monitors import monitors_payload
from stockgroup.cli.schema import _display_path
from stockgroup.data import db
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import DataMissingError, GateFailure, UsageError
from stockgroup.pipeline.progress import now_utc_text
from stockgroup.traders import get_trader_class
from stockgroup.traders.leftlong import count_gates_2345_passed

# ATR14 只有一处实现：与 `traders/leftlong.py:32` 同样的用法，不复制第二份
from stockgroup.traders.rightlong import _MA60_WINDOW, _atr14, ma60_neckline_cents

# `trader` 要读的四张表；缺任一张都说明库没跑到该跑的阶段
_REQUIRED_TABLES: tuple[str, ...] = ("bar", "account", "holding", "trade")

# trader=legacy 时旧 Bot 产物的相对路径模板（相对 BOT_ROOT/groups/股票投资组）
_LEGACY_TRADER_FILES: dict[str, str] = {
    "rightlong": "右侧长期持有交易员/output/右侧长期持有_复盘与挂单_{day}.md",
    "leftlong": "左侧长期持有交易员/output/左侧长期持有_复盘_{day}.md",
    "right": "右侧交易员/output/右侧交易员_复盘与挂单_{day}.md",
}


def _legacy_artifact_path(trader_id: str, as_of_text: str) -> Path:
    """给出 trader=legacy 时旧 Bot 产物应位于的路径。

    功能：
        把交易员标识与跑批日拼成只读区 `D:\\AI文档\\BOT\\groups\\股票投资组`
        下三份旧复盘 md 的路径；模板见 `_LEGACY_TRADER_FILES`，日期用紧凑
        `YYYYMMDD`。

    参数：
        trader_id: 账户标识（`rightlong` / `leftlong` / `right`）。
        as_of_text: 跑批日 `'YYYY-MM-DD'`。

    返回：
        旧 Bot 产物路径；未知标识返回一个不存在的占位路径，由调用方按缺件处理。

    异常：无。

    副作用：无（只拼路径，不读不写）。
    """
    compact = as_of_text.replace("-", "")
    template = _LEGACY_TRADER_FILES.get(str(trader_id))
    base = config.BOT_ROOT / "groups" / "股票投资组"
    if template is None:
        return base / f"unknown_{trader_id}_{compact}.md"
    return base / template.format(day=compact)


def run_trader(args: argparse.Namespace) -> int:
    """`trader` 子命令的入口。

    功能：
        读账户 → 套止损甲乙丙 → 出复盘四段 → 出次日挂单计划 → 打印；
        `--commit` 为真时再把已定价的卖出决策落库。
        任一只股票缺数据不会中断整体：该只在该判据上跳过，
        缺口通过候选数、离场条数与 `last_cents=null` 如实暴露。

    参数：
        args: 含 `trader_id`（已在 `choices` 里限定）、`as_of`（已归一化的 `date`）、
            `commit`（bool，缺省 False）、`db`（可为 None）、`json_output`（bool）。

    返回：
        进程退出码：恒为 0（账户行缺失或四等式不平时抛异常，由
        `cli.main()` 按类型翻成退出码 2）。

    异常：
        `DataMissingError`: 库文件不存在。
        `GateFailure`: 缺必需的表、`account` 表里没有该账户行、四等式不平，
            或落库时持仓行缺失 / 卖出股数超过持仓 / 现金重放为负。

    副作用：
        打开 SQLite 连接与 `HubDataPort`；打印文本或 JSON；
        `--commit` 时写 `trade` / `holding` / `ratchet` / `stopcount` 四表
        并回写 `account.cash_cents`，不加则一行都不写。
    """
    db_path = Path(args.db) if args.db else config.DB_PATH
    if not db_path.exists():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )

    conn = db.connect(db_path)
    port: HubDataPort | None = None
    try:
        require_tables(conn, db_path)
        account = load_account(conn, str(args.trader_id))
        as_of_text = args.as_of.strftime(config.DATE_FORMAT_DASHED)
        # 行情库与账户库是同一个文件：直接用同一路径建端口，避免两处口径漂移
        port = HubDataPort(db_path)
        payload = build_payload(conn, port, account, args.as_of, as_of_text)
        # 只消费 build_payload 的裁决结果：带 legacy 标记的产物不得落程序账本
        if getattr(args, "commit", False) and payload.get("legacy_artifact") is True:
            raise GateFailure(
                "trader=legacy：旧 Bot 交易员产物不得落程序账本（--commit 被拒绝）"
            )
        # 落库段必须留在 finally 之前：事务要用这条连接，连接一关就写不进去了
        if getattr(args, "commit", False):
            # Q-6：卖出落库与棘轮/stopcount 刷新走同一个入口，run --commit 也调它
            writes = commit_one(conn, account, payload, args.as_of, as_of_text, port)
            payload["committed"] = writes["receipts"]
    finally:
        if port is not None:
            port.close()
        conn.close()

    if args.json_output:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for line in trader_view.render_text(payload):
            print(line)
        # 落库回执只走标准输出、不进复盘四段：四段的文案与顺序是契约钉死的
        for item in payload.get("committed", []):
            print(item["line"])
    return 0


def load_plan_file(path: Path) -> list[dict[str, Any]]:
    """读 `--plan` 指定的买入计划文件（读文件在 CLI 层做，契约 §2.3.1）。

    功能：
        顶层必须是**数组**（不是 `{"plans": [...]}`）；元素形态即 `plan_buy`
        的两处 return。这里只管「文件能不能读、是不是 JSON 数组」，元素级的键
        校验归 `account/settle_buys.py::validate_plan`（一份逻辑只有一个实现）。
        读取失败一律按**用法错误**（退出码 1）报，不抛门禁失败——文件写错是
        调用方输入问题，不是「数据在但不对」。

    参数：
        path: `--plan` 给出的文件路径。

    返回：计划数组；文件是空数组时返回 `[]`（契约 §2.3.8 红线 1：不批量建仓）。

    异常：
        `UsageError`: 文件不存在、不是合法 UTF-8、不是合法 JSON、顶层不是数组。

    副作用：只读一个文件。
    """
    if not path.exists():
        raise UsageError(f"--plan 文件不存在：{_display_path(path)}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise UsageError(f"--plan 文件读不了：{_display_path(path)}（{err}）") from err
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        raise UsageError(
            f"--plan 文件不是合法 JSON：{_display_path(path)}（{err}）"
        ) from err
    if not isinstance(data, list):
        raise UsageError(
            f"--plan 顶层必须是数组，实际是 {type(data).__name__}"
            "（契约 §2.3.2：元素即 plan_buy 的原样返回）"
        )
    return data


def buy_quotes(
    port: HubDataPort, plans: list[dict[str, Any]], as_of_text: str
) -> dict[str, tuple[int, int]]:
    """取每只计划标的的「买入日收盘价 + ATR14」（`ratchet` 初值要用）。

    功能：
        `ratchet` 的峰值取**买入日收盘价**（不是买入价），吊灯线 = 峰值 − 3×ATR14；
        两个量都来自 `bar` 表，由本函数一次取齐交给落库段，落库段自己不再读行情。

        ATR14 复用 `traders/rightlong.py::_atr14`，不另写一份——`leftlong.py:32`
        已是同样用法。bar 不足 15 根时 `_atr14` 返回 0，落库段据此把吊灯线落 `0`
        （fail-closed，见 `account/settle_buys.py::_insert_ratchet`）。

    参数：
        port: 行情端口。
        plans: 买入计划数组。
        as_of_text: 结算日 `'YYYY-MM-DD'`。

    返回：`code -> (收盘价, ATR14)`；当日无 K 线的标的落 `(0, 0)`，由落库段拒绝。

    异常：无（无行情按 `(0, 0)` 返回，不猜价格）。

    副作用：只读行情。
    """
    quotes: dict[str, tuple[int, int]] = {}
    for plan in plans:
        code = str(plan["code"])
        if code in quotes:
            continue
        bars = port.bars(code, as_of_text, config.ATR_WINDOW + 1)
        if not bars:
            quotes[code] = (0, 0)
            continue
        quotes[code] = (int(bars[-1]["close_cents"]), _atr14(bars))
    return quotes


def settle_buys_run(args: argparse.Namespace) -> int:
    """`settle-buys` 子命令的入口。

    功能：
        读 `--plan` → 校验库与账户 → 逐笔落库（`--commit` 为假时只出预览）→
        打印回执。`--json` 时先跑一遍 `build_payload`，使输出的顶层字段与
        `trader --json --commit` 同构（契约 §2.3.1），再追加 `committed` 数组；
        文本模式只打回执——本命令是落库动作，不需要四段复盘占屏幕。

        每笔买入一个 `BEGIN IMMEDIATE`（P-6 逐笔独立事务），允许部分建仓：
        第 3 笔失败时前两笔已在库里，属真实成交，不回滚。

    参数：
        args: 含 `trader_id`（已在 `choices` 里限定）、`as_of`（已归一化的 `date`）、
            `plan`（`--plan` 路径，必填）、`commit`（bool，缺省 False）、
            `db`（可为 None）、`json_output`（bool）。

    返回：进程退出码：恒为 0（失败抛异常，由 `cli.main()` 按类型翻码）。

    异常：
        `DataMissingError`: 库文件不存在。
        `UsageError`: `--plan` 文件不存在或不是合法 JSON 数组。
        `GateFailure`: 缺必需表、账户行缺失、计划缺键、持仓行状态不符、现金重放为负。
        `sqlite3.IntegrityError`: 约束冲突由 SQLite 抛出，本模块不吞。

    副作用：
        打开 SQLite 连接与 `HubDataPort`；打印文本或 JSON；
        `--commit` 为真时逐笔写 `trade` / `holding` / `ratchet` / `stopcount`
        并回写 `account.cash_cents`，否则一行都不写。
    """
    db_path = Path(args.db) if args.db else config.DB_PATH
    if not db_path.exists():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )
    plans = load_plan_file(Path(args.plan))
    commit = bool(getattr(args, "commit", False))
    payload, receipts = _settle_buys_in_db(db_path, plans, args, commit)
    _print_settle_receipts(payload, receipts, commit)
    return 0


def _settle_buys_in_db(
    db_path: Path,
    plans: list[dict[str, Any]],
    args: argparse.Namespace,
    commit: bool,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """在一条连接内完成 `settle-buys` 的读写，返回 `(payload, 回执)`。

    功能：
        从 `settle_buys_run` 里拆出来，让入口函数回到 60 行以内（规范硬约束）。
        `payload` 只有 `--json` 才非 None（与 `trader --json --commit` 同构要靠
        `build_payload` 的顶层键）；回执恒有值。连接与行情端口都只在本函数内存活，
        落库事务必须在其关闭前完成——连接一关就写不进去了。

    参数：
        db_path: 库文件路径（已确认存在）。
        plans: `--plan` 读出的买入计划数组。
        args: 已解析的命名空间（用 `trader_id` / `as_of` / `json_output`）。
        commit: 是否真写库。

    返回：`(payload 或 None, 回执列表)`。

    异常：
        `GateFailure`: 缺必需表、账户行缺失、计划缺键、持仓行状态不符、现金重放为负。
        `sqlite3.IntegrityError`: 约束冲突由 SQLite 抛出，本函数不吞。

    副作用：打开并关闭 SQLite 连接与 `HubDataPort`；`commit` 为真时写四表与现金。
    """
    conn = db.connect(db_path)
    port: HubDataPort | None = None
    payload: dict[str, Any] | None = None
    try:
        require_tables(conn, db_path)
        account = load_account(conn, str(args.trader_id))
        as_of_text = args.as_of.strftime(config.DATE_FORMAT_DASHED)
        port = HubDataPort(db_path)
        # JSON 模式才跑决策：与 `trader --json --commit` 同构要靠 build_payload 的顶层键
        if args.json_output:
            payload = build_payload(conn, port, account, args.as_of, as_of_text)
        trader = get_trader_class(str(account.account_id))()
        trader.conn = conn
        # 只有真落库才需要价格：预览不读行情，也就不可能因为缺 K 线而报错
        quotes = buy_quotes(port, plans, as_of_text) if commit else {}
        receipts = settle_buys(
            conn,
            account,
            plans,
            str(trader.display_name),
            as_of_text,
            now_utc_text(),
            quotes,
            commit,
        )
    finally:
        if port is not None:
            port.close()
        conn.close()
    return payload, receipts


def _print_settle_receipts(
    payload: dict[str, Any] | None, receipts: list[dict[str, Any]], commit: bool
) -> None:
    """打印 `settle-buys` 的结果：JSON 模式出整包，文本模式只出回执。

    功能：
        `--json` 时把回执挂到 `payload["committed"]`（契约 §2.3.1 要求顶层与
        `trader --json --commit` 同构后再追加 `committed`）；文本模式逐行打回执，
        未加 `--commit` 时末尾补一句「以上为预览，未写库」——防误判库已变。

    参数：
        payload: `build_payload` 的结果；None 表示文本模式。
        receipts: 落库回执列表。
        commit: 是否真写库（只影响末尾那句预览提示）。

    返回：无。

    异常：无。

    副作用：写标准输出。
    """
    if payload is not None:
        payload["committed"] = receipts
        print(json.dumps(payload, ensure_ascii=False))
        return
    for item in receipts:
        print(item["line"])
    if not commit:
        print("（未加 --commit，以上为预览，未写库）")


def _commit_sells(
    conn: Any,
    account: Account,
    orders: list[dict[str, Any]],
    as_of: Any,
    as_of_text: str,
) -> list[dict[str, Any]]:
    """把当日已定价的卖出决策落进四表并回写现金（`--commit` 的唯一入口）。

    功能：
        ① 取该账户的策略实例（只为调 `sell()` 取费率与净得，纯计算、不读实例状态）；
        ② 从库里现读在手持仓（不信任调用方传入的旧快照）；
        ③ 交给 `account/settle.py::settle_sells` 在一个 `BEGIN IMMEDIATE` 里写
        `trade` / `holding` / `ratchet` / `stopcount` 四表并回写 `account.cash_cents`。

        本函数**不**判断哪条决策该落库：判据（`price_cents` 非空且 `deferred` 为
        `False`）只在 `account/settle.py::is_settleable` 有一处实现，这里只把
        `payload["orders"]` 原样交过去。

    参数：
        conn: 已打开的连接（调用方在 `finally` 之前调用，事务要用它）。
        account: 当前交易员的账户。
        orders: `build_payload` 产出的次日挂单计划。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：落库回执列表，每项含 `table` / `action` / `key` / `line`。

    异常：
        `GateFailure`: 持仓行缺失、卖出股数超持仓、现金重放为负、账户行缺失。
        `sqlite3.IntegrityError`: 列约束或外键被违反（整笔回滚后向上抛）。

    副作用：写四表与 `account.cash_cents`；事务提交或整体回滚。
    """
    trader = get_trader_class(str(account.account_id))()
    trader.conn = conn
    return settle_sells(
        conn,
        account,
        load_holdings(conn, account.account_id, as_of_text),
        orders,
        trader,
        as_of,
        as_of_text,
        now_utc_text(),
    )


def commit_one(
    conn: Any,
    account: Account,
    payload: dict[str, Any],
    as_of: Any,
    as_of_text: str,
    port: HubDataPort,
) -> dict[str, Any]:
    """`--commit` 的唯一共用入口：先落卖出，再刷新棘轮与 stopcount（裁定 Q-6）。

    功能：
        `trader --commit` 与 `run --commit` 落库段走同一份实现——不得两处各写
        一套刷新（契约 `daily-write-gaps-contracts.md` §3.2 第 7 条）：
        ① 调 `_commit_sells` 落卖出决策（判据、事务、幂等不变）；
        ② 从库里现读在手持仓（卖出之后的那份），调
        `ratchet_refresh.refresh_ratchet`、`refresh_neckline`（右长颈线刷当日 MA60，
        裁定 #4）与 `refresh_stopcount`（Q-5 ATR 15 根、Q-7 停牌日不推进 `last_date`）。
        刷新与卖出不在同一个事务里：卖出已提交，刷新若失败不回滚卖出（卖出是
        成交事实，刷新只是日终派生表）。

    参数：
        conn: 已打开的连接（调用方须在 `finally` 之前调用）。
        account: 当前交易员的账户。
        payload: `build_payload` 的产物，取其中的 `orders`。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。
        port: 只读行情端口（刷新取当日收盘价与 ATR）。

    返回：
        `{"receipts": 卖出落库回执列表, "ratchet": 棘轮刷新回执,
        "neckline": 右长颈线刷新回执, "stopcount": stopcount 刷新回执}`。

    异常：
        `GateFailure`: 卖出落库的既有校验（持仓行缺失、股数超持仓）。
        `sqlite3.IntegrityError`: 由 SQLite 抛出，本模块不吞。

    副作用：写 `trade` / `holding` / `account.cash_cents`（经 settle_sells），
        再写 `ratchet` / `stopcount` 两张派生表。
    """
    now_utc = now_utc_text()
    # 只把卖出决策交给 settle_sells：orders 现在含买入挂单（G-1），买侧是 settle-orders 的事
    sell_orders = [
        order for order in payload["orders"] if str(order.get("side")) == SIDE_SELL
    ]
    receipts = _commit_sells(conn, account, sell_orders, as_of, as_of_text)
    # 卖出之后的在手持仓（被清仓的票已不在表里，刷新自然跳过）
    holdings = load_holdings(conn, account.account_id, as_of_text)
    ratchet_receipts = refresh_ratchet(
        conn, account.account_id, holdings, port, as_of_text, now_utc
    )
    # 右长颈线刷成当日 MA60，必须在 refresh_stopcount 之前（裁定 #4）
    neckline_receipts = refresh_neckline(
        conn, account.account_id, holdings, port, as_of_text, now_utc
    )
    stopcount_receipts = refresh_stopcount(
        conn, account.account_id, holdings, port, as_of_text, now_utc
    )
    return {
        "receipts": receipts,
        "ratchet": ratchet_receipts,
        "neckline": neckline_receipts,
        "stopcount": stopcount_receipts,
    }


def require_tables(conn: Any, db_path: Path) -> None:
    """确认四张必需的表都在。

    功能：
        `trader` 要同时读行情（`bar`）与账户（`account` / `holding` / `trade`），
        缺任一张都说明库没跑到该跑的阶段。一次性查清再报，避免读到一半才发现。

    参数：
        conn: 已打开的连接。
        db_path: 库路径，只用于报错文案。

    返回：无（校验通过即返回）。

    异常：
        `GateFailure`: 缺任一张表（数据在但不对，退出码 2）。

    副作用：只读 `sqlite_master`。
    """
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    existing = {str(row[0]) for row in rows}
    missing = [name for name in _REQUIRED_TABLES if name not in existing]
    if missing:
        raise GateFailure(
            f"库 {_display_path(db_path)} 缺表 {missing}，请先执行 init 与 ingest 灌库"
        )


def load_account(conn: Any, trader_id: str) -> Account:
    """读一个账户的本金与现金。

    功能：
        只认 `account.id = trader_id` 一行。缺行即抛 `GateFailure`——
        静默造一个「本金 20 万、现金 20 万」的假账户会让四等式全部自洽通过，
        等于把「没建账」伪装成「零交易」，那是最坏的失败形态。

    参数：
        conn: 已打开的连接。
        trader_id: 账户标识（`rightlong` / `leftlong` / `right`）。

    返回：
        `Account`；`cash_cents` 取库内当前值（历史日期由流水重算，
        见 `build_payload`，不在这里覆盖）。

    异常：
        `GateFailure`: 表里没有该账户行。

    副作用：只读一次数据库。
    """
    row = conn.execute(
        "SELECT id, trader, principal_cents, cash_cents FROM account WHERE id = ?",
        (trader_id,),
    ).fetchone()
    if row is None:
        raise GateFailure(f"account 表里没有账户 {trader_id}，请先执行 account init")
    return Account(
        account_id=str(row["id"]),
        trader=str(row["trader"]),
        principal_cents=int(row["principal_cents"]),
        cash_cents=int(row["cash_cents"]),
    )


def table_columns(conn: Any, table: str) -> set[str]:
    """取一张表的实际列名集合。

    功能：
        `holding.neckline_cents` 是 005 迁移加的列，`trade.close_reason` 是 006 加的列；
        历史库（如 `data/w34_full.db` 停在 `schema_version=4`）没有这两列。
        直接写 `SELECT neckline_cents` 会在老库上炸，故先问实际列名再决定取不取。

    参数：
        conn: 已打开的连接。
        table: 表名（只由本模块常量传入，不接外部输入）。

    返回：列名集合；表不存在时返回空集合。

    异常：无。

    副作用：只读 `PRAGMA table_info`。
    """
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row[1]) for row in rows}


def load_holdings(conn: Any, trader_id: str, as_of_text: str) -> list[Holding]:
    """读某账户截至当日的在手持仓。

    功能：
        `holding` 表只存「当前」持仓、没有历史版本，所以这里以
        `buy_date <= as_of` 作唯一过滤——回放历史日期时，晚于该日买入的持仓
        必须排除，否则会拿未来的持仓去算历史总资产。
        已卖出但当时还没卖的持仓无法从本表还原，这一限制已在回执登记。

        `neckline_cents` 列在老库上不存在，缺列时按 0 处理（0 表示该线不设，
        甲判定会跳过颈线，与「无形态」同义），不伪造一个线价。

    参数：
        conn: 已打开的连接。
        trader_id: 账户标识。
        as_of_text: 截止日 `'YYYY-MM-DD'`。

    返回：`Holding` 列表，按代码升序；无持仓返回空列表。

    异常：无。

    副作用：只读一次数据库。
    """
    has_neckline = "neckline_cents" in table_columns(conn, "holding")
    neckline_expr = "neckline_cents" if has_neckline else "0 AS neckline_cents"
    rows = conn.execute(
        "SELECT account_id, code, name, qty, cost_total_cents, cost_px_cents,"
        f" stop_price_cents, buy_date, {neckline_expr}"
        " FROM holding WHERE account_id = ? AND buy_date <= ? ORDER BY code",
        (trader_id, as_of_text),
    ).fetchall()
    return [
        Holding(
            account_id=str(row["account_id"]),
            code=str(row["code"]),
            name=str(row["name"]),
            qty=int(row["qty"]),
            cost_total_cents=int(row["cost_total_cents"]),
            cost_px_cents=int(row["cost_px_cents"]),
            stop_price_cents=int(row["stop_price_cents"]),
            buy_date=str(row["buy_date"]),
            neckline_cents=int(row["neckline_cents"]),
        )
        for row in rows
    ]


def load_trade_rows(conn: Any, trader_id: str, as_of_text: str) -> list[dict[str, Any]]:
    """读某账户截至当日的全部成交。

    功能：
        返回原始行字典而非 `Trade`：计算现金与持仓数量要按「成交先后」重放，
        必须带主键 `id` 才能把同日多笔排出确定的顺序（`ORDER BY trade_date, id`）。
        `close_reason` 列在老库上不存在，缺列时按空串处理。

    参数：
        conn: 已打开的连接。
        trader_id: 账户标识。
        as_of_text: 截止日 `'YYYY-MM-DD'`（含当日）。

    返回：行字典列表，按成交日与主键升序；无成交返回空列表。

    异常：无。

    副作用：只读一次数据库。
    """
    has_close_reason = "close_reason" in table_columns(conn, "trade")
    close_expr = "close_reason" if has_close_reason else "'' AS close_reason"
    rows = conn.execute(
        "SELECT id, account_id, code, name, side, qty, price_raw_cents,"
        f" cost_total_cents, net_proceeds_cents, fee_cents, tax_cents,"
        f" trade_date, op_type, reason, {close_expr}"
        " FROM trade WHERE account_id = ? AND trade_date <= ?"
        " ORDER BY trade_date, id",
        (trader_id, as_of_text),
    ).fetchall()
    return [dict(row) for row in rows]


def replay_holdings(rows: list[dict[str, Any]], upto: str) -> dict[str, int]:
    """按成交流水重放，得到某个日期收盘后的持仓股数。

    功能：
        总资产要分日算（当日 / 前一日各一份），而 `holding` 表只存当前一份，
        所以历史那一天的持仓只能从 `trade` 重放：买入累加 `qty`，卖出扣减，
        扣到 0 即出池。卖出多于持有说明流水本身有缺口，此时按 0 出池而不是留负数。

    参数：
        rows: `load_trade_rows` 的返回值（已按成交日、主键升序）。
        upto: 重放截止日 `'YYYY-MM-DD'`（含当日）。

    返回：`代码 -> 股数`，只含股数为正的标的。

    异常：无。

    副作用：无（纯内存计算）。
    """
    held: dict[str, int] = {}
    for row in rows:
        if str(row["trade_date"]) > upto:
            break
        code = str(row["code"])
        qty = int(row["qty"])
        if str(row["side"]) == "买入":
            held[code] = held.get(code, 0) + qty
        else:
            remain = held.get(code, 0) - qty
            if remain > 0:
                held[code] = remain
            else:
                held.pop(code, None)
    return held


def cash_as_of(rows: list[dict[str, Any]], principal_cents: int, upto: str) -> int:
    """按成交流水算某个日期收盘后的现金（式④）。

    功能：
        `account.cash_cents` 只有「当前」一个值，回放历史日期时必须按流水重算，
        否则拿今天的现金去对昨天的总资产，等式①会被自己的口径骗过。

    参数：
        rows: `load_trade_rows` 的返回值。
        principal_cents: 本金（分）。
        upto: 结算截止日 `'YYYY-MM-DD'`（含当日）。

    返回：现金（分）。

    异常：无。

    副作用：无（纯内存计算）。
    """
    buys: list[int] = []
    sells: list[int] = []
    for row in rows:
        if str(row["trade_date"]) > upto:
            break
        if str(row["side"]) == "买入":
            amount = row.get("cost_total_cents")
            if amount is not None:
                buys.append(int(amount))
        else:
            amount = row.get("net_proceeds_cents")
            if amount is not None:
                sells.append(int(amount))
    return ledger.cash_after_trades(principal_cents, buys, sells)


def last_close_cents(port: HubDataPort, code: str, day: str) -> int | None:
    """取某只股票某日的收盘价（分）。

    功能：
        市值一律按收盘价算。当日停牌（`close_on` 返 None）时退到「截至该日的
        最近一根日 K」的收盘价——**仅用于估值**，绝不用于止损执行价
        （`trader-contracts.md:311` 明令停牌不得用前一日价凑执行价）。

    参数：
        port: 行情端口。
        code: 6 位股票代码。
        day: 日期 `'YYYY-MM-DD'`。

    返回：收盘价（分）；连一根 K 线都没有时返回 None。

    异常：无。

    副作用：只读（SQLite 查询）。
    """
    price = port.close_on(code, day)
    if price is not None:
        return price
    bars = port.bars(code, day, 1)
    if not bars:
        return None
    return int(bars[-1]["close_cents"])


def market_value_cents(port: HubDataPort, held: dict[str, int], day: str) -> int:
    """算某个日期收盘后的持仓市值（式①的市值项）。

    功能：
        逐只乘收盘价后求和。取不到价格的标的按 0 计——这一情形由
        `trader_view.holdings_payload` 的 `last_cents=null` 单独暴露，
        不会静默消失；也正因如此，这里不抛异常、不猜测价格。

    参数：
        port: 行情端口。
        held: `代码 -> 股数`。
        day: 日期 `'YYYY-MM-DD'`。

    返回：持仓市值（分）。

    异常：无。

    副作用：只读。
    """
    total = 0
    for code, qty in held.items():
        price = last_close_cents(port, code, day)
        if price is None:
            continue
        total += qty * price
    return total


def prev_trading_day(conn: Any, as_of_text: str) -> str | None:
    """取 `as_of` 之前最近一个已灌行情的交易日。

    功能：
        当日盈亏率的分母是**前一日总资产**（`spec.md` FR-142），所以必须拿到真正的
        上一交易日，而不是「`as_of` 减一天」——周一减一天是周日，那天没有行情，
        市值会算成 0，把当日盈亏放大成全部资产。

        交易日历直接查 `bar` 表，**不按 code 过滤**：按 code 过滤时标的自己停牌
        会把日历算短（与 `TraderBase.check_ban_period` 同源规则）。
        行情的连接就是账户的连接（同一个库文件），故收 `conn` 而不另开连接。

    参数：
        conn: 已打开的连接（库里必须有 `bar` 表，`require_tables` 已校验）。
        as_of_text: 当日 `'YYYY-MM-DD'`。

    返回：前一交易日 `'YYYY-MM-DD'`；没有更早的行情时返回 None。

    异常：无。

    副作用：只读（SQLite 查询）。
    """
    row = conn.execute(
        "SELECT max(trade_date) FROM bar WHERE kind = 'daily' AND trade_date < ?",
        (as_of_text,),
    ).fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


def next_trading_day(conn: Any, as_of_text: str) -> str | None:
    """取 `as_of` 之后最近一个已灌行情的交易日（契约 §1.3）。

    功能：
        买入挂单的 `exec_date`（次日执行日）取交易日历里的下一根，不按自然日推算：
        周末与节假日自然日会错，库里的 `bar` 日历才是可用口径。与 `prev_trading_day`
        同源，**不按 code 过滤**（按 code 过滤时该票停牌会把日历算短）。

    参数：
        conn: 已打开的连接（库里必须有 `bar` 表）。
        as_of_text: 当日 `'YYYY-MM-DD'`。

    返回：次一交易日 `'YYYY-MM-DD'`；当日是库里最后一根 bar、无次日行情时返回 None
        （调用方据此把 `exec_date` 写 `""`，不编日期）。

    异常：无。

    副作用：只读（SQLite 查询）。
    """
    row = conn.execute(
        "SELECT min(trade_date) FROM bar WHERE kind = 'daily' AND trade_date > ?",
        (as_of_text,),
    ).fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


def _profit_breakdown(
    port: HubDataPort,
    trade_rows: list[dict[str, Any]],
    held: dict[str, int],
    as_of_text: str,
) -> tuple[int, int]:
    """算式②的两个分项：已实现盈亏与持仓浮盈（单位：分）。

    功能：
        补上 `build_payload` 原先不产出的 `realized_cents` / `unrealized_cents`
        （契约 `ledger-write-contracts.md` L-8；缺口登记在同文件 §十三）。

        - **已实现**：走 `ledger.replay_realized_cents`，与现金重放、
          `settle` 落库扣减同一套口径，本函数不自创第二套算法。
        - **浮盈**：`持仓市值 − 持仓含费成本`。市值用 `market_value_cents`
          （与式①的市值项同源，保证式②与式①的市值口径不会漂移）；含费成本
          取重放出来的剩余成本，**不读 `holding.cost_total_cents`**——回放历史日期时
          该表只有「当前」一份，拿它会拿错。

        两量都只依赖流水与收盘价，不读 `holding` 表的成本列，故历史日期同样可算。

    参数：
        port: 行情端口（取市值）。
        trade_rows: 截至 `as_of` 的成交流水（已按成交日、主键升序）。
        held: 截至 `as_of` 的持仓股数（`代码 -> 股数`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：`(已实现盈亏, 持仓浮盈)`，均为整数分，可正可负。

    异常：
        ValueError: 流水里卖出多于持有（经 `ledger.replay_realized_cents` 上抛）。

    副作用：只读行情（SQLite 查询）；不写库。
    """
    remain_held, realized = ledger.replay_realized_cents(trade_rows, as_of_text)
    # 剩余成本合计恒等于「Σ买入成本 − Σ已扣成本」，故式②与式①的市值同源即可自洽；
    # 市值沿用调用方已算好的那份（`held`），不再按重放股数另算一遍，避免两处漂移
    market = market_value_cents(port, held, as_of_text)
    unrealized = market - sum(cost for _qty, cost in remain_held.values())
    return realized, unrealized


def _today_low_cents(port: HubDataPort, code: str, as_of_text: str) -> int | None:
    """取某票当日最低价（分）；当日无 K 线（停牌）返回 None。

    功能：
        供 `monitors_payload` 判定 5% 线的乙规则（当日 low <= 5% 线）。
        与 `ratchet_refresh._today_close_cents` 同法比对末根
        `trade_date == as_of_text`，不能拿「非空列表」当「今日有行情」。

    参数：
        port: 行情端口（只读 `bar`）。
        code: 6 位股票代码。
        as_of_text: 当日 `'YYYY-MM-DD'`。

    返回：当日最低价（分）；停牌或无行情返回 None（由调用方 fail-closed）。

    异常：
        `KeyError` / `TypeError`: 行情行缺字段（数据坏，不吞）。

    副作用：只读行情（SQLite 查询）。
    """
    bars = port.bars(code, as_of_text, 1)
    if not bars:
        return None
    last = bars[-1]
    if str(last["trade_date"]) != as_of_text:
        return None
    return int(last["low_cents"])


def _monitor_holdings(
    port: HubDataPort,
    holdings: list[Holding],
    account_id: str,
    as_of_text: str,
) -> list[Holding]:
    """为条件监控装配一份当日颈线的持仓副本（右长按今日 MA60）。

    功能：
        右长颈线每日刷新为当日 MA60（2026-12-31 裁定 #4，`refresh_neckline` 在
        `--commit` 时落库）。不加 `--commit` 的只读跑批时库里颈线仍是上一次
        落库的值，展示会不是当日 MA60；故这里对右长持仓按当日 60 根日 K
        重算一份副本给 `monitors_payload`，**不改原对象、不写库**。
        当日无行情（停牌）或不足 60 根时沿用原值（不设线时 `ma60` 为 0，
        该行不出）。其余账户原样返回。

    参数：
        port: 行情端口（取日 K 收盘）。
        holdings: 该账户在手持仓列表。
        account_id: 账户标识（仅 `rightlong` 重算 MA60）。
        as_of_text: 当日 `'YYYY-MM-DD'`。

    返回：监控用的持仓列表（右长为副本，其余为原对象）。

    异常：无。

    副作用：只读行情；不改入参对象。
    """
    if account_id != "rightlong":
        return holdings
    rows: list[Holding] = []
    for holding in holdings:
        bars = port.bars(holding.code, as_of_text, _MA60_WINDOW)
        if not bars or str(bars[-1]["trade_date"]) != as_of_text:
            # 停牌：当日无行情，沿用库里的颈线（不抹成 0）
            rows.append(holding)
            continue
        rows.append(replace(holding, neckline_cents=ma60_neckline_cents(bars)))
    return rows


def _leftlong_gate_note(
    account_id: str, port: HubDataPort, as_of: Any, as_of_text: str
) -> str:
    """拼 Wind 缺失期左长①不可判的那一行报告说明。

    功能：
        `trader-contracts.md` §3.2 补-3 规定：Wind 缺失期（当日资金流 Wind 六列全空）
        左长 ① 估值分位记「不可判」，报告/回执必须打印一行
        「② ③ ④ ⑤ 全过 N 只、① 不可判」（N 为当日 b2 and b3 and b4a and b4b and b5
        全过的只数），不得改写成「候选 N 只」或跳过 ① 判过。本函数只在
        缺失期、且只对 `leftlong` 账户算出这一行；其余情形（Wind 有值日、
        右长/右交）返回空串，不打印该行。

    参数：
        account_id: 账户标识。
        port: 行情端口（取当日资金流 Wind 列是否有值、全池日 K）。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：该行文本；不适用时为空串。

    异常：无（个股数据缺失即不算过，由 `count_gates_2345_passed` 内部处理）。

    副作用：只读（缺失期会扫全池日 K，仅在左长缺失期发生）。
    """
    if account_id != "leftlong":
        return ""
    if not port.wind_flow_missing(as_of_text):
        return ""
    count = count_gates_2345_passed(as_of, port)
    return f"② ③ ④ ⑤ 全过 {count} 只、① 不可判"


def build_payload(
    conn: Any,
    port: HubDataPort,
    account: Account,
    as_of: Any,
    as_of_text: str,
) -> dict[str, Any]:
    """跑决策并组装 JSON 载荷（四段数字 + 候选 + 次日挂单）。

    功能：
        ① 读持仓与成交；② 现金按流水重放、市值按收盘价算，得当日总资产；
        ③ 同一套口径算前一日总资产，得当日盈亏与当日盈亏率；
        ④ 过四等式校验（不平即抛）；⑤ 跑 `apply_stops` 与 `scan_candidates`；
        ⑥ 组织 JSON 结构，金额一律整数分、`_cents` 结尾（`cli-contracts.md` D.4）。

    参数：
        conn: 账户库连接。
        port: 行情端口。
        account: 账户。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：
        JSON 可序列化的字典。`candidates` / `candidate_count` / `orders` 三项是
        本批新增字段，`cli-contracts.md` D.5.2 明确允许实现时增补。

    异常：
        `GateFailure`: 四等式不平（由 `TraderBase.report` 抛出）。

    副作用：读行情；不写库。
    """
    # trader=legacy：不实例化程序策略，按 N-1 定稿解析旧 Bot md 生成适配载荷
    if config.source_of("trader") != "program":
        legacy_path = _legacy_artifact_path(str(account.account_id), as_of_text)
        if not legacy_path.is_file():
            raise DataMissingError(
                f"trader=legacy：程序策略已停用，旧 Bot 产物不存在："
                f"{_display_path(legacy_path)}"
            )
        from stockgroup.cli.legacy_trader import build_legacy_payload

        return build_legacy_payload(account, as_of_text, legacy_path)

    trader = get_trader_class(str(account.account_id))()
    # 基类不自己 connect：连接由调用方挂到实例，禁买期与吊灯线都要用它
    trader.conn = conn

    holdings = load_holdings(conn, account.account_id, as_of_text)
    trade_rows = load_trade_rows(conn, account.account_id, as_of_text)

    cash_cents = cash_as_of(trade_rows, account.principal_cents, as_of_text)
    today_held = replay_holdings(trade_rows, as_of_text)
    market_cents = market_value_cents(port, today_held, as_of_text)
    total_asset_cents = cash_cents + market_cents
    profit_cum_cents = total_asset_cents - account.principal_cents

    prev_day = prev_trading_day(conn, as_of_text)
    if prev_day is None:
        # 首日：没有前一日可比，当日盈亏按 0 计，当日盈亏率同样为 0
        prev_total_cents = 0
        profit_day_cents = 0
    else:
        prev_total_cents = cash_as_of(
            trade_rows, account.principal_cents, prev_day
        ) + market_value_cents(port, replay_holdings(trade_rows, prev_day), prev_day)
        profit_day_cents = total_asset_cents - prev_total_cents

    profit_cum_pct = ledger.cumulative_return_pct(total_asset_cents)
    profit_day_pct = ledger.daily_return_pct(profit_day_cents, prev_total_cents)

    # 式②的两个分项：放在 report() 之前算，让它能真正参与「总盈亏 = 已实现 + 浮盈」校验
    realized_cents, unrealized_cents = _profit_breakdown(
        port, trade_rows, today_held, as_of_text
    )
    trader.report(
        {
            "total_asset_cents": total_asset_cents,
            "cash_cents": cash_cents,
            "market_value_cents": market_cents,
            "profit_cum_cents": profit_cum_cents,
            "profit_cum_pct": profit_cum_pct,
            "realized_cents": realized_cents,
            "unrealized_cents": unrealized_cents,
            "buys_cents": [
                int(row["cost_total_cents"])
                for row in trade_rows
                if str(row["side"]) == "买入"
                and row.get("cost_total_cents") is not None
            ],
            "sells_cents": [
                int(row["net_proceeds_cents"])
                for row in trade_rows
                if str(row["side"]) == "卖出"
                and row.get("net_proceeds_cents") is not None
            ],
        }
    )

    decisions = trader.apply_stops(holdings, as_of, port)
    candidates = trader.scan_candidates(as_of, port)
    # Wind 缺失期左长 ① 估值分位不可判：报告必须打印一行「② ③ ④ ⑤ 全过 N 只、① 不可判」
    leftlong_gate_note = _leftlong_gate_note(
        account.account_id, port, as_of, as_of_text
    )
    # G-1：候选 → 买入挂单（与卖出决策同放 orders，卖出在前、买入在后）
    next_day = next_trading_day(conn, as_of_text)
    buy_orders = build_buy_orders(
        trader,
        candidates,
        as_of=as_of,
        as_of_text=as_of_text,
        cash_cents=cash_cents,
        total_asset_cents=total_asset_cents,
        holdings=holdings,
        port=port,
        next_date_text=next_day or "",
        conn=conn,
    )
    prices = {
        holding.code: last_close_cents(port, holding.code, as_of_text)
        for holding in holdings
    }
    # 条件监控逐线 9 键（2026-12-31 裁定 #4）：bars/low 取数回调供 trigger_status
    monitors = monitors_payload(
        _monitor_holdings(port, holdings, account.account_id, as_of_text),
        conn,
        bars_of=lambda code: port.bars(code, as_of_text, config.STOP_CONFIRM_DAYS),
        low_of=lambda code: _today_low_cents(port, code, as_of_text),
    )
    return {
        "trader_id": account.account_id,
        "trader": account.trader,
        "as_of": as_of_text,
        "total_asset_cents": total_asset_cents,
        "principal_cents": account.principal_cents,
        "profit_cum_cents": profit_cum_cents,
        "profit_cum_pct": float(profit_cum_pct),
        "profit_day_cents": profit_day_cents,
        "profit_day_pct": float(profit_day_pct),
        "cash_cents": cash_cents,
        "market_value_cents": market_cents,
        # L-8 后 2 字段（契约 ledger-write-contracts.md）：供式②校验与下游对账
        "realized_cents": realized_cents,
        "unrealized_cents": unrealized_cents,
        "holdings": trader_view.holdings_payload(prices, holdings),
        "trades": trader_view.trades_payload(trade_rows, as_of_text),
        "orders": trader_view.orders_payload(decisions) + buy_orders,
        "monitors": monitors,
        "leftlong_gate_note": leftlong_gate_note,
        "candidates": trader_view.candidates_payload(candidates),
        "candidate_count": len(candidates),
    }


# 本模块对外导出的名字
__all__ = [
    "build_payload",
    "cash_as_of",
    "last_close_cents",
    "load_account",
    "load_holdings",
    "load_trade_rows",
    "market_value_cents",
    "next_trading_day",
    "prev_trading_day",
    "replay_holdings",
    "require_tables",
    "run_trader",
    "table_columns",
]

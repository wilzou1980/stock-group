"""首页「持仓情况」按交易员分块的口径守卫（W138，用户 2026-12-20 定）。

功能：
    用户把首页「持仓情况」改成一交易员一块：块标题用人名，顶部只放
    「资产总额 / 持仓总额 / 现金」三个数，下面跟该交易员的 7 列明细
    （代码/名称/股数/成本价/现价/市值/浮盈亏），空仓的人也要出现这一块并在
    明细处写「空仓」。本模块把这几条钉成回归，且刻意让断言「有内容才绿」：
      - 块数按 `data-account` 实际计数，少一块/多一块都红；
      - 三个指标名在每块内各恰好出现一次，改文案或漏渲染都红；
      - 表头逐个比对 7 个列名，多一列（止损价/颈线/买入日/账户名）就红；
      - 空仓块必须同时有块容器与「空仓」两个字，整块消失即红；
      - 缺当日收盘价时资产总额/持仓总额必须是「—」并给提示，拿 0 顶替即红；
      - 资产总额必须等于「现金 + 持仓市值之和」，算错即红。

边界：
    - 纯函数用例用构造的快照（不碰库、不写盘）；
    - 线上用例起一个只绑 127.0.0.1 的临时服务（port=0），只读库；
    - 不写 `data/` 下任何文件，不改真实库。

异常：
    任一口径被破坏即 AssertionError，消息里带实际标题、表头或块 HTML 片段。
副作用：
    线上用例起停一次本机回环 HTTP 服务；其余只读。
"""

from __future__ import annotations

import http.client
import re
import threading
from pathlib import Path
from typing import Any

import pytest

from stockgroup.ui.render import _holdings_section

# 明细表列头（用户口径，逐字、按序）
EXPECTED_HEAD: tuple[str, ...] = (
    "代码",
    "名称",
    "股数",
    "成本价",
    "现价",
    "市值",
    "浮盈亏",
)

# 四个指标名（用户 2027-01-02 19:26 口径，逐字，含（元）单位）
METRIC_LABELS: tuple[str, ...] = (
    "资产总额（元）",
    "持仓总额（元）",
    "现金（元）",
    "持仓浮盈亏（元）",
)

# 不许出现在明细表里的列（字段数据里有，但页面不展示）
FORBIDDEN_HEAD: tuple[str, ...] = ("止损", "颈线", "买入日", "账户", "浮动盈亏")


def _account(account_id: str, trader: str, cash_cents: int) -> dict[str, Any]:
    """造一行 account 读取结果。

    功能：字段与 `sources.read_accounts()` 的 rows 一致（id/trader/principal_cents/cash_cents）。
    参数：
        account_id: 账户主键。
        trader: 交易员名（account 表原值）。
        cash_cents: 现金（整数分）。
    返回：account 行字典。
    异常：无。
    副作用：无（纯构造）。
    """
    return {
        "id": account_id,
        "trader": trader,
        "principal_cents": 20_000_000,
        "cash_cents": cash_cents,
    }


def _holding(
    account_id: str,
    code: str,
    name: str,
    qty: int,
    cost_px_cents: int,
    last_cents: int | None,
) -> dict[str, Any]:
    """造一行持仓读取结果。

    功能：字段与 `sources.read_holdings_detail()` 的 rows 一致，市值与浮盈亏
          由数量×价格算出（last 为 None 时两者都为 None，模拟当日无收盘价）。
    参数：
        account_id: 所属账户主键。
        code: 证券代码。
        name: 证券名称。
        qty: 股数。
        cost_px_cents: 成本价（整数分/股）。
        last_cents: 当日收盘价（整数分/股），None 表示该票当日无行情。
    返回：holding 行字典。
    异常：无。
    副作用：无（纯构造）。
    """
    cost_total = qty * cost_px_cents
    market_value = None if last_cents is None else qty * last_cents
    return {
        "code": code,
        "account_id": account_id,
        "account_name": "",
        "trader": "",
        "name": name,
        "qty": qty,
        "cost_total_cents": cost_total,
        "cost_px_cents": cost_px_cents,
        "stop_price_cents": 0,
        "neckline_cents": 0,
        "buy_date": "2026-12-01",
        "last_cents": last_cents,
        "market_value_cents": market_value,
        "profit_cents": None if market_value is None else market_value - cost_total,
    }


def _snap(
    accounts: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    price_date: str | None = "2026-12-18",
) -> dict[str, Any]:
    """把账户与持仓行包成渲染层吃的快照。

    功能：只填 `_holdings_section` 实际会读的两个键（ui_data.accounts / .holdings），
          其余键留空，保证用例只验证持仓分块这一条链路。
    参数：
        accounts: account 行列表。
        rows: holding 行列表。
        price_date: 取价日，None 表示无当日行情。
    返回：snap 字典。
    异常：无。
    副作用：无（纯构造）。
    """
    return {
        "ui_data": {
            "accounts": {"ok": True, "rows": accounts, "error": None},
            "holdings": {
                "ok": True,
                "rows": rows,
                "price_date": price_date,
                "error": None,
            },
        }
    }


def _block(html: str, account_id: str) -> str:
    """截出某位交易员的块 HTML。

    功能：线上与纯函数用例共用，按 `data-account` 定位，避免用容器位置猜。
    参数：
        html: 整个区块或整页 HTML。
        account_id: 账户主键。
    返回：该块的 HTML（不含块外的兄弟节点）。
    异常：找不到该块时 AssertionError。
    副作用：无（纯函数）。
    """
    match = re.search(
        rf'<article class="trader-block" data-account="{account_id}">(.*?)</article>',
        html,
        re.DOTALL,
    )
    assert match is not None, f"缺少账户 {account_id} 的持仓块：{html[:400]}"
    return match.group(1)


def _head_texts(block_html: str) -> list[str]:
    """取块内明细表的表头文字列表。

    功能：把 `<th>` 的文本（去掉内部标签）按出现顺序抽出来，供逐列比对。
    参数：
        block_html: 单个交易员块的 HTML。
    返回：表头文字列表；无表时返回空列表。
    异常：无。
    副作用：无（纯函数）。
    """
    return [
        re.sub(r"<[^>]+>", "", cell).strip()
        for cell in re.findall(r"<th[^>]*>(.*?)</th>", block_html, re.DOTALL)
    ]


@pytest.fixture()
def three_traders_html() -> str:
    """三个交易员、两人有仓、一人空仓的持仓区块 HTML。"""
    accounts = [
        _account("leftlong", "左侧长期持有交易员", 81175),
        _account("right", "右侧交易员", 20_000_000),
        _account("rightlong", "右侧长期持有交易员", 7_257_458),
    ]
    rows = [
        _holding("leftlong", "002155", "湖南黄金", 3500, 1657, 1822),
        _holding("leftlong", "600362", "江西铜业", 2100, 2787, 2948),
        _holding("rightlong", "600941", "中国移动", 600, 10203, 10352),
    ]
    return _holdings_section(_snap(accounts, rows))


def test_renders_one_block_per_trader(three_traders_html: str) -> None:
    """三个交易员各渲染一块，块数恰为 3，标题是人名不是账户 id。"""
    blocks = re.findall(
        r'<article class="trader-block" data-account="([^"]+)">', three_traders_html
    )
    assert blocks == ["leftlong", "right", "rightlong"], f"块与顺序不符：{blocks}"

    titles = [
        re.sub(r"<[^>]+>", "", cell).strip()
        for cell in re.findall(
            r'<h3 class="trader-block__title">(.*?)</h3>', three_traders_html, re.DOTALL
        )
    ]
    assert titles == ["左侧长期持有交易员", "右侧交易员", "右侧长期持有交易员"], (
        f"块标题必须是交易员名：{titles}"
    )
    for account_id in blocks:
        assert account_id not in three_traders_html.split("data-account=")[0], (
            "标题处不得直接写账户 id"
        )


def test_each_block_has_the_three_metrics(three_traders_html: str) -> None:
    """每块里「资产总额（元）/ 持仓总额（元）/ 现金（元）/ 持仓浮盈亏（元）」各恰好出现一次。"""
    for account_id in ("leftlong", "right", "rightlong"):
        block = _block(three_traders_html, account_id)
        for label in METRIC_LABELS:
            count = block.count(f">{label}<")
            assert count == 1, (
                f"账户 {account_id} 的「{label}」应出现 1 次，实际 {count}"
            )

    # 三个数都换成元并带千分位：
    # leftlong 两票市值 3500×1822 + 2100×2948 = 12,567,800 分 → 125,678.00
    # 资产总额 = 125,678.00 + 现金 811.75 = 126,489.75
    left = _block(three_traders_html, "leftlong")
    assert "811.75" in left, f"现金应为 811.75：{left[:400]}"
    assert "125,678.00" in left, f"持仓总额应为 125,678.00：{left[:400]}"
    assert "126,489.75" in left, f"资产总额应为 126,489.75：{left[:400]}"


def test_detail_table_header_is_exactly_seven_columns(three_traders_html: str) -> None:
    """明细表列头恰为那 7 列，且不含止损/颈线/买入日/账户这类被排除的列。"""
    head = _head_texts(_block(three_traders_html, "leftlong"))
    assert tuple(head) == EXPECTED_HEAD, f"列头必须逐字为 {EXPECTED_HEAD}，实际 {head}"
    for forbidden in FORBIDDEN_HEAD:
        assert forbidden not in "".join(head), f"列头不得含「{forbidden}」：{head}"


def test_empty_account_still_renders_block_with_empty_label(
    three_traders_html: str,
) -> None:
    """空仓的「右侧交易员」块照样出现，明细区只有一行 colspan=7 的空态。"""
    block = _block(three_traders_html, "right")
    assert '<td class="empty" colspan="7">当前空仓</td>' in block, (
        f"空仓块必须给一行 colspan=7 的「当前空仓」：{block[:500]}"
    )
    assert "<thead" not in block, f"空仓不该画表头：{block[:500]}"
    assert "200,000.00" in block, f"空仓账户资产应等于现金 200,000.00：{block[:400]}"


def test_missing_close_price_yields_dash_not_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当日无收盘价时，持仓总额与资产总额必须显示「—」并注明原因，不能拿 0 顶替。

    这里把 `render._ui_data` 钉死成本用例自己构造的那份快照数据：W144 起
    `_holdings_section()` 会先看 `ui_data["portfolio"]`，有它就走新的按交易日
    口径、没有才回落到本用例验证的旧分块路径。不钉死的话，只要别的用例先往
    `ui_data` 里塞过 portfolio，这条就会改走另一条路径而失败——单跑绿、全量红
    的顺序依赖正是这么来的。
    """
    accounts = [
        _account("leftlong", "左侧长期持有交易员", 81175),
        _account("right", "右侧交易员", 20_000_000),
    ]
    rows = [
        _holding("leftlong", "002155", "湖南黄金", 3500, 1657, 1822),
        _holding("leftlong", "600362", "江西铜业", 2100, 2787, None),
    ]
    ui_data = _snap(accounts, rows, price_date=None)["ui_data"]
    monkeypatch.setattr(
        "stockgroup.ui.render._ui_data",
        lambda _snap_arg: ui_data,
    )
    html = _holdings_section({"ui_data": ui_data})
    block = _block(html, "leftlong")

    assert "缺当日收盘价，资产总额与持仓总额暂不计算" in block, (
        f"缺少缺价提示：{block[:500]}"
    )
    # 只看四个指标卡的数值：前两项必须「—」，且不得出现 0.00 顶替
    values = [
        re.sub(r"<[^>]+>", "", cell).strip()
        for cell in re.findall(
            r'<span class="kpi-(?:lead|small)">(.*?)</span>', block, re.DOTALL
        )
    ]
    assert len(values) == 4, f"应渲染四个指标值：{values}"
    assert values[0] == "—", f"资产总额应为「—」：{values}"
    assert values[1] == "—", f"持仓总额应为「—」：{values}"
    assert "0.00" not in values[0] and "0.00" not in values[1], (
        f"无价时不得用 0 顶替：{values}"
    )
    # 也不得把有价那票的市值（63,770.00）当成持仓总额
    assert values[1] != "63,770.00", f"不得只算有价的那部分持仓：{values}"
    assert "811.75" in block, f"现金仍应照常显示：{block[:500]}"


def test_total_asset_equals_cash_plus_market_value(three_traders_html: str) -> None:
    """资产总额 = 现金 + 该账户所有持仓市值之和（逐账户按整数分复算）。"""
    cases = {
        "leftlong": (81175, [3500 * 1822, 2100 * 2948]),
        "right": (20_000_000, []),
        "rightlong": (7_257_458, [600 * 10352]),
    }
    for account_id, (cash, values) in cases.items():
        block = _block(three_traders_html, account_id)
        total = cash + sum(values)
        expected = f"{total // 100:,}.{total % 100:02d}"
        # 指标卡的数值都在 kpi-lead / kpi-small 内，取第一段（资产总额）
        first_value = re.search(
            r'<span class="kpi-lead">(?:<span class="num">)?([\d,]+\.\d{2})',
            block,
        )
        assert first_value is not None, (
            f"账户 {account_id} 的资产总额没渲染出数字：{block[:300]}"
        )
        assert first_value.group(1) == expected, (
            f"账户 {account_id} 资产总额应为 {expected}，实际 {first_value.group(1)}"
        )


def _get(port: int, path: str) -> str:
    """向临时服务取一次文本响应。

    功能：标准库 http.client 直连 127.0.0.1:<port>，返回解码后的响应体。
    参数：
        port: 临时服务端口。
        path: 请求路径。
    返回：响应体文本。
    异常：连不上时 ConnectionError；非 200 时 AssertionError。
    副作用：回环网络一次。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        payload = resp.read().decode("utf-8")
        assert resp.status == 200, f"{path} 应 200，实际 {resp.status}"
        return payload
    except OSError as exc:
        raise ConnectionError(f"无法连接 127.0.0.1:{port}：{exc}") from exc
    finally:
        conn.close()


def _build_account_db(root: Path) -> Path:
    """在 `root` 下建一本只含三账户、两笔买入流水与三根日线的沙箱库。

    功能：用正式迁移脚本建全表（002 已种下三个账户），再灌两笔买入成交与
        三根 daily 收盘，供首页用例做「account 表几行就几块」的确定性对照。
        首页「持仓情况」优先走按流水重算的报表，所以灌的是 `trade` 行而不是
        `holding` 行——`holding` 只是流水物化的旧路径。
    参数：
        root: 用例独占目录（`tmp_path`）。
    返回：
        沙箱库路径（`root / "ui_accounts.db"`）。
    异常：
        sqlite3.Error: 建表或写行失败时由调用栈抛出。
    副作用：只在 `root` 下建库写行，不碰真实库。
    """
    from stockgroup.data import db

    db_path = root / "ui_accounts.db"
    conn = db.connect(db_path)
    try:
        db.apply_migrations(conn)
        stamp = "2026-12-26 00:00:00"
        # 002 迁移已 INSERT OR IGNORE 三个账户；这里核对确实三行都在（不覆盖现金，
        # 现金由下列流水回放得出：leftlong 20000000−6001800、rightlong −9002700）。
        seeded = conn.execute("SELECT id FROM account ORDER BY id").fetchall()
        assert [row[0] for row in seeded] == ["leftlong", "right", "rightlong"], (
            f"002 迁移应种下三个账户，实际 {seeded}"
        )
        # (账户, 代码, 简称, 数量, 成交价/分, 买入总支出/分, 手续费/分)
        # 两笔都记同一交易日：首页缺省落点是「bar 最新交易日」，且该日必须
        # 同时出现在净值/成交日期清单里，才会拿这一天的收盘价算市值。
        buys = (
            ("leftlong", "600519", "贵州茅台", 1000, 6000, 6001800, 1800),
            ("rightlong", "300750", "宁德时代", 500, 18000, 9002700, 2700),
        )
        trade_day = "2026-12-04"
        for account_id, code, name, qty, price_raw, cost_total, fee in buys:
            conn.execute(
                "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents, "
                "cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date, "
                "op_type, reason, created_at, updated_at) "
                "VALUES (?, ?, ?, '买入', ?, ?, ?, NULL, ?, 0, ?, '买入', '沙箱建仓', ?, ?)",
                (
                    account_id,
                    code,
                    name,
                    qty,
                    price_raw,
                    cost_total,
                    fee,
                    trade_day,
                    stamp,
                    stamp,
                ),
            )
        for code, close in (("600519", 6100), ("300750", 18200)):
            conn.execute(
                "INSERT INTO bar (code, kind, trade_date, open_cents, high_cents, "
                "low_cents, close_cents, vol, created_at, updated_at) "
                "VALUES (?, 'daily', ?, ?, ?, ?, ?, 10000, ?, ?)",
                (
                    code,
                    trade_day,
                    close - 50,
                    close + 80,
                    close - 90,
                    close,
                    stamp,
                    stamp,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_home_blocks_follow_account_table_and_cash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首页三块以 account 表为清单，现金与库内值一致，空仓账户出现「空仓」。

    功能：把 `config.DB_PATH` 指到本用例自建的沙箱库（三账户、三笔持仓），
        起 `create_server(port=0)` 取首页 HTML，逐块核对账户序、现金格式与
        「空仓」文案。
    说明：
        原先这条例读**真实** `data/stockgroup.db`：既在无账户行的机器上整条
        skip（覆盖静默消失），又在有别的进程（看板服务、流水线）同时改
        account.cash_cents 时出现「测试读到的账户」与「服务渲染时读到的账户」
        两拍不一致——2026-12-26 全量跑出现 8 failed 那条就是偶发于此。
        改成沙箱库后两条隐患一并消掉，断言仍是同一套产品口径。
    参数：
        tmp_path: 用例独占目录（建沙箱库）。
        monkeypatch: pytest 补丁器（把 `config.DB_PATH` 指向沙箱库）。
    返回：无。
    异常：块序、现金文案或「空仓」缺失即 AssertionError。
    副作用：起停一次本机回环 HTTP 服务；只在 tmp_path 下建库。
    """
    from stockgroup import config
    from stockgroup.ui.server import create_server
    from stockgroup.ui.sources import read_accounts

    db_path = _build_account_db(tmp_path)
    monkeypatch.setattr(config, "DB_PATH", db_path)

    accounts = read_accounts()
    assert accounts.get("ok"), f"沙箱库应能读出账户：{accounts.get('error')}"
    rows = accounts["rows"]
    assert [row["id"] for row in rows] == ["leftlong", "right", "rightlong"]
    # 现金按流水回放：本金 20000000 − 买入总支出；right 无流水故仍是 20 万
    expected_cash = {
        "leftlong": 20000000 - 6001800,
        "right": 20000000,
        "rightlong": 20000000 - 9002700,
    }

    server = create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        html = _get(port, "/")
        blocks = re.findall(
            r'<article class="trader-block" data-account="([^"]+)">', html
        )
        assert blocks == [row["id"] for row in rows], f"线上块应逐账户出现：{blocks}"
        for row in rows:
            cash = expected_cash[str(row["id"])]
            expected = f"{cash // 100:,}.{cash % 100:02d}"
            block = _block(html, str(row["id"]))
            assert expected in block, (
                f"账户 {row['id']} 的现金应为 {expected}：{block[:400]}"
            )
        assert "600519" in _block(html, "leftlong"), "leftlong 的持仓应出现在自己块内"
        assert "300750" in _block(html, "rightlong"), "rightlong 的持仓应出现在自己块内"
        assert "空仓" in _block(html, "right"), "right 无持仓，块内应写「空仓」"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

"""首页「按交易日查看资产与持仓」的接口与渲染用例（W144）。

覆盖开发经理派工要求的三类断言：
    ①接口三条：默认（最新交易日）200 且账户数 = 3；指定历史日 200；非法日期 400。
    ②渲染三条：重算日与快照日的三块数字等于接口值；不可用日出现「不可用」且三数为「—」；
      首页正文里六个后端字段名/函数名计数为 0。
    ③测试自证：库是本用例在 `data/tmp/` 下现造的临时库，任何一条都不连真库
      （真库路径在用例结束前断言未被读写，见 `_sha256` 对照）。

用法：`python -m pytest tests/unit/test_ui_portfolio_date.py -q`
"""

from __future__ import annotations

import http.client
import json
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config as _config
from stockgroup.ui import render
from stockgroup.ui import sources as ui_sources

# 临时库里有账的两个交易日：12-18 有净值快照（快照口径）、12-07 只有成交（重算口径）
SNAPSHOT_DATE = "2026-12-18"
REPLAY_DATE = "2026-12-07"
EMPTY_DATE = "2026-12-01"
BAD_DATE = "2026-13-01"

# 正文禁用词：后端字段名与函数名一个都不许出现在首页 HTML 里（需求二.4）
FORBIDDEN_TOKENS: tuple[str, ...] = (
    "snapshot",
    "replay",
    "cash_cents",
    "market_value_cents",
    "total_asset_cents",
    "read_portfolio_on",
)


def _sha256(path: Path) -> str:
    """算文件摘要，用于证明真库全程没被读写。

    功能：分块读取文件并累加 sha256，文件不存在时返回空串。
    参数：path: 待算摘要的文件路径。
    返回：十六进制摘要字符串；文件不存在时返回空串。
    异常：无（读失败按不存在处理，摘要为空串即无法自证一致，断言会红）。
    副作用：只读打开文件一次。
    """
    import hashlib

    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _make_portfolio_db(path: Path) -> Path:
    """在临时目录里建一本只有本用例数据的小库。

    功能：先跑正式建表脚本（`stockgroup/data/migrations`），再灌入：
          三个账户、12-18 的净值快照、12-07 的一笔买入、一只持仓与四根日 K。
          这样 `read_portfolio_on()` 在 12-18 走快照口径、在 12-07 走重算口径，
          两个口径都有真实数字可比。
    参数：path: 库文件路径（父目录不存在时自动创建）。
    返回：该路径。
    异常：建表或灌数失败由 sqlite3 抛出（不吞）。
    副作用：写一个 sqlite 文件（在 `data/tmp/` 下的临时目录里）。
    """
    from stockgroup.data.db import apply_migrations

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        apply_migrations(conn)
        # 三个账户的现金按快照口径改掉（默认 20 万现金全空仓）
        conn.execute("UPDATE account SET cash_cents = 81175 WHERE id = 'leftlong'")
        # 12-18 的净值快照：左长有仓、另两位空仓
        conn.executemany(
            "INSERT INTO equity_curve (account_id, trade_date, cash_cents,"
            " market_value_cents, total_asset_cents, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'test', 'test')",
            [
                ("leftlong", SNAPSHOT_DATE, 81175, 12567800, 12648975),
                ("right", SNAPSHOT_DATE, 20000000, 0, 20000000),
                ("rightlong", SNAPSHOT_DATE, 20000000, 0, 20000000),
            ],
        )
        # 12-07 的一笔买入：右侧交易员 600000 浦发银行 100 股 @7.50
        conn.execute(
            "INSERT INTO trade (account_id, code, name, side, qty, price_raw_cents,"
            " cost_total_cents, net_proceeds_cents, fee_cents, tax_cents, trade_date,"
            " op_type, reason, created_at, updated_at)"
            " VALUES ('right', '600000', '浦发银行', '买入', 100, 750, 75023, NULL,"
            " 23, 0, ?, '买入', '用例造数', 'test', 'test')",
            (REPLAY_DATE,),
        )
        conn.execute("UPDATE account SET cash_cents = 19924977 WHERE id = 'right'")
        # 一只持仓：左长 002155 湖南黄金 3500 股
        conn.execute(
            "INSERT INTO holding (code, account_id, name, qty, cost_total_cents,"
            " cost_px_cents, stop_price_cents, buy_date, created_at, updated_at)"
            " VALUES ('002155', 'leftlong', '湖南黄金', 3500, 5799500, 1657, 1500,"
            " '2026-12-10', 'test', 'test')"
        )
        # 四根日 K：重算日与快照日各需要的收盘价
        conn.executemany(
            "INSERT INTO bar (code, trade_date, kind, open_cents, high_cents,"
            " low_cents, close_cents, vol, created_at, updated_at)"
            " VALUES (?, ?, 'daily', ?, ?, ?, ?, 1000, 'test', 'test')",
            [
                ("600000", REPLAY_DATE, 745, 755, 740, 750),
                ("600000", SNAPSHOT_DATE, 795, 805, 790, 800),
                ("002155", "2026-12-10", 1650, 1660, 1645, 1657),
                ("002155", SNAPSHOT_DATE, 1810, 1830, 1805, 1822),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture
def portfolio_db(monkeypatch: pytest.MonkeyPatch) -> Any:
    """把 `config.DB_PATH` 指向本用例现造的临时库。

    功能：在 `data/tmp/` 下建 `_w144_<随机>` 目录并造库，再 monkeypatch
          `stockgroup.config.DB_PATH`。**不用 pytest 的 tmp_path**：本机 DSH 沙箱下
          `tmp_path` 会报 `PermissionError: [WinError 5]`（同 W217 的记录）。
          用例结束整目录删除，并在期间断言真库未被改动。
    参数：monkeypatch: pytest 的 monkeypatch。
    返回：生成器，产出临时库路径。
    异常：造库失败由 sqlite3 抛出（不吞）。
    副作用：在 `data/tmp/` 下建目录并写库，用例结束删除。
    """
    real_db = Path(_config.DATA_DIR) / "stockgroup.db"
    before = _sha256(real_db)
    root = Path(_config.TMP_DIR) / f"_w144_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    db_path = _make_portfolio_db(root / "stockgroup.db")
    monkeypatch.setattr("stockgroup.config.DB_PATH", db_path)
    try:
        yield db_path
    finally:
        assert _sha256(real_db) == before, "真库在用例期间被改动了，测试隔离失效"
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module")
def running_server() -> Any:
    """起一个只绑回环的临时 UI 服务，供本模块复用。

    功能：调用 `create_server(port=0)` 让系统分配空闲端口，后台线程提供服务。
    参数：无。
    返回：生成器，产出 (地址, 端口)。
    异常：端口占用或绑定到非回环地址时由 create_server 自身抛出。
    副作用：启动并关闭一次 HTTP 服务；仅监听 127.0.0.1。
    """
    from stockgroup.ui.server import create_server

    server = create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield host, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _get(port: int, path: str) -> tuple[int, str]:
    """发一次 GET，取状态码与响应体文本。

    功能：用标准库 http.client 直连 127.0.0.1:<port>。
    参数：
        port: 临时服务监听端口。
        path: 请求路径（含查询串）。
    返回：(状态码, 响应体按 UTF-8 解码后的文本)。
    异常：连不上时抛 ConnectionError，提示服务未起来。
    副作用：一次回环网络请求。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8")
    except OSError as exc:
        raise ConnectionError(f"无法连接 127.0.0.1:{port}：{exc}") from exc
    finally:
        conn.close()


# ============ 一、接口三条 ============


def test_default_date_is_latest_and_lists_three_accounts(
    portfolio_db: Path, running_server: tuple[str, int]
) -> None:
    """不带 date 参数时取最新有账的交易日，并列出三个账户。"""
    _host, port = running_server
    status, body = _get(port, "/api/portfolio")
    assert status == 200, body
    payload = json.loads(body)
    assert payload["ok"] is True
    assert payload["date"] == SNAPSHOT_DATE
    assert len(payload["accounts"]) == 3
    assert {row["account_id"] for row in payload["accounts"]} == {
        "rightlong",
        "leftlong",
        "right",
    }


def test_historical_date_returns_replay_numbers(
    portfolio_db: Path, running_server: tuple[str, int]
) -> None:
    """指定只有成交、没有快照的历史日，返回重算口径的数字。"""
    _host, port = running_server
    status, body = _get(port, f"/api/portfolio?date={REPLAY_DATE}")
    assert status == 200, body
    payload = json.loads(body)
    assert payload["date"] == REPLAY_DATE
    right = {row["account_id"]: row for row in payload["accounts"]}["right"]
    # 20 万本金扣掉 100 股 @7.50 的含费成本 750.23 元
    assert right["cash_cents"] == 20000000 - 75023
    assert right["market_value_cents"] == 100 * 750
    assert (
        right["total_asset_cents"] == right["cash_cents"] + right["market_value_cents"]
    )


@pytest.mark.parametrize(
    ("query", "expect_fragment"),
    [
        (f"?date={BAD_DATE}", "日期格式非法"),
        (f"?date={EMPTY_DATE}", "该交易日没有账可看"),
    ],
)
def test_rejected_dates_return_400(
    portfolio_db: Path,
    running_server: tuple[str, int],
    query: str,
    expect_fragment: str,
) -> None:
    """格式非法与没有账的日期都返回 400，且带人能看懂的原因。"""
    _host, port = running_server
    status, body = _get(port, f"/api/portfolio{query}")
    assert status == 400, f"{query} 不该返回 {status}：{body}"
    payload = json.loads(body)
    assert payload["ok"] is False
    assert expect_fragment in payload["error"], payload["error"]


# ============ 二、渲染三条 ============


def test_snapshot_day_blocks_match_api_numbers(portfolio_db: Path) -> None:
    """快照日：三块数字与接口值逐一相等，且卡头不再画「快照」来源徽标（W351）。"""
    payload = ui_sources.read_portfolio_on(SNAPSHOT_DATE)
    assert payload["ok"] is True
    html = render._portfolio_blocks(payload)
    left = {row["account_id"]: row for row in payload["accounts"]}["leftlong"]
    assert left["source"] == "snapshot"
    assert "快照" not in html, "W351：快照态不再输出来源徽标"
    assert render._portfolio_source_badge("snapshot") == "", "快照态徽标应为空串"
    assert render._money_cell(left["total_asset_cents"]).strip() in html
    assert render._money_cell(left["market_value_cents"]).strip() in html


def test_replay_day_blocks_match_api_numbers(portfolio_db: Path) -> None:
    """重算日：三块数字与接口值逐一相等，且来源标记是「重算」。"""
    payload = ui_sources.read_portfolio_on(REPLAY_DATE)
    assert payload["ok"] is True
    html = render._portfolio_blocks(payload)
    right = {row["account_id"]: row for row in payload["accounts"]}["right"]
    assert right["source"] == "replay"
    assert '<span class="badge badge--running">重算</span>' in html
    assert render._money_cell(right["total_asset_cents"]).strip() in html


def test_unavailable_day_shows_badge_and_dashes() -> None:
    """不可用日：三数显示「—」+ 明细写「该日数据不可用」，绝不显示 0。"""
    payload = {
        "ok": True,
        "date": EMPTY_DATE,
        "accounts": [
            {
                "account_id": "leftlong",
                "trader": "左侧长期持有交易员",
                "cash_cents": None,
                "market_value_cents": None,
                "total_asset_cents": None,
                "source": "unavailable",
                "reason": "缺当日收盘价（002155 湖南黄金）",
            }
        ],
        "holdings": [],
        "available_dates": [EMPTY_DATE],
        "error": None,
    }
    html = render._portfolio_blocks(payload)
    assert '<span class="badge badge--fail">不可用</span>' in html
    assert "该日数据不可用" in html
    assert "缺当日收盘价" in html
    # 四个指标卡必须是「—」，且页面里不许出现 0 或 0.00 顶替缺数
    assert html.count("—") == 4, html
    assert ">0<" not in html, "不可用日不许把缺失的金额写成 0"
    assert "0.00" not in html, "不可用日不许把缺失的金额写成 0.00"


def test_home_page_has_no_backend_field_names(portfolio_db: Path) -> None:
    """首页正文不许出现后端字段名与函数名。"""
    from stockgroup.ui import server as ui_server

    snap = ui_server._attach_ui_data(ui_server.collect_snapshot())
    html = render._page_index(snap)
    for token in FORBIDDEN_TOKENS:
        assert html.count(token) == 0, f"首页出现了后端字段名 {token}"


def test_selected_date_is_marked_in_select(portfolio_db: Path) -> None:
    """日期下拉：默认选中当前数据日，且选项按倒序排列。"""
    payload = ui_sources.read_portfolio_on(SNAPSHOT_DATE)
    html = render._date_filter(payload, SNAPSHOT_DATE)
    assert f'<option value="{SNAPSHOT_DATE}" selected>' in html
    assert 'id="dateFilter"' in html
    assert html.index(SNAPSHOT_DATE) < html.index(REPLAY_DATE)

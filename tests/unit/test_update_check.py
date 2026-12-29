"""首页「更新数据」判定（W272）：最近交易日纯函数、行情源探针与只读接口 GET /api/update-check。

覆盖需求 docs/需求/需求_20261229_更新按钮交易日判定.md 的验收：
    · A-01 表驱动 ≥8 组：交易日 15:00 后 / 15:00 前、库=今天 / 上一交易日 / 更早、
      周六周日、国庆 2026-10-01 周四休市、库内无 daily 行、行情源不可达；
    · A-02 只读接口 GET /api/update-check：200 带 can_update 等字段、失败非 2xx；
    · A-05 失败时不出现「已完成」口径（latest_trade_date 为 None、can_update=false）；
    · 判定阶段不写库、不写文件、不启子进程（用临时库 sha256 与目录条目对照自证）。

所有用例把探针与时钟打桩：不联网、不碰真实 data/stockgroup.db、不写真实 data/ 下任何文件。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import threading
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config as _config
from stockgroup.ui import server as srv
from stockgroup.ui import sources as ui_sources

# 东八区固定偏移：用例里的时刻一律显式写 +08:00，不依赖系统时区
TZ = timezone(timedelta(hours=8))

# 一段连续的交易日（12-21 周一 ~ 12-25 周五，12-28 周一，12-29 周二）
WEEK_DAYS: list[str] = [
    "2026-12-21",
    "2026-12-22",
    "2026-12-23",
    "2026-12-24",
    "2026-12-25",
    "2026-12-28",
    "2026-12-29",
]

# 2026 年国庆前最后几个交易日（09-29 周二、09-30 周三；10-01 周四休市）
NATIONAL_DAYS: list[str] = ["2026-09-25", "2026-09-28", "2026-09-29", "2026-09-30"]


def _at(text: str) -> datetime:
    """把 "YYYY-MM-DD HH:MM" 文本解析成东八区时刻。

    功能：用例表里写可读的时刻文本，这里统一补上 +08:00 时区。
    参数：
        text: 形如 "2026-12-29 15:30" 的本地时刻文本。
    返回：带 +08:00 时区的 datetime。
    异常：格式不符时由 datetime.strptime 抛出（用例数据写错就红）。
    副作用：无。
    """
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)


def _sha256(path: Path) -> str:
    """算文件 sha256，用于自证判定期间临时库未被改写。

    功能：分块读取并累加摘要；文件不存在返回空串。
    参数：
        path: 待算摘要的文件路径。
    返回：十六进制摘要串。
    异常：无（读失败按不存在处理）。
    副作用：只读打开文件一次。
    """
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _make_bar_db(path: Path, latest_daily: str | None) -> Path:
    """造一本只带 bar 表的小库，灌不灌 daily 行由入参决定。

    功能：走正式建表脚本建表；latest_daily 为 None 时只灌一行 etf（验证「库内无
          daily 行 → 可更新」）。同时确保 idx_bar_trade_date 存在，走快路径。
    参数：
        path: 库文件路径（父目录不存在时自动创建）。
        latest_daily: 要灌的 daily 最新交易日，None 表示不灌 daily 行。
    返回：该路径。
    异常：建表或灌数失败由 sqlite3 抛出（不吞）。
    副作用：写一个 sqlite 文件（在调用方给的临时目录里）。
    """
    import sqlite3

    from stockgroup.data.db import apply_migrations

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        apply_migrations(conn)
        if latest_daily is not None:
            conn.execute(
                "INSERT INTO bar (code, trade_date, kind, open_cents, high_cents,"
                " low_cents, close_cents, vol, created_at, updated_at)"
                " VALUES ('600000', ?, 'daily', 1000, 1010, 990, 1005, 100, 't', 't')",
                (latest_daily,),
            )
        conn.execute(
            "INSERT INTO bar (code, trade_date, kind, open_cents, high_cents,"
            " low_cents, close_cents, vol, created_at, updated_at)"
            " VALUES ('510300', '2026-12-30', 'etf', 1000, 1010, 990, 1005, 100, 't', 't')"
        )
        conn.commit()
    finally:
        conn.close()
    return path


def _request(port: int, path: str) -> tuple[int, str]:
    """向临时服务发一次 GET，返回状态码与响应体文本。

    功能：用标准库 http.client 直连 127.0.0.1:<port>。
    参数：
        port: 临时服务监听端口。
        path: 请求路径（含查询串）。
    返回：(状态码, UTF-8 解码后的响应体)。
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


@pytest.fixture
def temp_root() -> Any:
    """在 config.TMP_DIR 下建一个以 _w272_ 开头的临时目录，用完删除。

    功能：本机沙箱下 pytest 的 tmp_path 会 WinError 5，按既有约定用
          config.TMP_DIR 下确定性目录名。
    参数：无。
    返回：生成器，产出临时目录 Path。
    异常：目录创建失败由 mkdir 抛出。
    副作用：创建并删除一个临时目录。
    """
    import shutil
    import uuid

    root = Path(_config.TMP_DIR) / f"_w272_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module")
def running_server() -> Any:
    """起一个只绑回环的临时 UI 服务，供本模块复用。

    功能：调用 create_server(port=0) 让系统分配空闲端口，后台线程提供服务。
    参数：无。
    返回：生成器，产出 (地址, 端口)。
    异常：端口占用或绑定失败由 create_server 抛出。
    副作用：启动并关闭一次 HTTP 服务；仅监听 127.0.0.1。
    """
    server = srv.create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield host, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ============ 一、A-01 表驱动：纯函数 decide_update ============


@pytest.mark.parametrize(
    ("label", "now_text", "db_latest", "days", "expect_can_update", "expect_latest"),
    [
        (
            "交易日15:00后且库=今天→已是最新",
            "2026-12-29 15:30",
            "2026-12-29",
            WEEK_DAYS,
            False,
            "2026-12-29",
        ),
        (
            "交易日15:00后且库=上一交易日→可更新",
            "2026-12-29 16:05",
            "2026-12-28",
            WEEK_DAYS,
            True,
            "2026-12-29",
        ),
        (
            "交易日15:00整（含15:00）且库=上一交易日→可更新",
            "2026-12-29 15:00",
            "2026-12-28",
            WEEK_DAYS,
            True,
            "2026-12-29",
        ),
        (
            "交易日15:00前且库=上一交易日→已是最新",
            "2026-12-29 14:59",
            "2026-12-28",
            WEEK_DAYS,
            False,
            "2026-12-28",
        ),
        (
            "交易日15:00前且库更早→可更新",
            "2026-12-29 10:00",
            "2026-12-25",
            WEEK_DAYS,
            True,
            "2026-12-28",
        ),
        (
            "周六→最近交易日为周五",
            "2026-12-26 10:00",
            "2026-12-25",
            [d for d in WEEK_DAYS if d <= "2026-12-25"],
            False,
            "2026-12-25",
        ),
        (
            "周日→最近交易日为周五",
            "2026-12-27 10:00",
            "2026-12-24",
            [d for d in WEEK_DAYS if d <= "2026-12-25"],
            True,
            "2026-12-25",
        ),
        (
            "国庆2026-10-01周四休市→最近交易日为2026-09-30",
            "2026-10-01 16:00",
            "2026-09-30",
            NATIONAL_DAYS,
            False,
            "2026-09-30",
        ),
        (
            "国庆2026-10-01周四休市且库=09-29→可更新",
            "2026-10-01 16:00",
            "2026-09-29",
            NATIONAL_DAYS,
            True,
            "2026-09-30",
        ),
        (
            "库内无daily行→可更新",
            "2026-12-29 16:00",
            None,
            WEEK_DAYS,
            True,
            "2026-12-29",
        ),
    ],
)
def test_decide_update_table(
    label: str,
    now_text: str,
    db_latest: str | None,
    days: list[str],
    expect_can_update: bool,
    expect_latest: str,
) -> None:
    """A-01 表驱动：每组入参都要求 ok=True、can_update 与最近交易日符合口径。"""
    result = ui_sources.decide_update(_at(now_text), db_latest, days)
    assert result["ok"] is True, f"{label}：{result}"
    assert result["can_update"] is expect_can_update, f"{label}：{result}"
    assert result["latest_trade_date"] == expect_latest, f"{label}：{result}"
    assert result["db_latest_date"] == db_latest, f"{label}：{result}"
    assert result["error"] is None, f"{label}：{result}"
    assert isinstance(result["basis"], dict), f"{label}：{result}"


def test_decide_update_fails_when_source_has_no_earlier_day() -> None:
    """交易日列表为空（或只有今天之后）时判不出最近交易日，必须 ok=False 不冒充结论。"""
    result = ui_sources.decide_update(_at("2026-12-29 16:00"), "2026-12-28", [])
    assert result["ok"] is False
    assert result["can_update"] is False
    assert result["latest_trade_date"] is None
    assert isinstance(result["error"], str) and result["error"], result


def test_decide_update_is_pure_and_order_independent() -> None:
    """纯函数：不读时钟、不联网；交易日列表乱序/重复/含非法日期都得到同一结论。"""
    days = ["2026-12-29", "2026-12-24", "2026-12-29", "bad", "2026-02-30", "2026-12-25"]
    result = ui_sources.decide_update(_at("2026-12-29 16:00"), "2026-12-25", days)
    assert result["ok"] is True
    assert result["can_update"] is True
    assert result["latest_trade_date"] == "2026-12-29"
    # days 里的非法日期不会进入判定依据的源最新交易日
    assert result["basis"]["source_latest_trade_date"] == "2026-12-29"


def test_decide_update_treats_previous_day_before_1500_without_today_bar() -> None:
    """今天是交易日但行情源还没出今天日K（15:00 后也一样）→ 最近交易日退回上一交易日。

    功能：锁住 Q-2 的「15:00 后且行情源已有当日日K」双条件：只过了 15:00 但源里
          没有今天这根日K，仍不能把今天当最近交易日。
    """
    result = ui_sources.decide_update(
        _at("2026-12-29 16:30"),
        "2026-12-28",
        [d for d in WEEK_DAYS if d < "2026-12-29"],
    )
    assert result["ok"] is True
    assert result["can_update"] is False
    assert result["latest_trade_date"] == "2026-12-28"
    assert result["basis"]["today"] == "2026-12-29"


def test_decide_update_understands_utc_aware_now() -> None:
    """带 +00:00 时区的时刻按东八区换算：UTC 07:30 = 东八区 15:30 已收盘。"""
    now_utc = datetime(2026, 12, 29, 7, 30, tzinfo=UTC)
    result = ui_sources.decide_update(now_utc, "2026-12-28", WEEK_DAYS)
    assert result["ok"] is True
    assert result["can_update"] is True
    assert result["latest_trade_date"] == "2026-12-29"


# ============ 二、探测与编排：check_update / probe_trading_days / read_daily_latest_date ============


def test_probe_uses_tencent_index_kline_and_sorts_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """探针必须走 fetch.fetch_kline（腾讯指数日K），把 day 升序去重返回，不看星期。"""
    from stockgroup.data import fetch

    captured: dict[str, Any] = {}

    def fake_kline(symbol: str, days: int = fetch.KLINE_DAYS) -> list[dict[str, str]]:
        captured["symbol"] = symbol
        captured["days"] = days
        return [
            {"day": "2026-12-29"},
            {"day": "2026-12-26"},
            {"day": "2026-12-25"},
            {"day": "bad"},
        ]

    monkeypatch.setattr(fetch, "fetch_kline", fake_kline)
    probe = ui_sources.probe_trading_days()
    assert probe["ok"] is True, probe
    assert captured["symbol"] == "sh000001", captured
    assert probe["source"] == "tencent_index_kline"
    assert probe["days"] == ["2026-12-25", "2026-12-26", "2026-12-29"]


def test_probe_marks_source_unreachable_as_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fetch_kline 抛 OSError（两域名都失败）→ 探针 ok=False，给一句人话中文原因。"""
    from stockgroup.data import fetch

    def boom(symbol: str, days: int = fetch.KLINE_DAYS) -> list[dict[str, str]]:
        raise OSError("connect timeout")

    monkeypatch.setattr(fetch, "fetch_kline", boom)
    probe = ui_sources.probe_trading_days()
    assert probe["ok"] is False
    assert probe["days"] == []
    assert "行情源" in probe["error"]
    assert "Traceback" not in probe["error"]


def test_read_daily_latest_date_returns_none_when_no_daily_rows(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库内只有 etf/index 行时返回 date=None 且 ok=True（按需求视为可更新）。"""
    db_path = _make_bar_db(temp_root / "no_daily.db", None)
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    result = ui_sources.read_daily_latest_date()
    assert result["ok"] is True
    assert result["date"] is None
    assert result["error"] is None


def test_read_daily_latest_date_returns_latest_daily(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库里有 daily 行时返回最新 trade_date，且 etf 行更晚也不盖过 daily。"""
    db_path = _make_bar_db(temp_root / "with_daily.db", "2026-12-28")
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    result = ui_sources.read_daily_latest_date()
    assert result["ok"] is True
    assert result["date"] == "2026-12-28"
    assert result["error"] is None


def test_read_daily_latest_date_reports_missing_db_as_no_rows(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库文件不存在时 ok=True、date=None，不编日期也不会报失败。"""
    monkeypatch.setattr(_config, "DB_PATH", temp_root / "missing.db")
    result = ui_sources.read_daily_latest_date()
    assert result["ok"] is True
    assert result["date"] is None


def test_read_daily_latest_date_fails_on_corrupt_db(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库文件损坏（不是 sqlite）时 ok=False，带人话原因，不抛异常。"""
    bad = temp_root / "corrupt.db"
    bad.write_bytes(b"not a sqlite file")
    monkeypatch.setattr(_config, "DB_PATH", bad)
    result = ui_sources.read_daily_latest_date()
    assert result["ok"] is False
    assert result["date"] is None
    assert "暂时读不到库里的最新交易日" in result["error"]


def test_check_update_orchestrates_probe_once_and_writes_nothing(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_update 编排：读库 + 探针各一次，返回字段齐；临时库 sha256 前后不变。"""
    db_path = _make_bar_db(temp_root / "orchestrate.db", "2026-12-28")
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    before_sha = _sha256(db_path)
    before_entries = sorted(p.name for p in temp_root.iterdir())
    calls: dict[str, int] = {"probe": 0}

    monkeypatch.setattr(ui_sources, "now_local", lambda: _at("2026-12-29 16:00"))
    real_probe = ui_sources.probe_trading_days

    def counted_probe() -> dict[str, Any]:
        calls["probe"] += 1
        return real_probe()

    from stockgroup.data import fetch

    monkeypatch.setattr(
        fetch,
        "fetch_kline",
        lambda symbol, days=0: [{"day": d} for d in WEEK_DAYS],
    )
    monkeypatch.setattr(ui_sources, "probe_trading_days", counted_probe)

    payload = ui_sources.check_update()
    assert calls["probe"] == 1
    assert payload["ok"] is True, payload
    assert payload["can_update"] is True
    assert payload["latest_trade_date"] == "2026-12-29"
    assert payload["db_latest_date"] == "2026-12-28"
    assert payload["now"] == "2026-12-29T16:00:00+08:00"
    assert payload["error"] is None
    assert _sha256(db_path) == before_sha, "判定阶段改写了库文件"
    assert sorted(p.name for p in temp_root.iterdir()) == before_entries


def test_check_update_source_failure_has_no_completed_impression(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-05：行情源不可达时 ok=False、can_update=False、latest_trade_date=None。"""
    db_path = _make_bar_db(temp_root / "fail.db", "2026-12-28")
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    monkeypatch.setattr(ui_sources, "now_local", lambda: _at("2026-12-29 16:00"))
    monkeypatch.setattr(
        ui_sources,
        "probe_trading_days",
        lambda: {
            "ok": False,
            "days": [],
            "source": "tencent_index_kline",
            "symbol": "sh000001",
            "error": "行情源暂时不可达，判不出最近交易日，请稍后再试。",
            "detail": "腾讯指数日K取数失败：OSError('timed out')",
        },
    )
    payload = ui_sources.check_update()
    assert payload["ok"] is False
    assert payload["can_update"] is False
    assert payload["latest_trade_date"] is None
    assert "行情源" in payload["error"]
    assert "Traceback" not in payload["error"]
    assert "D:\\" not in payload["error"]


def test_check_update_db_failure_returns_failure_without_probing(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """读库失败先返回，不联网；失败形态与源不可达一致。"""
    bad = temp_root / "corrupt.db"
    bad.write_bytes(b"not a sqlite file")
    monkeypatch.setattr(_config, "DB_PATH", bad)
    monkeypatch.setattr(ui_sources, "now_local", lambda: _at("2026-12-29 16:00"))

    def forbidden_probe() -> dict[str, Any]:
        raise AssertionError("读库失败后不应再调用行情源探针")

    monkeypatch.setattr(ui_sources, "probe_trading_days", forbidden_probe)
    payload = ui_sources.check_update()
    assert payload["ok"] is False
    assert payload["can_update"] is False
    assert payload["latest_trade_date"] is None
    assert "暂时读不到库里的最新交易日" in payload["error"]


# ============ 三、A-02 只读接口 GET /api/update-check ============


def test_update_check_endpoint_ok_returns_contract_fields(
    temp_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    running_server: tuple[str, int],
) -> None:
    """接口 200：can_update 是 bool、带 latest_trade_date/db_latest_date/now/basis。

    功能：锁定前端 run-panel.js 依赖的契约字段（can_update 必须 boolean），
          并验证请求前后临时库 sha256 不变。
    """
    db_path = _make_bar_db(temp_root / "endpoint.db", "2026-12-28")
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    before_sha = _sha256(db_path)
    monkeypatch.setattr(ui_sources, "now_local", lambda: _at("2026-12-29 16:00"))
    monkeypatch.setattr(
        ui_sources,
        "probe_trading_days",
        lambda: {
            "ok": True,
            "days": list(WEEK_DAYS),
            "source": "tencent_index_kline",
            "symbol": "sh000001",
            "error": None,
            "detail": None,
        },
    )
    _host, port = running_server
    status, body = _request(port, "/api/update-check")
    assert status == 200, body
    payload = json.loads(body)
    assert payload["ok"] is True
    assert payload["can_update"] is True
    assert isinstance(payload["can_update"], bool)
    assert payload["latest_trade_date"] == "2026-12-29"
    assert payload["db_latest_date"] == "2026-12-28"
    assert payload["now"] == "2026-12-29T16:00:00+08:00"
    assert isinstance(payload["basis"], dict)
    assert payload["error"] is None
    assert _sha256(db_path) == before_sha


def test_update_check_endpoint_already_latest_returns_false(
    temp_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    running_server: tuple[str, int],
) -> None:
    """接口 200：库已是最新交易日时 can_update=false、latest_trade_date 仍是该日。"""
    db_path = _make_bar_db(temp_root / "latest.db", "2026-12-29")
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    monkeypatch.setattr(ui_sources, "now_local", lambda: _at("2026-12-29 16:00"))
    monkeypatch.setattr(
        ui_sources,
        "probe_trading_days",
        lambda: {
            "ok": True,
            "days": list(WEEK_DAYS),
            "source": "tencent_index_kline",
            "symbol": "sh000001",
            "error": None,
            "detail": None,
        },
    )
    _host, port = running_server
    status, body = _request(port, "/api/update-check")
    assert status == 200, body
    payload = json.loads(body)
    assert payload["can_update"] is False
    assert payload["latest_trade_date"] == "2026-12-29"


def test_update_check_endpoint_failure_is_503_with_human_error(
    temp_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    running_server: tuple[str, int],
) -> None:
    """行情源不可达 → 非 2xx（503），回包 can_update=false、latest_trade_date=None。"""
    db_path = _make_bar_db(temp_root / "fail_http.db", "2026-12-28")
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    monkeypatch.setattr(ui_sources, "now_local", lambda: _at("2026-12-29 16:00"))
    monkeypatch.setattr(
        ui_sources,
        "probe_trading_days",
        lambda: {
            "ok": False,
            "days": [],
            "source": "tencent_index_kline",
            "symbol": "sh000001",
            "error": "行情源暂时不可达，判不出最近交易日，请稍后再试。",
            "detail": "腾讯指数日K取数失败：OSError('timed out')",
        },
    )
    _host, port = running_server
    status, body = _request(port, "/api/update-check")
    assert status == 503, f"判定失败必须非 2xx，实际 {status}：{body}"
    payload = json.loads(body)
    assert payload["ok"] is False
    assert payload["can_update"] is False
    assert payload["latest_trade_date"] is None
    assert "行情源" in payload["error"]
    # 技术详情不进响应体
    assert "detail" not in payload
    assert "Traceback" not in body
    assert "timed out" not in payload["error"]


def test_update_check_endpoint_is_read_only_get(
    temp_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    running_server: tuple[str, int],
) -> None:
    """接口不改数据库文件、不在临时目录产文件（只读接口的副作用自证）。"""
    db_path = _make_bar_db(temp_root / "readonly.db", "2026-12-28")
    monkeypatch.setattr(_config, "DB_PATH", db_path)
    monkeypatch.setattr(ui_sources, "now_local", lambda: _at("2026-12-29 16:00"))
    monkeypatch.setattr(
        ui_sources,
        "probe_trading_days",
        lambda: {
            "ok": True,
            "days": list(WEEK_DAYS),
            "source": "tencent_index_kline",
            "symbol": "sh000001",
            "error": None,
            "detail": None,
        },
    )
    before_sha = _sha256(db_path)
    before_entries = sorted(p.name for p in temp_root.iterdir())
    _host, port = running_server
    for _ in range(2):
        status, body = _request(port, "/api/update-check")
        assert status == 200, body
    assert _sha256(db_path) == before_sha
    assert sorted(p.name for p in temp_root.iterdir()) == before_entries

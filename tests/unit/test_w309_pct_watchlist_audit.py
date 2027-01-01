"""W309：pct_watchlist / audit 两数据集接入 build-hub 与 UI 08 段的单元测试。

功能：
    逐条钉住需求 `docs/需求/需求_20261231_pct_watchlist与审计意见.md` A-01~A-08 与
    `csv-contracts.md` §3.6 / `cli-contracts.md` §18.9、§13.14：
    ① DATASETS 14 键、DATASET_SPECS 两键有 spec；
    ② 名单请求只读解析（去重保序、非法行忽略、超硬上限 40 截断、缺失 0 行+gap）；
    ③ 分位本地算 (seq-1)/(max-1)*100 四位小数保留尾零，seq==1 写 0.0000，max<=1 空；
    ④ Wind 额度耗尽 stop_reason=wind_quota_exhausted、留空不补 0、gaps 一条；
    ⑤ audit 历史沿用优先、未覆盖走 Wind、仍缺留空+gap、report_date 2025-12-31；
    ⑥ UI 08 段三态：ok 摘要 / empty / missing（原因取自真实 error）。

为什么不用 pytest 的 `tmp_path`：本机 basetemp 被沙箱 ACL 拒绝，故自建
    `data/tmp/test_w309/<uuid12>/` 并在用例结束后删除；不写真实 `data/hub`、`data/collect`。
副作用：仅在本仓库 `data/tmp/` 下建、删一次性夹具目录；monkeypatch 只作用于进程内。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.data import contracts
from stockgroup.data import wind as wind_mod
from stockgroup.data.hubbuild.build import (
    DATASET_SPECS,
    DATASETS,
    DEFAULT_DATASETS,
    W1_DATASETS,
)
from stockgroup.data.hubbuild.sources import (
    audit_a,
    pct_watchlist_a,
    watchlist_a,
)
from stockgroup.ui import render, sources

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w309"
DAY: date = date(2026, 12, 31)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """一次用例独占的临时目录，结束即删；不触碰真实数据目录。"""
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_request(root: Path, codes: list[str], day: date = DAY) -> Path:
    """写一份名单请求文件（UTF-8-BOM，一行一个代码）。"""
    path = watchlist_a.request_path(root, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\ufeff" + "\n".join(codes) + "\n", encoding="utf-8")
    return path


def _wind_payload(rows: list[list[object]]) -> str:
    """构造 get_stock_fundamentals 风格的回传文本（列名同 Wind 实际）。"""
    payload = {
        "data": {
            "data": [
                {
                    "columns": [
                        {"name": "Wind代码"},
                        {"name": "证券简称"},
                        {"name": "市盈率(PE,TTM)"},
                        {"name": "市盈率近5年分位数"},
                        {"name": "市盈率近5年最大序号"},
                        {"name": "市盈率近5年序号"},
                        {"name": "市净率"},
                        {"name": "市净率近5年最大序号"},
                        {"name": "市净率近5年序号"},
                        {"name": "市销率"},
                        {"name": "市销率近5年最大序号"},
                        {"name": "市销率近5年序号"},
                        {"name": "股息率(TTM)"},
                    ],
                    "rows": rows,
                }
            ]
        }
    }
    return json.dumps(payload, ensure_ascii=False)


def test_datasets_are_fourteen_keys_with_specs() -> None:
    """A-01：DATASETS 末尾追加 pct_watchlist、audit 两键，且 DATASET_SPECS 有 spec。"""
    assert len(DATASETS) == 14
    assert DATASETS[-2:] == ("pct_watchlist", "audit")
    assert DATASET_SPECS["pct_watchlist"].prefix == "pct_watchlist"
    assert DATASET_SPECS["audit"].subdir == "事件"
    assert DEFAULT_DATASETS == W1_DATASETS


def test_request_parsing_keeps_order_and_dedupes(case_dir: Path) -> None:
    """A-03：去重保首现、非法行忽略计 invalid_lines、重复计 duplicates。"""
    _write_request(
        case_dir,
        ["600000", "000001", "600000", "# 注释", "abc", "", " 000002 ", "600000"],
    )

    request = watchlist_a.read_request(case_dir, DAY)

    assert request.exists is True
    assert request.codes == ("600000", "000001", "000002")
    assert request.duplicates == 2
    assert request.invalid_lines == 2
    assert request.truncated == 0


def test_request_cap_truncates_to_forty(case_dir: Path) -> None:
    """A-03：去重后超硬上限 40 只 → 保留前 40 只并报 truncated。"""
    codes = [f"{index:06d}" for index in range(1, 48)]
    _write_request(case_dir, codes)

    request = watchlist_a.read_request(case_dir, DAY)

    assert len(request.codes) == config.PCT_WATCHLIST_CAP == 40
    assert request.truncated == 7
    assert request.codes[0] == "000001" and request.codes[-1] == "000040"


def test_missing_request_file_gives_zero_rows_and_gap(case_dir: Path) -> None:
    """A-03：名单文件缺失 → 0 行、stop_reason=no_request_file、REQ_FILE 缺口一条。"""
    rows, checks, gaps = pct_watchlist_a.load_pct_watchlist(case_dir, DAY)

    assert rows == []
    assert checks["requested"] == 0
    assert checks["stop_reason"] == "no_request_file"
    filled = checks["filled"]
    missing = checks["missing"]
    assert isinstance(filled, int) and isinstance(missing, int)
    assert filled + missing == 0
    assert len(gaps) == 1
    assert gaps[0]["code"] == "ALL(0)"
    assert gaps[0]["field"] == "REQ_FILE"
    assert "不存在" in gaps[0]["error"]


def test_pct_text_rounding_and_blank_rules() -> None:
    """A-04：seq==1 且 max==1211 写 0.0000；max<=1 或 seq 空写空串。"""
    assert pct_watchlist_a._pct_text(1, 1211) == "0.0000"
    assert pct_watchlist_a._pct_text(1211, 1211) == "100.0000"
    assert pct_watchlist_a._pct_text(None, 1211) == ""
    assert pct_watchlist_a._pct_text(3, 1) == ""
    assert pct_watchlist_a._pct_text(3, None) == ""


def test_pct_watchlist_rows_and_checks_with_wind_stub(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-02/A-04：名单序出行、分位本地算、checks 必填齐全、逐只缺 gap。"""
    _write_request(case_dir, ["600000", "000001"])
    payload = _wind_payload(
        [
            [
                "600000.SH",
                "浦发银行",
                6.5,
                1.0,
                1211,
                1,
                0.7,
                1211,
                1211,
                2.0,
                1211,
                605,
                3.12,
            ]
        ]
    )

    class _StubClient:
        def __init__(self, url: str, token: str) -> None:
            self.calls = 0

        def call_tool(self, name: str, arguments: dict[str, object]) -> str:
            self.calls += 1
            return payload

    monkeypatch.setattr(wind_mod, "_load_credentials", lambda: ("http://stub", "t"))
    monkeypatch.setattr(wind_mod, "_McpClient", _StubClient)

    rows, checks, gaps = pct_watchlist_a.load_pct_watchlist(case_dir, DAY)

    assert [row["code"] for row in rows] == ["600000", "000001"]
    first = rows[0]
    assert first["pe_pct_5y"] == "0.0000"
    assert first["pb_pct_5y"] == "100.0000"
    assert first["ps_pct_5y"] == "49.9174"
    assert first["dv_ratio"] == "3.12"
    assert first["as_of"] == "2026-12-31"
    assert first["window"] == "近5年"
    assert first["pe_window_days"] == "1211"
    assert first["src"] == (
        "Wind get_stock_fundamentals（2026-12-31 截面）：PE/PB/PS 近5年序号与最大序号，"
        "本地算 (seq-1)/(max-1)*100"
    )
    second = rows[1]
    assert second["pe_pct_5y"] == "" and second["pb_pct_5y"] == ""
    assert checks["requested"] == 2
    assert checks["filled"] == 1
    assert checks["missing"] == 1
    assert checks["missing_codes"] == ["000001"]
    per_col = checks["per_col_filled"]
    assert isinstance(per_col, dict)
    assert per_col["pe_pct_5y"] == 1
    assert checks["stop_reason"] is None
    assert checks["row_order"] == "request"
    assert checks["request_readonly"] is True
    assert checks["wind_available"] is True
    assert checks["cross_day_comparable"] is False
    window = checks["window"]
    assert isinstance(window, str)
    assert "本次共 1 种窗口长度：[1211]" in window
    assert len(gaps) == 1 and gaps[0]["code"] == "000001"


def test_quota_exhausted_leaves_blank_and_records_gap(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-05：额度耗尽 → 行留空、stop_reason、gaps 一条、不补 0 不回退旧表。"""
    _write_request(case_dir, ["600000", "000001"])

    class _QuotaClient:
        def __init__(self, url: str, token: str) -> None:
            pass

        def call_tool(self, name: str, arguments: dict[str, object]) -> str:
            raise RuntimeError("MCP error: Wind 本月额度已用完")

    monkeypatch.setattr(wind_mod, "_load_credentials", lambda: ("http://stub", "t"))
    monkeypatch.setattr(wind_mod, "_McpClient", _QuotaClient)

    rows, checks, gaps = pct_watchlist_a.load_pct_watchlist(case_dir, DAY)

    assert len(rows) == 2
    assert all(row["pe_pct_5y"] == "" for row in rows)
    assert all(row["pb_pct_5y"] == "" for row in rows)
    assert checks["stop_reason"] == "wind_quota_exhausted"
    assert checks["requested"] == 2
    assert checks["filled"] == 0
    assert checks["missing"] == 2
    assert checks["wind_available"] is False
    quota_gaps = [gap for gap in gaps if "wind_quota_exhausted" in gap["error"]]
    assert len(quota_gaps) == 1
    assert quota_gaps[0]["code"] == "ALL(2)"
    assert quota_gaps[0]["field"] == "pe_pct_5y/pb_pct_5y/ps_pct_5y/dv_ratio"


def test_audit_reuses_history_then_wind_then_blank(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-06：历史已覆盖沿用不重取、未覆盖走 Wind、仍缺留空并登记 gap。"""
    _write_request(case_dir, ["600000", "000001"])
    event_dir = case_dir / "事件"
    event_dir.mkdir(parents=True, exist_ok=True)
    history = event_dir / "audit_20261211.csv"
    history.write_text(
        "code,name,audit_type,audit_firm,report_date\n"
        "600000,浦发银行,标准无保留意见,毕马威华振会计师事务所,2025-12-31\n",
        encoding="utf-8",
    )
    payload = json.dumps(
        {
            "data": {
                "data": [
                    {
                        "columns": [
                            {"name": "Wind代码"},
                            {"name": "证券简称"},
                            {"name": "2025年审计意见类别"},
                            {"name": "2025年审计机构名称"},
                        ],
                        "rows": [["000001.SZ", "平安银行", "", ""]],
                    }
                ]
            }
        },
        ensure_ascii=False,
    )

    class _StubClient:
        def __init__(self, url: str, token: str) -> None:
            self.calls = 0

        def call_tool(self, name: str, arguments: dict[str, object]) -> str:
            self.calls += 1
            return payload

    monkeypatch.setattr(wind_mod, "_load_credentials", lambda: ("http://stub", "t"))
    monkeypatch.setattr(wind_mod, "_McpClient", _StubClient)

    rows, checks, gaps = audit_a.load_audit(case_dir, DAY)

    assert [row["code"] for row in rows] == ["600000", "000001"]
    assert rows[0]["audit_type"] == "标准无保留意见"
    assert rows[0]["audit_firm"] == "毕马威华振会计师事务所"
    assert rows[0]["report_date"] == "2025-12-31"
    assert rows[1]["audit_type"] == "" and rows[1]["audit_firm"] == ""
    assert rows[1]["report_date"] == ""
    assert checks["list_rows"] == 2
    assert checks["history"] == 1
    assert checks["filled"] == 1
    assert checks["empty"] == 1
    assert checks["empty_codes"] == ["000001"]
    assert checks["report_date"] == "2025-12-31（年报口径，非当日数据）"
    assert checks["row_order"] == "request"
    assert any(gap["code"] == "000001" for gap in gaps)


def test_audit_history_copy_columns_match_contract() -> None:
    """A-02：audit 列契约等于 contracts.AUDIT_COLUMNS，pct 15 列同 contracts。"""
    assert audit_a.AUDIT_OUT_COLUMNS == contracts.AUDIT_COLUMNS
    assert pct_watchlist_a.PCT_WATCHLIST_OUT_COLUMNS == contracts.PCT_WATCHLIST_COLUMNS
    assert len(contracts.PCT_WATCHLIST_COLUMNS) == 15
    assert len(contracts.AUDIT_COLUMNS) == 5


def _make_watchlist_db(path: Path, count: int) -> None:
    """造一个只含 valuation_watchlist 表的派生层 tmp 库（count 行）。"""
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE valuation_watchlist (as_of TEXT, code TEXT)")
        for index in range(count):
            conn.execute(
                "INSERT INTO valuation_watchlist (as_of, code) VALUES (?, ?)",
                ("2026-12-24", f"{index:06d}"),
            )
        conn.commit()
    finally:
        conn.close()


def test_watchlist_state_ok_and_empty_and_missing(case_dir: Path) -> None:
    """A-08：三态判定：ok 给行数与 as_of、empty 给 0、missing 带真实原因。"""
    ok_db = case_dir / "hub_ok.db"
    _make_watchlist_db(ok_db, 1)
    empty_db = case_dir / "hub_empty.db"
    _make_watchlist_db(empty_db, 0)
    no_table_db = case_dir / "hub_notable.db"
    sqlite3.connect(no_table_db).close()

    state_ok = sources.watchlist_state(ok_db)
    state_empty = sources.watchlist_state(empty_db)
    state_notable = sources.watchlist_state(no_table_db)
    state_nofile = sources.watchlist_state(case_dir / "missing.db")

    assert state_ok[0] == "ok" and state_ok[1] == 1 and state_ok[2] == "2026-12-24"
    assert state_empty[0] == "empty" and state_empty[1] == 0 and state_empty[3] is None
    notable_error = state_notable[3]
    nofile_error = state_nofile[3]
    assert isinstance(notable_error, str) and isinstance(nofile_error, str)
    assert state_notable[0] == "missing" and "valuation_watchlist" in notable_error
    assert state_nofile[0] == "missing" and "库不存在" in nofile_error


def test_render_watchlist_three_states() -> None:
    """A-08：08 段渲染三态文案，ok 给「N 只 · 最新 as_of」且不出现表不存在。"""
    ok_html = render._watchlist_block(
        {"watchlist": {"ok": True, "state": "ok", "rows": 1101, "as_of": "2026-12-24"}}
    )
    empty_html = render._watchlist_block(
        {"watchlist": {"ok": True, "state": "empty", "rows": 0, "as_of": None}}
    )
    missing_html = render._watchlist_block(
        {
            "watchlist": {
                "ok": False,
                "state": "missing",
                "rows": 0,
                "as_of": None,
                "error": "读取 valuation_watchlist 失败：no such table: valuation_watchlist",
            }
        }
    )

    assert "1101" in ok_html and "2026-12-24" in ok_html
    assert "未建对应表" not in ok_html and "表不存在" not in ok_html
    assert "观察名单暂无数据" in empty_html and "0 行" in empty_html
    assert "未建对应表" not in empty_html
    assert "观察名单暂无来源" in missing_html
    assert "no such table" in missing_html
    assert "pct_watchlist → 表不存在" in missing_html


def test_render_watchlist_missing_has_single_legacy_phrase() -> None:
    """A-08 验收③：`当前库里未建对应表` 在 render.py 仅 missing 分支一处。"""
    text = (REPO_ROOT / "stockgroup" / "ui" / "render.py").read_text(encoding="utf-8")
    assert text.count("当前库里未建对应表") == 1
    block = render._watchlist_block(
        {"watchlist": {"ok": True, "state": "ok", "rows": 5, "as_of": "2026-12-24"}}
    )
    assert "当前库里未建对应表" not in block

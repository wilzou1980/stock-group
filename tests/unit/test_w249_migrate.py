"""W249 历史迁移与 PE 历史窗口的单测（2026-12-27 后端开发工程师）。

覆盖：
- `pe_history.series_window(until=...)` 按日截断——历史日回放不得拿到之后的
  序列尾巴（W249 点名缺陷，原实现 12-23 与 12-25 的 pct_local 4606 行全同）；
- `migrate_history.copy_hub_files` 的搬运口径（只搬 csv/meta/json、跳过
  qc_/bom_manifest、按 sha256 判 unchanged）与连跑幂等；
- `migrate_history.archive_outputs` 的冲突不覆盖规则与同日多份取最新；
- `migrate_ledger` 的台账/复盘解析（Unicode 减号、带括注的操作列、两处股数
  与毛额互校）。

全部用例只看 `tmp_path`，不碰真实 `data/` 与 `D:\\AI文档\\BOT`。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from stockgroup.data import migrate_history
from stockgroup.data.hubbuild import pe_history
from stockgroup.errors import ContractError


def test_series_window_truncates_at_day(tmp_path: Path) -> None:
    """历史日取序列必须截到当日：截断前 3 点、截到 12-23 只 2 点。"""
    conn = pe_history.connect(tmp_path / "pe.db")
    try:
        pe_history.upsert_day(conn, "2026-12-22", [("000001", "5.1000")])
        pe_history.upsert_day(conn, "2026-12-23", [("000001", "5.2000")])
        pe_history.upsert_day(conn, "2026-12-25", [("000001", "5.3000")])
        # 不带 until：整条序列（当日实时路径用）
        assert pe_history.series_window(conn, "000001") == [
            ("2026-12-22", "5.1000"),
            ("2026-12-23", "5.2000"),
            ("2026-12-25", "5.3000"),
        ]
        # 带 until：历史日回放只看当日及以前，不得看到 12-25 的点
        assert pe_history.series_window(conn, "000001", until="2026-12-23") == [
            ("2026-12-22", "5.1000"),
            ("2026-12-23", "5.2000"),
        ]
        assert pe_history.series_window(conn, "000001", until="2026-12-22") == [
            ("2026-12-22", "5.1000"),
        ]
        # 早于首日：空序列（分位留空，而不是拿后面几天的值）
        assert pe_history.series_window(conn, "000001", until="2026-12-21") == []
    finally:
        conn.close()


def _write(path: Path, text: str) -> None:
    """按 UTF-8 写测试夹具文件，父目录自动建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_copy_hub_files_rules_and_idempotent(tmp_path: Path) -> None:
    """只搬 csv/meta/json；qc_、README 跳过；第二遍全 unchanged。"""
    src = tmp_path / "data_hub"
    dst = tmp_path / "hub"
    _write(src / "收盘快照" / "snapshot_20261224.csv", "code,last\n000001,10.00\n")
    _write(src / "收盘快照" / "snapshot_20261224.meta.json", '{"rows": 1}\n')
    _write(src / "gaps_20261224.json", "[ ]\n")
    _write(src / "qc_20261224.json", "{}\n")
    _write(src / "README.md", "readme\n")
    _write(src / "名单请求" / "pct_watchlist_20261224.csv", "code\n000001\n")

    first = migrate_history.copy_hub_files(src, dst)
    assert first["files_total"] == 6
    # 搬 4 份（快照 csv + meta、gaps json、名单 csv）；qc_ 与 README.md 跳过
    assert first["copied"] == 4
    assert first["skipped"] == 2
    assert first["unchanged"] == 0
    assert (dst / "gaps_20261224.json").is_file()
    assert not (dst / "qc_20261224.json").exists()
    assert not (dst / "README.md").exists()

    # 跳过名单份：相对路径用正斜杠匹配（Windows 反斜杠曾导致 skip 失效）
    second = migrate_history.copy_hub_files(
        src, dst, skip={"名单请求/pct_watchlist_20261224.csv"}
    )
    assert second["copied"] == 0
    assert second["unchanged"] == 3
    assert second["skipped"] == 3


def test_archive_outputs_keeps_conflicting_target(tmp_path: Path) -> None:
    """目标已存在且内容不同：保留既有、计入 conflicts，不覆盖。"""
    group = tmp_path / "group"
    outputs = tmp_path / "outputs"
    name = "右侧交易员_复盘与挂单_20261225.md"
    _write(group / "右侧交易员" / "output" / name, "源版本\n")
    _write(outputs / "20261225" / name, "本仓已交付版本\n")
    _write(
        group / "右侧长期持有交易员" / "output" / "右侧长期持有_复盘与挂单_20261224.md",
        "右长 12-24\n",
    )

    result = migrate_history.archive_outputs(group, outputs)
    assert result["copied"] == 1
    assert result["conflicts"] == 1
    assert result["conflict_files"]
    # 既有文件不被覆盖
    assert (outputs / "20261225" / name).read_text(
        encoding="utf-8"
    ) == "本仓已交付版本\n"
    assert (outputs / "20261224" / "右侧长期持有_复盘与挂单_20261224.md").is_file()

    again = migrate_history.archive_outputs(group, outputs)
    assert again["copied"] == 0
    assert again["unchanged"] == 1
    assert again["conflicts"] == 1


def test_parse_right_ledger_handles_unicode_minus_and_op_notes(tmp_path: Path) -> None:
    """台账：现金影响用 Unicode 减号、操作列写「卖出（止损）」都要解析对。"""
    path = tmp_path / "右侧交易员_成交台账.md"
    _write(
        path,
        "| # | 日期 | 代码 | 名称 | 操作 | 数量 | 成交价 | 成交金额 | 佣金"
        " | 印花税 | 现金影响 | 持仓成本 | 含费单价 | 离场依据 |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
        "| 1 | 2026-12-14 | 600930 | 华电新能 | 买入 | 15,600 | 4.2500 |"
        " 66,300.00 | 19.89 | 0.00 | −66,319.89 | 66,319.89 | 4.2513 | 建仓 |\n"
        "| 2 | 2026-12-21 | 600930 | 华电新能 | 卖出（止损） | 15,600 | 4.1000 |"
        " 63,960.00 | 19.19 | 31.98 | 63,908.83 | 0.00 | 4.0967 | 破位止损 |\n",
    )
    from stockgroup.data import migrate_ledger

    parsed = migrate_ledger.parse_right_ledger(path)
    assert len(parsed) == 2
    buy, sell = parsed
    assert (buy.side, buy.op_type) == ("买入", "买入")
    assert buy.cost_total_cents == 6_631_989
    assert buy.net_proceeds_cents is None
    assert (sell.side, sell.op_type) == ("卖出", "止损")
    assert sell.net_proceeds_cents == 6_390_883
    assert sell.cost_total_cents is None
    assert (sell.fee_cents, sell.tax_cents) == (1_919, 3_198)


def test_parse_review_file_reads_detail_line(tmp_path: Path) -> None:
    """复盘：只取「今日交易记录」节的止损行，并用成交明细行互校。"""
    from datetime import date as date_cls

    from stockgroup.data import db as db_mod

    conn = db_mod.connect(tmp_path / "ledger.db")
    try:
        path = tmp_path / "右侧长期持有_复盘与挂单_20261222.md"
        review_text = (
            "# 复盘 2026-12-22\n"
            "\n"
            "## 今日交易记录\n"
            "\n"
            "| 操作类型 | 股票名称 | 买入单价（含税含手续费） | 卖出单价（含税含手续费）"
            " | 交易数量 | 盈亏金额 |\n"
            "|---|---|---|---|---|---|\n"
            "| 止损 | 工商银行(601398) | — | 8.6231 | 7,700 | +1,475.83 |\n"
            "\n"
            "**成交明细**：12-22 开盘价 8.63 × 7,700 = 66,451.00；"
            "佣金 19.94、印花税 33.23 → 净得 **66,397.83**\n"
            "\n"
            "## 明日挂单\n"
            "\n"
            "（略）\n"
        )
        _write(path, review_text)
        from stockgroup.data import migrate_ledger

        plans = migrate_ledger._parse_review_file(path, conn, "2026-12-22")
        assert len(plans) == 1
        plan = plans[0]
        assert (plan.account_id, plan.code, plan.side) == (
            "rightlong",
            "601398",
            "卖出",
        )
        assert (plan.qty, plan.price_raw_cents) == (7_700, 863)
        assert plan.net_proceeds_cents == 6_639_783
        assert (plan.fee_cents, plan.tax_cents) == (1_994, 3_323)
        assert plan.op_type == "止损"
        # 互校失败必须报错，不能静默记账
        bad = tmp_path / "bad.md"
        _write(bad, review_text.replace("7,700 = 66,451.00", "7,600 = 66,451.00"))
        with pytest.raises(ContractError):
            migrate_ledger._parse_review_file(bad, conn, "2026-12-22")
        # 日期口径：窗口上界计算用的常量仍是 12-25，别被测试改动带跑
        assert migrate_ledger.DEFAULT_DATE_TO == date_cls(2026, 12, 25)
    finally:
        conn.close()

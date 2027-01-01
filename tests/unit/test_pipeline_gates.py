"""pipeline/gates.py 行为回归：八项判定、独立跳过态、汇总结论传递。

功能：
    固化 W184 已验过的 gates 行为，重点覆盖三项任务判据：
      C-1 各分项 PASS/FAIL 的判定（含改错必须报不平、写出两侧值与差额）
      C-2 「不参与/还没算」是与 FAIL 并列的独立态（DEFERRED 不冒充 OK，也不当 FAIL）
      C-3 汇总结论（GateResult）从八项结论到 blocks_downstream / is_ok / summary 的传递

    所有夹具都是内存字典或 tmp_path 下的小文件，不读生产库、不跑全池扫描。

依据：spec.md FR-155~FR-158、cli-contracts.md 命令 9 阶段 5、
      docs/决策/拍板记录_20261205_需求待确认项.md（P-1 rightlong 两分项记 SKIP 并打印原因）。
"""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any, cast

import pytest

from stockgroup import config
from stockgroup.errors import GateFailure
from stockgroup.pipeline import gates

ALL_IDS = config.ACCOUNT_IDS


def _payload(
    *, total: int = 20_000_000, profit: int = 0, realized: int = 0, unrealized: int = 0
) -> dict[str, Any]:
    """造一份四等式自洽的交易员载荷（式④的 buys/sells 键故意不出现，按契约跳过）。

    式③ 的 pct 从 total 独立算成字符串，保证式①/③ 恒平，便于单独扰动式② 做反证。
    """
    from stockgroup.account.ledger import cumulative_return_pct

    pct = str(cumulative_return_pct(total))
    return {
        "principal_cents": config.PRINCIPAL_CENTS,
        "total_asset_cents": total,
        "cash_cents": total,
        "market_value_cents": 0,
        "profit_cum_cents": profit,
        "realized_cents": realized,
        "unrealized_cents": unrealized,
        "profit_cum_pct": pct,
        "orders": [],
        "candidates": [],
    }


def _balanced_payloads() -> dict[str, dict[str, Any]]:
    return {tid: _payload() for tid in ALL_IDS}


def _screen() -> dict[str, Any]:
    return {
        "pool": 2,
        "main": {"A": 1, "B": 1, "C": 0, "D": 0, "sum": 2},
        "east": {"A": 1, "B": 1, "C": 0, "D": 0, "sum": 2},
        "m1_mode": {"full": 1, "lite": 0},
    }


def _detail_csv(path: Path) -> Path:
    """造两行全量明细，与 _screen() 的四档/判据计数自洽。"""
    columns = [
        "code",
        "tier_main",
        "tier_east",
        "f1",
        "f2",
        "f3",
        "f4",
        "m1",
        "m2",
        "m3",
        "p1",
        "p2",
        "p3",
        "m1_known",
    ]
    rows = [
        {
            "code": "600000",
            "tier_main": "A",
            "tier_east": "A",
            "f1": "1",
            "f2": "1",
            "f3": "1",
            "f4": "1",
            "m1": "1",
            "m2": "1",
            "m3": "1",
            "p1": "1",
            "p2": "1",
            "p3": "1",
            "m1_known": "1",
        },
        {
            "code": "000001",
            "tier_main": "B",
            "tier_east": "B",
            "f1": "0",
            "f2": "0",
            "f3": "0",
            "f4": "0",
            "m1": "0",
            "m2": "0",
            "m3": "0",
            "p1": "0",
            "p2": "0",
            "p3": "0",
            "m1_known": "0",
        },
    ]
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    return path


# ---------------------------------------------------------------- C-1: 分项判定


def test_team_equations_pass_on_balanced_payloads() -> None:
    """C-1/团队四式：三账户自洽 → OK，明细写出式②参与情况与 P-1 SKIP 原因。"""
    result = gates._gate_team_equations(_balanced_payloads())

    assert result.status == gates.ITEM_OK
    assert result.ok is True
    assert "式②已校验" in result.detail
    assert gates._P1_RIGHTLONG_SKIP_NOTE in result.detail, (
        "P-1 要求打印 SKIP 原因，不许静默"
    )


def test_team_equations_reports_equation2_mismatch_with_both_sides() -> None:
    """C-1/团队四式：leftlong 浮盈 +1 分 → FAIL，并列两侧值与差额 -1（改错必报不平）。"""
    payloads = _balanced_payloads()
    # 式① 仍平（total/cash 不动），式③ 仍平（pct 按 total 算）；只破坏式②
    payloads["leftlong"]["unrealized_cents"] += 1

    result = gates._gate_team_equations(payloads)

    assert result.status == gates.ITEM_FAIL
    assert result.ok is False
    assert "leftlong：式②总盈亏=已实现+浮盈不成立" in result.detail
    assert "总盈亏=0 已实现+浮盈=1 差额=-1（单位：分）" in result.detail, result.detail


def test_team_equations_missing_unrealized_key_skips_eq2_not_fills_zero() -> None:
    """C-1/团队四式：缺 unrealized 键传 None → 式②跳过但不伪造浮盈为 0，整项仍 OK。"""
    payloads = _balanced_payloads()
    del payloads["right"]["unrealized_cents"]

    result = gates._gate_team_equations(payloads)

    assert result.status == gates.ITEM_OK
    assert "right 式②跳过（载荷缺 realized/unrealized）" in result.detail


def test_team_equations_missing_trader_is_fail() -> None:
    """C-1/团队四式：缺交易员载荷 → FAIL 且点名缺谁。"""
    payloads = _balanced_payloads()
    del payloads["leftlong"]

    result = gates._gate_team_equations(payloads)

    assert result.status == gates.ITEM_FAIL
    assert "leftlong" in result.detail


def test_tier_sum_pass_and_fail() -> None:
    """C-1/分档合计：main/east 各自 sum==pool 才 OK；不等要写出两侧与差额。"""
    assert gates._gate_tier_sum(_screen()).status == gates.ITEM_OK

    broken = _screen()
    broken["main"]["sum"] = 1
    result = gates._gate_tier_sum(broken)
    assert result.status == gates.ITEM_FAIL
    assert "main 合计 1 ≠ 可交易池 2（差 -1）" in result.detail, result.detail


def test_tier_sum_missing_pool_is_fail_not_zero() -> None:
    """C-1/分档合计：缺 pool 记 FAIL，不静默补 0 把它判平。"""
    result = gates._gate_tier_sum({"main": {"sum": 0}, "east": {"sum": 0}})
    assert result.status == gates.ITEM_FAIL
    assert "缺 pool" in result.detail


def test_funnel_reuses_shared_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """C-1/漏斗闭合：复用 report 侧 check_funnel 判据，不过则 FAIL 并带原因。"""
    from types import SimpleNamespace

    monkeypatch.setattr(gates, "scan_shape_pool", lambda *_a, **_kw: (set(), {}))
    monkeypatch.setattr(
        gates,
        "build_funnel",
        lambda *_a, **_kw: SimpleNamespace(
            qual=10, no_data=1, too_short=1, pool_out=1, no_shape=1, graded=6
        ),
    )
    monkeypatch.setattr(gates, "check_funnel", lambda *_a, **_kw: None)

    ok = gates._gate_funnel(config.ACCOUNT_IDS and "2026-12-04", cast("Any", object()))
    assert ok.status == gates.ITEM_OK
    assert "qual 10" in ok.detail

    monkeypatch.setattr(gates, "check_funnel", lambda *_a, **_kw: "漏斗差 1")
    bad = gates._gate_funnel("2026-12-04", cast("Any", object()))
    assert bad.status == gates.ITEM_FAIL
    assert "漏斗差 1" in bad.detail


def test_funnel_scan_exception_becomes_one_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C-1/漏斗闭合：全池扫描抛异常收成单项 FAIL，不让整轮 gates 崩掉。"""

    def explode(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("port down")

    monkeypatch.setattr(gates, "scan_shape_pool", explode)
    result = gates._gate_funnel("2026-12-04", cast("Any", object()))
    assert result.status == gates.ITEM_FAIL
    assert "右交全池扫描失败：port down" in result.detail


def test_ten_criteria_from_detail_csv(tmp_path: Path) -> None:
    """C-1/十判据计数：从明细独立反查四档与十项成立只数，与摘要计数一致才 OK。"""
    path = _detail_csv(tmp_path / "detail.csv")
    assert gates._gate_ten_criteria(_screen(), path).status == gates.ITEM_OK

    broken = _screen()
    broken["main"]["A"] = 2
    result = gates._gate_ten_criteria(broken, path)
    assert result.status == gates.ITEM_FAIL
    assert "main A 反查 1 ≠ 计数 2" in result.detail


def test_ten_criteria_m1_mode_mismatch_and_missing_file(tmp_path: Path) -> None:
    """C-1/十判据计数：m1_known≠full 或明细缺失都记 FAIL。

    2026-12-31 起 m1_mode 只剩 full/none 两支（无 lite），第三式校的
    是「m1_known 只数 == full」，lite 恒 0 不再计入。
    """
    path = _detail_csv(tmp_path / "detail.csv")
    screen = _screen()
    screen["m1_mode"]["full"] = 9
    result = gates._gate_ten_criteria(screen, path)
    assert result.status == gates.ITEM_FAIL
    assert "m1_known 反查 1 ≠ full 9" in result.detail

    missing = gates._gate_ten_criteria(_screen(), tmp_path / "nope.csv")
    assert missing.status == gates.ITEM_FAIL
    assert "缺全量明细" in missing.detail


def test_attachment_md5_recomputes_bytes_and_digest(tmp_path: Path) -> None:
    """C-1/附件指纹：重算附件字节数与 md5 与简报正文逐项比对。"""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = tmp_path / "attach.bin"
    target.write_bytes(b"hello pipeline\n")
    digest = hashlib.md5(target.read_bytes()).hexdigest()
    brief = out_dir / gates.BRIEF_TEMPLATE.format(compact="20261204")
    brief.write_text(
        f"| 1 | 全量明细 | `{target}` | 15 | `{digest}` |\n", encoding="utf-8"
    )

    ok = gates._gate_attachment_md5(out_dir, "20261204", True)
    assert ok.status == gates.ITEM_OK, ok.detail
    assert "1 份附件" in ok.detail

    brief.write_text(
        f"| 1 | 全量明细 | `{target}` | 15 | `{'0' * 32}` |\n", encoding="utf-8"
    )
    bad = gates._gate_attachment_md5(out_dir, "20261204", True)
    assert bad.status == gates.ITEM_FAIL
    assert "md5 不符" in bad.detail


def test_copies_md5_ok_and_incomplete(tmp_path: Path) -> None:
    """C-1/两处副本：两份镜像 md5 各自相等才 OK，副本不全记 FAIL。"""
    from stockgroup.cli.report_io import MIRROR_BRIEF, MIRROR_WECHAT

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    brief = out_dir / gates.BRIEF_TEMPLATE.format(compact="20261204")
    wechat = out_dir / gates.WECHAT_TEMPLATE.format(compact="20261204")
    brief.write_text("brief\n", encoding="utf-8")
    wechat.write_text("wechat\n", encoding="utf-8")
    (out_dir / MIRROR_BRIEF).write_text("brief\n", encoding="utf-8")
    (out_dir / MIRROR_WECHAT).write_text("wechat\n", encoding="utf-8")

    ok = gates._gate_copies_md5(out_dir, "20261204", True)
    assert ok.status == gates.ITEM_OK, ok.detail

    (out_dir / MIRROR_WECHAT).unlink()
    bad = gates._gate_copies_md5(out_dir, "20261204", True)
    assert bad.status == gates.ITEM_FAIL
    assert "微信版 副本不全" in bad.detail


def test_stop_count_and_ban_period(monkeypatch: pytest.MonkeyPatch) -> None:
    """C-1/止损计数 + 禁买期：挂单三数相等、止损代码不与候选重合才 OK。

    R-2 起三数只数 `side=卖出` 的离场单，故本用例的订单显式带卖出方向；
    其断言与原版逐字一致，只补方向键。
    """
    stop = gates.OP_TYPE_STOP_LOSS
    payloads = _balanced_payloads()
    for tid in ALL_IDS:
        payloads[tid]["orders"] = [
            {"code": "600000", "side": "卖出", "op_type": stop, "close_reason": "止损"}
        ]
        payloads[tid]["candidates"] = [{"code": "000001"}]

    assert gates._gate_stop_count(payloads).status == gates.ITEM_OK
    assert gates._gate_ban_period(payloads).status == gates.ITEM_OK

    payloads["right"]["orders"][0]["op_type"] = "买入"
    bad_count = gates._gate_stop_count(payloads)
    assert bad_count.status == gates.ITEM_FAIL
    assert "op_type 止损 2 条" in bad_count.detail, bad_count.detail

    payloads["right"]["orders"][0]["op_type"] = stop
    payloads["right"]["candidates"] = [{"code": "600000"}]
    bad_ban = gates._gate_ban_period(payloads)
    assert bad_ban.status == gates.ITEM_FAIL
    assert "right 同日止损又推荐" in bad_ban.detail


def test_stop_count_sell_side_only_when_buy_orders_mixed() -> None:
    """R-4①：orders 混入形态正确的买入单 → 整体 OK，且 OK 明细只数卖出方向。"""
    payloads = _balanced_payloads()
    payloads["rightlong"]["orders"] = [
        {
            "code": "600941",
            "side": "卖出",
            "op_type": gates.OP_TYPE_STOP_LOSS,
            "close_reason": "止损",
        },
        {"code": "600930", "side": "买入", "op_type": "买入", "close_reason": ""},
    ]
    item = gates._gate_stop_count(payloads)
    assert item.status == gates.ITEM_OK, item.detail
    assert item.detail.startswith("1 条离场挂单"), item.detail
    assert "买入挂单 1 条" in item.detail, item.detail


def test_stop_count_rejects_buy_order_with_close_reason() -> None:
    """R-4②：买入单 close_reason 非空 → FAIL，明细含「买入挂单」与代码。"""
    payloads = _balanced_payloads()
    payloads["right"]["orders"] = [
        {"code": "600930", "side": "买入", "op_type": "买入", "close_reason": "止损"}
    ]
    item = gates._gate_stop_count(payloads)
    assert item.status == gates.ITEM_FAIL
    assert "买入挂单" in item.detail, item.detail
    assert "600930" in item.detail, item.detail


def test_stop_count_rejects_unknown_side() -> None:
    """R-4③：side 为未知值 → FAIL，明细含「方向未知」，不静默忽略。"""
    payloads = _balanced_payloads()
    payloads["leftlong"]["orders"] = [
        {"code": "600000", "side": "加仓", "op_type": "止损", "close_reason": "止损"}
    ]
    item = gates._gate_stop_count(payloads)
    assert item.status == gates.ITEM_FAIL
    assert "方向未知" in item.detail, item.detail
    assert "加仓" in item.detail, item.detail


def test_stop_count_rejects_missing_side() -> None:
    """R-2：卖出单缺 side → FAIL「方向未知」，不许把无方向单当离场单放行。"""
    payloads = _balanced_payloads()
    payloads["right"]["orders"] = [
        {"code": "600000", "op_type": "止损", "close_reason": "止损"}
    ]
    item = gates._gate_stop_count(payloads)
    assert item.status == gates.ITEM_FAIL
    assert "方向未知" in item.detail, item.detail


def test_stop_count_rejects_buy_order_with_stop_op_type() -> None:
    """R-2 补：买入单 op_type 写成止损 → FAIL，明细含「买入挂单」与 op_type。"""
    payloads = _balanced_payloads()
    payloads["right"]["orders"] = [
        {
            "code": "600930",
            "side": "买入",
            "op_type": gates.OP_TYPE_STOP_LOSS,
            "close_reason": "",
        }
    ]
    item = gates._gate_stop_count(payloads)
    assert item.status == gates.ITEM_FAIL
    assert "买入挂单" in item.detail, item.detail
    assert "op_type" in item.detail, item.detail


# --------------------------------------------- C-2: 独立跳过态（DEFERRED / 阶段 SKIP）


def test_report_dependent_items_are_deferred_not_ok_not_fail(tmp_path: Path) -> None:
    """C-2：阶段 5 时点报告两项记 DEFERRED——与 FAIL 并列的独立态，不冒充 OK。"""
    item = gates._gate_attachment_md5(tmp_path / "out", "20261204", False)
    assert item.status == gates.ITEM_DEFERRED
    assert item.ok is False, "DEFERRED 不能冒充通过"
    assert item.status != gates.ITEM_FAIL, "DEFERRED 不是失败"
    assert "待报告产出后复核" in item.detail

    item2 = gates._gate_copies_md5(tmp_path / "out", "20261204", False)
    assert item2.status == gates.ITEM_DEFERRED
    assert item2.ok is False
    assert item2.status != gates.ITEM_FAIL


def test_run_gates_stage5_defers_only_report_items(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C-2/传递：include_report_items=False 时恰有报告两项 DEFERRED，其余六项真算。"""
    from types import SimpleNamespace

    monkeypatch.setattr(gates, "scan_shape_pool", lambda *_a, **_kw: (set(), {}))
    monkeypatch.setattr(
        gates,
        "build_funnel",
        lambda *_a, **_kw: SimpleNamespace(
            qual=10, no_data=1, too_short=1, pool_out=1, no_shape=1, graded=6
        ),
    )
    monkeypatch.setattr(gates, "check_funnel", lambda *_a, **_kw: None)
    detail = _detail_csv(tmp_path / "detail.csv")

    result = gates.run_gates(
        "2026-12-04",
        "20261204",
        tmp_path,
        _balanced_payloads(),
        _screen(),
        detail,
        cast("Any", object()),
        include_report_items=False,
    )

    assert tuple(item.name for item in result.items) == gates.GATE_NAMES
    deferred = {
        item.name for item in result.items if item.status == gates.ITEM_DEFERRED
    }
    assert deferred == set(gates.REPORT_DEPENDENT_GATES), deferred
    assert result.failed == ()
    assert result.blocks_downstream is False, "DEFERRED 不该挡下游"
    assert result.is_ok is False, "有 DEFERRED 时不能算全过"


# ------------------------------------------------------------- C-3: 汇总结论传递


def test_gate_result_aggregation_three_states() -> None:
    """C-3/汇总结论：全 OK / 一项 FAIL / 含 DEFERRED 三种组合的传递口径。"""
    all_ok = gates.GateResult(
        items=tuple(
            gates.GateItem(name=name, status=gates.ITEM_OK, detail="ok")
            for name in gates.GATE_NAMES
        )
    )
    assert all_ok.is_ok is True
    assert all_ok.failed == ()
    assert all_ok.blocks_downstream is False
    assert all_ok.summary_line() == "8 项全过"

    items = list(all_ok.items)
    items[2] = gates.GateItem(
        name=gates.GATE_FUNNEL, status=gates.ITEM_FAIL, detail="漏斗不平"
    )
    with_fail = gates.GateResult(items=tuple(items))
    assert with_fail.is_ok is False
    assert tuple(item.name for item in with_fail.failed) == (gates.GATE_FUNNEL,)
    assert with_fail.blocks_downstream is True
    assert "1 项不成立：漏斗闭合" == with_fail.summary_line()

    items[2] = gates.GateItem(
        name=gates.GATE_FUNNEL, status=gates.ITEM_DEFERRED, detail="未算"
    )
    with_deferred = gates.GateResult(items=tuple(items))
    assert with_deferred.is_ok is False
    assert with_deferred.failed == ()
    assert with_deferred.blocks_downstream is False
    assert "待报告阶段复核" in with_deferred.summary_line()


def test_run_gates_propagates_a_single_item_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C-3/传递：八项中一项 FAIL 时 run_gates 整体 blocks_downstream=True 且 failed 点名该项。"""
    from types import SimpleNamespace

    monkeypatch.setattr(gates, "scan_shape_pool", lambda *_a, **_kw: (set(), {}))
    monkeypatch.setattr(
        gates,
        "build_funnel",
        lambda *_a, **_kw: SimpleNamespace(
            qual=10, no_data=1, too_short=1, pool_out=1, no_shape=1, graded=6
        ),
    )
    monkeypatch.setattr(gates, "check_funnel", lambda *_a, **_kw: "漏斗差 1")
    detail = _detail_csv(tmp_path / "detail.csv")
    # include_report_items=True 会真算「附件指纹/两处副本」，先把这两项喂成 OK，
    # 否则它们会因缺产物一起 FAIL，掩盖「单项失败传递」这一条判据。
    from stockgroup.cli.report_io import MIRROR_BRIEF, MIRROR_WECHAT

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = tmp_path / "attach.bin"
    target.write_bytes(b"seed\n")
    digest = hashlib.md5(target.read_bytes()).hexdigest()
    brief = out_dir / gates.BRIEF_TEMPLATE.format(compact="20261204")
    wechat = out_dir / gates.WECHAT_TEMPLATE.format(compact="20261204")
    brief.write_text(
        f"| 1 | 全量明细 | `{target}` | 5 | `{digest}` |\n", encoding="utf-8"
    )
    wechat.write_text("wechat\n", encoding="utf-8")
    (out_dir / MIRROR_BRIEF).write_text(
        brief.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (out_dir / MIRROR_WECHAT).write_text("wechat\n", encoding="utf-8")

    result = gates.run_gates(
        "2026-12-04",
        "20261204",
        out_dir,
        _balanced_payloads(),
        _screen(),
        detail,
        cast("Any", object()),
        include_report_items=True,
    )

    assert tuple(item.name for item in result.failed) == (gates.GATE_FUNNEL,)
    assert result.blocks_downstream is True
    assert result.is_ok is False
    assert "漏斗闭合" in result.summary_line()


def test_gate_item_rejects_unknown_name_and_status() -> None:
    """C-1/防御：伪造项名或状态直接 ValueError，不让拼写错误静默变绿。"""
    with pytest.raises(ValueError, match="未知门禁项"):
        gates._item("不存在的项", gates.ITEM_OK, "x")
    with pytest.raises(ValueError, match="未知门禁状态"):
        gates._item(gates.GATE_FUNNEL, "PASS", "x")


def test_check_equations_still_raises_gate_failure_on_mismatch() -> None:
    """C-1/底层契约：check_equations 遇式② 不平抛 GateFailure 且消息带差额（反证夹具有效）。"""
    from stockgroup.account.ledger import check_equations

    payload = _payload(unrealized=1)
    with pytest.raises(GateFailure, match="式②总盈亏=已实现\\+浮盈不成立") as exc:
        check_equations(payload)
    assert "差额=-1（单位：分）" in str(exc.value)

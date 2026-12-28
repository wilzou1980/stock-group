"""W264 两处缺陷修复的回归用例：moneyflow 回放不自引用、仓位按百分点渲染。

功能：
    ① `moneyflow_a` 的缓存回放候选只认**严格早于目标日**的文件：同日重跑不得
       命中当天自己写出的 `moneyflow_<目标日>.csv`；只有当天一份时六列留空并
       在 gap 写「缓存目录也没有可用回放文件」。
    ② `AccountSummary.position_ratio` / `TeamSummary.position_ratio` 返回百分点
       （满仓 100.0000、半仓 50.0000、零仓 0.0000），简报里印成 31.4469% 而不是
       0.3145%。

为什么不用 pytest 的 `tmp_path`：本机 basetemp 落在系统临时区，被沙箱 ACL 拒绝
    （`PermissionError: [WinError 5]`），故自建 `data/tmp/test_w264/<uuid12>/`
    并在用例结束后删除；不写真实 `data/hub`、`data/outputs`、`data/collect`。

依据：`docs/开发/差异根因_20261228_本仓vs股票投资组.md` §一 1.1 与 §二；
      `stockgroup/data/hubbuild/sources/moneyflow_a.py`；
      `stockgroup/report/model.py`、`stockgroup/report/brief.py`。
副作用：仅在仓库 `data/tmp/` 下建、删一次性夹具目录；monkeypatch 只作用于进程内。
"""

from __future__ import annotations

import csv
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from stockgroup.data import contracts
from stockgroup.data.hubbuild.sources import moneyflow_a
from stockgroup.report.brief import render_brief
from stockgroup.report.model import (
    AccountSummary,
    Attachment,
    DataMeta,
    FunnelStat,
    ReportModel,
    ScreenSummary,
    TeamSummary,
    TierCounts,
)

# 项目根目录：本文件位于 tests/unit 之下
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时夹具根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_w264"

# 回放用例的目标日：与回放夹具写出的缓存日期对比
DAY: date = date(2026, 12, 28)

# 回放候选的异源期望值：同日重跑若命中当天文件会取到 SAME_DAY_VALUE
SAME_DAY_MARK: str = "SAME_DAY_SELF_REFERENCE"
EARLIER_MARK: str = "EARLIER_20261223"


@pytest.fixture
def case_dir() -> Iterator[Path]:
    """给每个用例一个独立的空目录，用例结束即删。

    功能：替代 `tmp_path`（原因见模块 docstring），目录名带 uuid 后缀避免并发撞车。

    参数：无。

    返回：新建的空目录路径。

    异常：OSError（目录不可创建时暴露，不吞）。

    副作用：创建并最终删除 `CASE_ROOT/<uuid>`。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_csv(
    path: Path,
    header: tuple[str, ...] | list[str],
    rows: list[tuple[str, ...]],
) -> None:
    """按 LF + UTF-8 写测试夹具 CSV。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(list(header))
        for row in rows:
            writer.writerow(list(row))


def _write_moneyflow_fixture(case_dir: Path) -> tuple[Path, Path]:
    """写 universe/quotes_latest，返回 (src, hub)。"""
    src = case_dir / "collect"
    hub = case_dir / "hub"
    _write_csv(
        src / "universe.csv",
        contracts.UNIVERSE_COLUMNS,
        [
            ("000001", "平安银行", "SZ", "主板", "0"),
            ("600519", "贵州茅台", "SH", "主板", "0"),
        ],
    )
    _write_csv(
        src / "quotes_latest.csv",
        contracts.QUOTES_LATEST_COLUMNS,
        [
            ("000001", "平安银行", "11", "11", "11", "11", "11", "100", "0"),
            ("600519", "贵州茅台", "1600", "1600", "1600", "1600", "1600", "100", "0"),
        ],
    )
    return src, hub


def _write_replay_csv(hub: Path, stamp: str, rows: list[dict[str, str]]) -> Path:
    """按 MONEYFLOW_OUT_COLUMNS 写一份带日期的回放缓存 CSV。"""
    header = list(moneyflow_a.MONEYFLOW_OUT_COLUMNS)
    table = [tuple(row.get(col, "") for col in header) for row in rows]
    path = (
        hub
        / moneyflow_a.MONEYFLOW_SUBDIR
        / f"{moneyflow_a.MONEYFLOW_PREFIX}_{stamp}.csv"
    )
    _write_csv(path, header, table)
    return path


def _stub_moneyflow_network(monkeypatch: pytest.MonkeyPatch, hub: Path) -> None:
    """替身掉全部网络取数并把回放候选目录钉到沙箱 hub。"""
    monkeypatch.setattr(
        moneyflow_a,
        "_replay_dirs",
        lambda hub_root: [hub / moneyflow_a.MONEYFLOW_SUBDIR],
    )
    monkeypatch.setattr(moneyflow_a, "fetch_tx_rank", dict)
    monkeypatch.setattr(
        moneyflow_a,
        "probe_source",
        lambda codes, fetcher, label: (False, 20, ""),
    )
    monkeypatch.setattr(
        moneyflow_a,
        "fetch_many",
        lambda codes, fetcher, **kwargs: ({}, [], len(codes), 0),
    )
    monkeypatch.setattr(moneyflow_a, "fetch_wind_flow", lambda codes: ({}, []))
    monkeypatch.setattr(moneyflow_a, "window_columns", lambda flow, amounts: {})


def test_moneyflow_same_day_rerun_does_not_replay_itself(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同日重跑不得命中当天自己写出的缓存，必须回放到严格更早的一份。

    功能：反证方式——当天文件六列写有 SAME_DAY_MARK、12-23 文件写 EARLIER_MARK，
        若候选仍允许 `<=` 会取到 SAME_DAY_MARK 与来源日期 20261228。
    """
    src, hub = _write_moneyflow_fixture(case_dir)
    same_day = _write_replay_csv(
        hub, "20261228", [{"code": "000001", "main_net_20d": SAME_DAY_MARK}]
    )
    earlier = _write_replay_csv(
        hub, "20261223", [{"code": "000001", "main_net_20d": EARLIER_MARK}]
    )
    _stub_moneyflow_network(monkeypatch, hub)
    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_source_date"] == "20261223"
    assert str(checks["fallback_file"]).endswith(earlier.name)
    assert str(checks["fallback_file"]) != str(same_day)
    by_code = {row["code"]: row for row in rows}
    assert by_code["000001"]["main_net_20d"] == EARLIER_MARK
    assert SAME_DAY_MARK not in {row["main_net_20d"] for row in rows}
    assert any("改回放 2026-12-23" in gap["error"] for gap in gaps), gaps


def test_moneyflow_same_day_only_cache_leaves_six_columns_blank(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只有当天一份缓存时视同没有更早缓存：六列留空且 gap 写无可用回放文件。"""
    src, hub = _write_moneyflow_fixture(case_dir)
    _write_replay_csv(
        hub, "20261228", [{"code": "000001", "main_net_20d": SAME_DAY_MARK}]
    )
    _stub_moneyflow_network(monkeypatch, hub)
    rows, checks, gaps = moneyflow_a.load_moneyflow(src, DAY, hub)
    assert checks["fallback_used"] is False
    assert checks["fallback_source_date"] == ""
    assert checks["fallback_file"] == ""
    assert all(row[col] == "" for row in rows for col in moneyflow_a.REPLAY_SIX_COLUMNS)
    texts = [gap["error"] for gap in gaps]
    assert any(
        "缓存目录也没有可用回放文件" in text and "未启用回放" in text for text in texts
    ), texts
    assert all("改回放" not in text for text in texts), texts


def test_replay_candidates_excludes_target_day_and_later(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_replay_candidates` 只返回严格早于目标日的文件（当天、次日都不进候选）。"""
    _src, hub = _write_moneyflow_fixture(case_dir)
    earlier = _write_replay_csv(
        hub, "20261223", [{"code": "000001", "main_net_20d": "1"}]
    )
    _write_replay_csv(hub, "20261228", [{"code": "000001", "main_net_20d": "2"}])
    _write_replay_csv(hub, "20261229", [{"code": "000001", "main_net_20d": "3"}])
    monkeypatch.setattr(
        moneyflow_a,
        "_replay_dirs",
        lambda hub_root: [hub / moneyflow_a.MONEYFLOW_SUBDIR],
    )
    assert moneyflow_a._replay_candidates(hub, DAY) == [earlier]


def _account(
    trader_id: str,
    trader_name: str,
    market_value_cents: int,
    total_asset_cents: int = 20000000,
) -> AccountSummary:
    """构造一个仓位可调的最小合法账户摘要。"""
    return AccountSummary(
        trader_id=trader_id,
        trader_name=trader_name,
        total_asset_cents=total_asset_cents,
        principal_cents=20000000,
        profit_cum_cents=0,
        profit_cum_pct=Decimal(0),
        profit_day_cents=0,
        profit_day_pct=Decimal(0),
        cash_cents=total_asset_cents - market_value_cents,
        market_value_cents=market_value_cents,
        prev_total_cents=total_asset_cents,
        holdings=(),
        orders=(),
        monitors=(),
        trades=(),
        candidate_count=0,
    )


def test_position_ratio_is_percentage_points_full_half_zero() -> None:
    """满仓 100.0000 / 半仓 50.0000 / 零仓 0.0000（账户与团队同口径）。"""
    full = _account("rightlong", "甲", market_value_cents=20000000)
    half = _account("leftlong", "乙", market_value_cents=10000000)
    zero = _account("right", "丙", market_value_cents=0)
    assert full.position_ratio == Decimal("100.0000")
    assert half.position_ratio == Decimal("50.0000")
    assert zero.position_ratio == Decimal("0.0000")
    team = TeamSummary(
        total_asset_cents=60000000,
        cash_cents=30000000,
        market_value_cents=30000000,
        profit_cum_cents=0,
        profit_cum_pct=Decimal(0),
        profit_day_cents=0,
        profit_day_pct=Decimal(0),
        prev_total_cents=60000000,
        principal_cents=60000000,
        holding_count=0,
    )
    assert team.position_ratio == Decimal("50.0000")


def test_position_ratio_keeps_four_decimal_percentage_precision() -> None:
    """百分点直接量化：63750 元 / 202722.41 元 = 31.4469%（不是 31.4500%）。"""
    account = _account(
        "rightlong", "甲", market_value_cents=6375000, total_asset_cents=20272241
    )
    assert account.position_ratio == Decimal("31.4469")


def _model(accounts: tuple[AccountSummary, ...], team: TeamSummary) -> ReportModel:
    """构造一份最小合法报告模型（三个账户、附件非空）。"""
    zero_tier = TierCounts(tier_a=0, tier_b=0, tier_c=0, tier_d=0, pool=0)
    return ReportModel(
        as_of="2026-12-28",
        as_of_compact="20261228",
        weekday_text="周一",
        accounts=accounts,
        team=team,
        screen=ScreenSummary(
            main=zero_tier,
            east=zero_tier,
            m1_mode_full=0,
            m1_mode_lite=0,
            m1_mode_none=0,
            board_other=0,
        ),
        funnel=FunnelStat(
            total=0,
            qual=0,
            no_data=0,
            too_short=0,
            pool_out=0,
            no_shape=0,
            graded=0,
            no_break=0,
        ),
        calibers=(),
        data_meta=DataMeta(
            last_day="2026-12-28", stocks=0, fail=0, mismatch=0, gaps_count=0
        ),
        generated_at="2026-12-28 20:30:00",
        detail_csv_path="全量明细_20261228.csv",
        attachments=(
            Attachment(name="筛选报告", path="x.csv", byte_count=1, md5="0" * 32),
        ),
        self_check={"balance": "OK", "funnel": "OK", "copies_md5": "OK"},
        skip_flag=None,
        mail_note="",
    )


def test_brief_renders_position_as_percentage_points() -> None:
    """简报印成百分点：100.0000% / 50.0000% / 0.0000%，团队 50.0000%。"""
    accounts = (
        _account("rightlong", "右侧长期持有交易员", market_value_cents=20000000),
        _account("leftlong", "左侧长期持有交易员", market_value_cents=10000000),
        _account("right", "右侧交易员", market_value_cents=0),
    )
    team = TeamSummary(
        total_asset_cents=60000000,
        cash_cents=30000000,
        market_value_cents=30000000,
        profit_cum_cents=0,
        profit_cum_pct=Decimal(0),
        profit_day_cents=0,
        profit_day_pct=Decimal(0),
        prev_total_cents=60000000,
        principal_cents=60000000,
        holding_count=0,
    )
    text = render_brief(_model(accounts, team))
    assert "仓位 **50.0000%**" in text
    assert "仓位 100.0000%｜" in text
    assert "仓位 50.0000%｜" in text
    assert "仓位 0.0000%｜" in text
    assert "| 仓位 | 100.0000% | 50.0000% | 0.0000% | **50.0000%** |" in text
    assert "仓位 0.5000%" not in text, "不得再出现把比值当百分点的小 100 倍写法"

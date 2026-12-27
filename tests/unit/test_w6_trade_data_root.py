"""W6：行情层根目录按 `ingest` 开关裁决（`config.trade_data_root()`）的回归。

功能：
    钉住 W6 的五处消费点与一条探针约束，全部走真实 `switches.json` 解析：
    ① `config.trade_data_root()`：`ingest=program` 返回本仓 `COLLECT_OUT_DIR`，
       `legacy` 返回只读 `TRADE_DATA_DIR`；不改 `TRADE_DATA_DIR` 常量本身。
    ② `report_run._data_meta()` 与 `ui/sources.read_trade_data_meta()` 在
       program 下读 `COLLECT_OUT_DIR/meta.json`，legacy 下读
       `TRADE_DATA_DIR/meta.json`（两个目录各放一份取值不同的 meta 以区分）。
    ③ `k1._src_path()` 缺省源与 `k1_ingest.source_is_default()` 都按
       `trade_data_root()` 裁决；`--src` 显式给出时仍以入参为准。
    ④ `parser` 的 `--src` 帮助文字已改为「缺省取行情层根目录」，不再写死
       `config.TRADE_DATA_DIR`。
    ⑤ `k1_ingest.probe_ingest()` 探测期间把 `config.TRADE_DATA_DIR` 临时切到
       `trade_data_root()`，结束后还原（替身隔离，不写真实库与真实源）。

参数：无（夹具见下）。
返回：无（pytest 收集）。
异常：断言失败抛 AssertionError。
副作用：在仓库 `data/tmp/test_w6_trade_data_root/<uuid>/` 下建临时目录，用例
        结束只删自建目录；不碰真实 `data/collect`、`data/stockgroup.db` 与 BOT。
"""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from stockgroup import config
from stockgroup.cli import k1, k1_ingest, parser, report_run
from stockgroup.ui import sources as ui_sources

# 用例自建临时目录根：用仓库 `data/tmp/` 避开系统临时区 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_w6_trade_data_root"
)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """建本用例专属临时目录，结束即删。

    功能：
        每个用例一个 `uuid` 子目录，避免并发用例互删对方的临时文件。

    参数：无。

    返回：
        临时目录路径（已建好）。

    异常：无。
    副作用：建目录；用例结束删该目录。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_switches(target: Path, *, ingest_value: str) -> Path:
    """写一份最小合法 `switches.json`，只显式给 `ingest` 键。

    功能：
        `default` 取 `legacy`，`modules` 只放 `ingest`；其余键按 `default`
        兜底，走真实 `_load_switch_config()` 与 `source_of()` 校验。

    参数：
        target: 临时文件路径。
        ingest_value: `ingest` 键取值，`program` 或 `legacy`。

    返回：
        写入的文件路径。

    异常：无（写入失败由 OSError 直接暴露）。
    副作用：写一个临时 JSON 文件。
    """
    payload = {"default": "legacy", "modules": {"ingest": ingest_value}}
    target.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
    return target


def _write_meta(directory: Path, *, stocks: int, last_day: str) -> None:
    """在指定目录写一份 `meta.json`（字段形状同真实采集产物）。

    功能：
        两份目录写不同 `stocks` / `last_day`，才能凭读到的值区分读了哪一份。

    参数：
        directory: 目标目录。
        stocks: 股票只数。
        last_day: 最新交易日。

    返回：无。
    异常：无。
    副作用：写 `directory/meta.json`。
    """
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"stocks": stocks, "last_day": last_day, "fail": 0}
    (directory / "meta.json").write_text(
        json.dumps(payload), encoding="utf-8", newline="\n"
    )


def test_trade_data_root_follows_ingest_switch(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """program 返回 COLLECT_OUT_DIR，legacy 返回 TRADE_DATA_DIR，不回落。"""
    collect = case_dir / "collect"
    trade = case_dir / "trade"
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", trade)
    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw.json", ingest_value="program"),
    )
    assert config.trade_data_root() == collect
    assert config.TRADE_DATA_DIR == trade, "TRADE_DATA_DIR 常量本身不得被改写"

    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw2.json", ingest_value="legacy"),
    )
    assert config.trade_data_root() == trade
    assert config.trade_data_root() != collect


def test_data_meta_reads_collect_in_program_and_trade_in_legacy(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_data_meta()` 按开关读对应目录的 meta；两份取值不同以便区分。"""
    collect = case_dir / "collect"
    trade = case_dir / "trade"
    _write_meta(collect, stocks=100, last_day="2026-12-25")
    _write_meta(trade, stocks=999, last_day="2026-12-18")
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", trade)
    # gaps 走 hub_root()，指到空临时目录避免读到真实派生层
    monkeypatch.setattr(config, "DATA_HUB_BUILT_DIR", case_dir / "hub")
    monkeypatch.setattr(config, "DATA_HUB_DIR", case_dir / "hub_legacy")
    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw.json", ingest_value="program"),
    )

    meta = report_run._data_meta("20261225")
    assert (meta.stocks, meta.last_day) == (100, "2026-12-25"), (
        "program 须读 COLLECT_OUT_DIR 的 meta"
    )

    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw2.json", ingest_value="legacy"),
    )
    legacy_meta = report_run._data_meta("20261225")
    assert (legacy_meta.stocks, legacy_meta.last_day) == (999, "2026-12-18"), (
        "legacy 须回落 TRADE_DATA_DIR"
    )


def test_ui_trade_meta_reads_collect_in_program_and_trade_in_legacy(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`read_trade_data_meta()` 与 `_data_meta()` 同口径切换根目录。"""
    collect = case_dir / "collect"
    trade = case_dir / "trade"
    _write_meta(collect, stocks=200, last_day="2026-12-25")
    _write_meta(trade, stocks=888, last_day="2026-12-17")
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", trade)
    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw.json", ingest_value="program"),
    )

    result = ui_sources.read_trade_data_meta()
    assert result["ok"] is True
    assert result["meta"]["stocks"] == 200, f"program 须读 COLLECT_OUT_DIR：{result}"
    assert result["meta"]["last_day"] == "2026-12-25"

    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw2.json", ingest_value="legacy"),
    )
    legacy_result = ui_sources.read_trade_data_meta()
    assert legacy_result["ok"] is True
    assert legacy_result["meta"]["stocks"] == 888, (
        f"legacy 须回落 TRADE_DATA_DIR：{legacy_result}"
    )


def test_k1_src_default_and_source_is_default_follow_switch(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """k1 缺省源与 `source_is_default()` 按 `trade_data_root()` 裁决。"""
    collect = case_dir / "collect"
    trade = case_dir / "trade"
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", trade)
    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw.json", ingest_value="program"),
    )
    args = cast("Any", SimpleNamespace(src=None))

    assert k1._src_path(args) == collect, "program 下 k1 缺省源须为本仓 collect"
    assert k1_ingest.source_is_default(collect) is True
    assert k1_ingest.source_is_default(trade) is False
    assert (
        k1._src_path(cast("Any", SimpleNamespace(src=str(case_dir / "custom"))))
        == case_dir / "custom"
    )

    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw2.json", ingest_value="legacy"),
    )
    assert k1._src_path(args) == trade, "legacy 下 k1 缺省源须回落 TRADE_DATA_DIR"
    assert k1_ingest.source_is_default(trade) is True
    assert k1_ingest.source_is_default(collect) is False


def test_parser_src_help_mentions_trade_data_root() -> None:
    """`--src` 帮助文字不再写死 config.TRADE_DATA_DIR，改为说明按开关取根。"""
    top = parser.build_parser()
    subparsers_action = next(
        action
        for action in top._actions
        if action.dest == "command" and getattr(action, "choices", None)
    )
    k1_parser = cast("Any", subparsers_action).choices["k1"]
    help_text = next(
        action.help for action in k1_parser._actions if action.dest == "src"
    )
    assert help_text is not None
    assert "缺省 config.TRADE_DATA_DIR" not in help_text
    assert "缺省取行情层根目录" in help_text, f"帮助须说明缺省按开关取根：{help_text!r}"
    assert "program=data/collect" in help_text
    assert "legacy=config.TRADE_DATA_DIR" in help_text


def test_probe_ingest_uses_trade_data_root_and_restores(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`probe_ingest()` 灌库期间临时切到缺省源，结束还原 `TRADE_DATA_DIR`。"""
    from stockgroup.data import db, store

    collect = case_dir / "collect"
    trade = case_dir / "trade"
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", trade)
    monkeypatch.setattr(config, "PROJECT_ROOT", case_dir / "proj")
    monkeypatch.setattr(
        config,
        "SWITCHES_FILE",
        _write_switches(case_dir / "sw.json", ingest_value="program"),
    )

    seen_roots: list[Path] = []

    def _fake_connect(_path: Any) -> Any:
        return SimpleNamespace(close=lambda: None)

    def _fake_ingest_all(_conn: Any) -> None:
        seen_roots.append(config.TRADE_DATA_DIR)

    monkeypatch.setattr(db, "connect", _fake_connect)
    monkeypatch.setattr(db, "apply_migrations", lambda _conn: None)
    monkeypatch.setattr(store, "ingest_all", _fake_ingest_all)
    monkeypatch.setattr(k1_ingest, "count_rows_and_dups", lambda _path: (3, 0))
    monkeypatch.setattr(k1_ingest, "db_size_mb", lambda _path: 0.1)

    probe = k1_ingest.probe_ingest()
    assert seen_roots == [collect, collect], f"探测须读缺省源 collect：{seen_roots}"
    assert config.TRADE_DATA_DIR == trade, "探测结束必须还原 TRADE_DATA_DIR"
    assert probe.first_rows == probe.second_rows == 3

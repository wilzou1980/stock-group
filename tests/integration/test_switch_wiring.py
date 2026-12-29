"""G-03 九键开关接线验收测试（契约 cli-contracts.md §14.11 A-01~A-27）。

功能：
    逐条覆盖 27 条开关接线断言：每键 program / legacy 两侧行为、缺数据不回落、
    组合约束（run=legacy 一票否决、ledger=legacy 预览等价、report=legacy 跳过、
    trader=legacy 产物不得进程序执行链）与 switches 出口不被接线改变。

纪律：
    全部在 `tmp_path` 沙箱 + `monkeypatch` 改 `config` 路径常量，不写真实
    `data/outputs/`、`data/collect/` 或只读区 `D:\\AI文档\\BOT`。
    非 0 的 `--json` 断言同时检查 R-1 四字段失败 JSON 与 stderr 0 字节。

依据：specs/001-stockgroup-pipeline/contracts/cli-contracts.md §14.11~§14.13。
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import shutil
import sqlite3
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _tap(bucket: list[Any], item: Any, value: Any) -> Any:
    """先往 `bucket` 记一笔，再把 `value` 原样返回。

    功能：替代 `(bucket.append(x), value)[1]` 与 `bucket.append(x) or v` 的写法，
        求值顺序与返回值保持不变。
    参数：
        bucket: 记录用的列表。
        item: 要记录的元素。
        value: 原样返回的值。
    返回：`value`。
    异常：无。
    副作用：向 `bucket` 追加一个元素。
    """
    bucket.append(item)
    return value


def _stage_stub(
    bucket: list[str], call_name: str, progress: Any, name: str, outcome: Any
) -> bool:
    """阶段桩：记一笔调用名，写进度与消息，返回 True。

    功能：供 `run` 全流程用例替换各阶段函数，行为与原内联匿名函数一致。
    参数：
        bucket: 记录阶段调用名的列表。
        call_name: 本次调用的阶段名（记入 bucket）。
        progress: 进度对象。
        name: 阶段键名。
        outcome: 结果对象。
    返回：True（桩恒成功）。
    异常：无。
    副作用：写 `bucket`、`progress` 与 `outcome.messages`。
    """
    bucket.append(call_name)
    progress.begin(name, "桩")
    progress.end(name, "OK", f"桩：{name} 完成")
    outcome.messages[name] = f"桩：{name} 完成"
    return True


from stockgroup import config
from stockgroup.cli import commands, report_run, trader_run
from stockgroup.cli import main as cli_main
from stockgroup.data import check, fetch, store
from stockgroup.data import db as data_db
from stockgroup.data.fetch_io import CollectStat
from stockgroup.data.store import IngestStat
from stockgroup.pipeline import runner
from stockgroup.pipeline.progress import (
    PROGRESS_FILE_NAME,
    STAGE_CHECK,
    STAGE_COLLECT,
    STAGE_GATES,
    STAGE_HUBBUILD,
    STAGE_INGEST_HUB,
    STAGE_NAMES,
    STAGE_REPORT,
    STAGE_SCREEN,
    STAGE_TRADERS,
    RunProgress,
)
from stockgroup.report.model_build import build_account

# 项目根与测试夹具目录
PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SEED_SQL = FIXTURES / "seed_20261204.sql"
# N-1 映射定稿用的只读样本目录（契约 §14.13，样本 20261211）
LEGACY_SAMPLE = PROJECT_ROOT / "docs" / "需求" / "legacy样本" / "20261211"

# 跑批日：与种子库交易日一致
AS_OF = date(2026, 12, 4)
AS_OF_TEXT = "2026-12-04"
AS_OF_COMPACT = "20261204"
# legacy 样本日：与 W256 样本一致
SAMPLE_DATE = date(2026, 12, 11)
SAMPLE_TEXT = "2026-12-11"
SAMPLE_COMPACT = "20261211"


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """建立全隔离的目录与 config 路径补丁。

    功能：
        把 config 中所有会落盘的目录与开关文件改到 tmp_path 下，保证测试绝不
        触碰真实 data/ 与只读区。
    """
    paths = SimpleNamespace(
        root=tmp_path,
        outputs=tmp_path / "outputs",
        collect=tmp_path / "collect",
        hub=tmp_path / "data_hub",
        built_hub=tmp_path / "built_hub",
        trade=tmp_path / "trade_data",
        bot=tmp_path / "bot",
        tmp=tmp_path / "tmp",
        switches=tmp_path / "switches.json",
        db=tmp_path / "stockgroup.db",
    )
    for directory in (
        paths.outputs,
        paths.collect,
        paths.hub,
        paths.built_hub,
        paths.trade,
        paths.bot,
        paths.tmp,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    # K 线三级子目录是源目录的固定结构（_source_root 会校验），两个源都建齐
    for root in (paths.collect, paths.trade):
        for kind in ("daily", "etf", "index"):
            (root / kind).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "OUTPUTS_DIR", paths.outputs)
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", paths.collect)
    monkeypatch.setattr(config, "DATA_HUB_DIR", paths.hub)
    monkeypatch.setattr(config, "DATA_HUB_BUILT_DIR", paths.built_hub)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", paths.trade)
    monkeypatch.setattr(config, "BOT_ROOT", paths.bot)
    monkeypatch.setattr(config, "BOT_READONLY_ROOT", paths.bot)
    monkeypatch.setattr(config, "TMP_DIR", paths.tmp)
    monkeypatch.setattr(config, "SWITCHES_FILE", paths.switches)
    monkeypatch.setattr(config, "DB_PATH", paths.db)
    return paths


def _write_switches(sandbox: SimpleNamespace, **overrides: str) -> None:
    """把 switches.json 写到沙箱路径。

    功能：
        `default` 与九键缺省全 `program`，`overrides` 覆盖指定键。
    """
    modules = {name: "program" for name in config.SWITCH_MODULES}
    modules.update(overrides)
    payload = {"default": "program", "modules": modules}
    sandbox.switches.write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def _seed_db(sandbox: SimpleNamespace) -> Path:
    """在沙箱里建库、初始化三账户并灌入 20261204 种子数据。

    功能：
        建库先跑迁移，再 `account init` 插三账户，最后执行种子 SQL。
    """
    db_path = sandbox.db
    conn = data_db.connect(db_path)
    data_db.apply_migrations(conn)
    conn.close()
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli_main(["account", "init", AS_OF_TEXT, "--db", str(db_path)]) == 0
    conn = data_db.connect(db_path)
    conn.executescript(SEED_SQL.read_text(encoding="utf-8"))
    conn.commit()
    conn.close()
    return db_path


def _table_counts(db_path: Path, trader_id: str) -> tuple[list[int], int]:
    """取四表行数与账户现金，用于零写入断言。"""
    conn = sqlite3.connect(db_path)
    try:
        counts = [
            conn.execute(
                "SELECT COUNT(*) FROM trade WHERE account_id = ?", (trader_id,)
            ).fetchone()[0],
            conn.execute(
                "SELECT COUNT(*) FROM holding WHERE account_id = ?", (trader_id,)
            ).fetchone()[0],
            conn.execute(
                "SELECT COUNT(*) FROM ratchet WHERE account_id = ?", (trader_id,)
            ).fetchone()[0],
            conn.execute(
                "SELECT COUNT(*) FROM stopcount WHERE account_id = ?", (trader_id,)
            ).fetchone()[0],
        ]
        cash = conn.execute(
            "SELECT cash_cents FROM account WHERE id = ?", (trader_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    return counts, cash


def _json_line(stdout: str) -> dict[str, Any]:
    """把 stdout 解析为单行 JSON 对象并校验只有一行。"""
    lines = [line for line in stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"stdout 应只有一行 JSON，实际 {len(lines)} 行：{stdout!r}"
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _assert_failure_json(
    payload: dict[str, Any], exit_code: int, code: str, message_contains: str
) -> None:
    """断言非 0 的 --json 四字段失败形态（R-1）。"""
    assert payload["ok"] is False
    assert payload["code"] == code
    assert payload["exit_code"] == exit_code
    assert message_contains in str(payload["message"])


def _stage_function_name(stage_name: str) -> str:
    """阶段中文名到 runner 内部函数名的映射。"""
    mapping = {
        STAGE_COLLECT: "_stage_collect",
        STAGE_HUBBUILD: "_stage_hubbuild",
        STAGE_INGEST_HUB: "_stage_ingest_hub",
        STAGE_CHECK: "_stage_check",
        STAGE_SCREEN: "_stage_screen",
        STAGE_TRADERS: "_stage_traders",
        STAGE_GATES: "_stage_gates",
        STAGE_REPORT: "_stage_report",
    }
    return mapping[stage_name]


# ---------------------------- collect 键（A-01~A-03） ----------------------------


def test_a01_collect_program(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-01：collect=program 时调 fetch.collect_all 1 次，out_dir==COLLECT_OUT_DIR，退 0。"""
    _write_switches(sandbox)
    _seed_db(sandbox)
    recorded: list[Path] = []

    def _fake_collect_all(out_dir: Path, workers: int = 16) -> CollectStat:
        recorded.append(out_dir)
        return CollectStat(
            stocks=2,
            etf=1,
            index=1,
            fail=0,
            files=4,
            first_day=AS_OF_TEXT,
            last_day=AS_OF_TEXT,
        )

    monkeypatch.setattr(fetch, "collect_all", _fake_collect_all)
    monkeypatch.setattr(
        store,
        "ingest_since",
        lambda conn, since, rebuild_from=None: IngestStat(files=4, rows=10),
    )
    code = cli_main(["collect", AS_OF_TEXT, "--db", str(sandbox.db), "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0, payload
    assert payload["ok"] is True
    assert recorded == [sandbox.collect]


def test_a02_collect_legacy_no_new_files_and_no_source_switch(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-02：collect=legacy 不抓数、COLLECT_OUT_DIR 无新增、灌库期间源目录不变，退 0。"""
    _write_switches(sandbox, collect="legacy")
    _seed_db(sandbox)
    collect_calls: list[int] = []
    seen_roots: list[Path] = []

    monkeypatch.setattr(fetch, "collect_all", lambda *a, **k: collect_calls.append(1))
    monkeypatch.setattr(
        store,
        "ingest_all",
        lambda conn: _tap(
            seen_roots, config.TRADE_DATA_DIR, IngestStat(files=0, rows=0)
        ),
    )
    before = sorted(p.relative_to(sandbox.collect) for p in sandbox.collect.rglob("*"))
    code = cli_main(["collect", AS_OF_TEXT, "--db", str(sandbox.db), "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    after = sorted(p.relative_to(sandbox.collect) for p in sandbox.collect.rglob("*"))
    assert code == 0, payload
    assert payload["legacy"] is True
    assert payload["fetch_sec"] == 0.0
    assert payload["stocks"] == 0
    assert collect_calls == []
    assert before == after
    assert seen_roots == [sandbox.trade]


def test_a03_collect_legacy_missing_source(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-03：collect=legacy 且 TRADE_DATA_DIR 缺 daily/ → 退 3 data_missing，不抓不写。"""
    _write_switches(sandbox, collect="legacy")
    _seed_db(sandbox)
    shutil.rmtree(sandbox.trade / "daily")
    before_files = sorted(
        p.relative_to(sandbox.collect)
        for p in sandbox.collect.rglob("*")
        if p.is_file()
    )
    collect_calls: list[int] = []
    ingest_calls: list[int] = []
    monkeypatch.setattr(fetch, "collect_all", lambda *a, **k: collect_calls.append(1))
    monkeypatch.setattr(store, "ingest_all", lambda conn: ingest_calls.append(1))
    code = cli_main(["collect", AS_OF_TEXT, "--db", str(sandbox.db), "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 3, "data_missing", "")
    assert code == 3
    assert collect_calls == []
    assert ingest_calls == []
    after_files = sorted(
        p.relative_to(sandbox.collect)
        for p in sandbox.collect.rglob("*")
        if p.is_file()
    )
    assert after_files == before_files == []


# ---------------------------- ingest 键（A-04~A-06） ----------------------------


def _write_kline_csv(root: Path, kind: str, code: str) -> None:
    """在指定源目录写一只最小可读 K 线 CSV（仅表头 + 1 行）。"""
    directory = root / kind
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{code}.csv").write_text(
        "date,open,high,low,close,vol\n2026-12-04,10.0000,10.5000,9.9000,10.2000,1000\n",
        encoding="utf-8",
        newline="\n",
    )


def test_a04_ingest_program_uses_collect_dir(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-04：ingest=program 期间 TRADE_DATA_DIR 指向 COLLECT_OUT_DIR，退 0。"""
    _write_switches(sandbox)
    _seed_db(sandbox)
    _write_kline_csv(sandbox.collect, "daily", "600000")
    seen: list[Path] = []

    def _fake_ingest_all(conn: sqlite3.Connection) -> IngestStat:
        seen.append(config.TRADE_DATA_DIR)
        return IngestStat(files=1, rows=1)

    monkeypatch.setattr(store, "ingest_all", _fake_ingest_all)
    code = cli_main(["ingest", "--all", "--db", str(sandbox.db), "--json"])
    capsys.readouterr()
    assert code == 0
    assert seen == [sandbox.collect]


def test_a05_ingest_legacy_uses_trade_dir(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-05：ingest=legacy 期间 TRADE_DATA_DIR 指向 legacy 目录，退 0。"""
    _write_switches(sandbox, ingest="legacy")
    _seed_db(sandbox)
    _write_kline_csv(sandbox.trade, "daily", "600000")
    _write_kline_csv(sandbox.collect, "daily", "600001")
    seen: list[Path] = []

    def _fake_ingest_all(conn: sqlite3.Connection) -> IngestStat:
        seen.append(config.TRADE_DATA_DIR)
        return IngestStat(files=1, rows=1)

    monkeypatch.setattr(store, "ingest_all", _fake_ingest_all)
    code = cli_main(["ingest", "--all", "--db", str(sandbox.db), "--json"])
    capsys.readouterr()
    assert code == 0
    assert seen == [sandbox.trade]


def test_a06_ingest_program_missing_data_no_fallback(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-06：COLLECT_OUT_DIR 无 K 线而 legacy 有 → 退 3，不回落 legacy。"""
    _write_switches(sandbox)
    _seed_db(sandbox)
    _write_kline_csv(sandbox.trade, "daily", "600000")
    calls: list[str] = []
    monkeypatch.setattr(store, "ingest_all", lambda conn: calls.append("all"))
    monkeypatch.setattr(store, "ingest_since", lambda *a, **k: calls.append("since"))
    code = cli_main(["ingest", AS_OF_TEXT, "--db", str(sandbox.db), "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 3, "data_missing", "")
    assert code == 3
    assert calls == []


# ---------------------------- hub 键（A-07） ----------------------------


def test_a07_hub_module_switch(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-07：hub 是 module 键，裁决点只有 config.hub_root()，源目录随开关走且不回落。

    功能：
        ①`source_of("hub")` 只允许出现在 `config.py`——别处再写一处就是第二个
        真相源，两处取值必然漂移；②`switches --json` 的 hub 恒报 kind=module；
        ③legacy 删 BOT 目录退 3 并报 BOT 路径，program 删自产目录退 3 并报
        `data/hub` 路径，两种取值互不回落。
    """
    hits: list[str] = []
    for path in (PROJECT_ROOT / "stockgroup").rglob("*.py"):
        if 'source_of("hub")' in path.read_text(encoding="utf-8"):
            hits.append(str(path))
    assert hits == [str(PROJECT_ROOT / "stockgroup" / "config.py")]

    _write_switches(sandbox, hub="legacy")
    code = cli_main(["switches", "--json"])
    payload = _json_line(capsys.readouterr().out)
    assert code == 0
    assert payload["switches"]["hub"] == {"source": "legacy", "kind": "module"}

    # legacy：源目录是 BOT 只读区，删掉即退 3 且报该路径
    shutil.rmtree(sandbox.hub)
    code_legacy = cli_main(
        [
            "ingest-hub",
            "--from",
            AS_OF_COMPACT,
            "--to",
            AS_OF_COMPACT,
            "--hub-db",
            str(sandbox.db),
            "--json",
        ]
    )
    payload_legacy = _json_line(capsys.readouterr().out)
    _assert_failure_json(payload_legacy, 3, "data_missing", str(sandbox.hub))
    assert code_legacy == 3

    # program：源目录换成自产 data/hub，BOT 目录不存在也不回落
    _write_switches(sandbox, hub="program")
    shutil.rmtree(sandbox.built_hub)
    code_program = cli_main(
        [
            "ingest-hub",
            "--from",
            AS_OF_COMPACT,
            "--to",
            AS_OF_COMPACT,
            "--hub-db",
            str(sandbox.db),
            "--json",
        ]
    )
    payload_program = _json_line(capsys.readouterr().out)
    _assert_failure_json(payload_program, 3, "data_missing", str(sandbox.built_hub))
    assert code_program == 3


# ---------------------------- gate 键（A-08~A-10） ----------------------------


def _gate_result(as_of_date: date, ok: bool) -> check.CheckResult:
    """造一个可控的 CheckResult 桩。"""
    if ok:
        return check.CheckResult(as_of=as_of_date, rows=3, mismatch=0, gaps=0)
    return check.CheckResult(
        as_of=as_of_date, rows=3, mismatch=1, gaps=0, failures=["桩：不一致"]
    )


def test_a08_gate_program_calls_run_check(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-08：gate=program 调 check.run_check 1 次，按桩结果退 0 或 2。"""
    _write_switches(sandbox)
    calls: list[date] = []
    current = {"ok": True}

    def _fake_run_check(as_of_date: date) -> check.CheckResult:
        calls.append(as_of_date)
        return _gate_result(as_of_date, current["ok"])

    monkeypatch.setattr(check, "run_check", _fake_run_check)

    code = cli_main(["check", AS_OF_TEXT, "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0
    assert payload["ok"] is True

    current["ok"] = False
    code = cli_main(["check", AS_OF_TEXT, "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 2
    assert len(calls) == 2


def test_a09_gate_legacy_skips(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-09：gate=legacy 退 0、run_check 0 次、文本含 gate=legacy、JSON 形态固定。"""
    _write_switches(sandbox, gate="legacy")
    calls: list[int] = []
    monkeypatch.setattr(check, "run_check", lambda *a, **k: calls.append(1))
    # 缺 DATA_HUB_DIR 也必须退 0
    monkeypatch.setattr(config, "DATA_HUB_DIR", sandbox.root / "不存在目录")

    code_text = cli_main(["check", AS_OF_TEXT])
    out_text = capsys.readouterr()
    assert code_text == 0
    assert "gate=legacy" in out_text.out

    code_json = cli_main(["check", AS_OF_TEXT, "--json"])
    out_json = capsys.readouterr()
    payload = _json_line(out_json.out)
    assert code_json == 0
    assert payload == {
        "ok": True,
        "exit_code": 0,
        "as_of": AS_OF_TEXT,
        "skipped": True,
        "skip_reason": "gate=legacy",
    }
    assert calls == []


def test_a10_gate_legacy_in_run_stages(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-10：gate=legacy 在 run 里跳过 check 与两次 run_gates，状态 OK、message 含 gate=legacy。"""
    _write_switches(sandbox, gate="legacy")
    progress = RunProgress(
        out_dir=sandbox.outputs / AS_OF_COMPACT, as_of_text=AS_OF_TEXT
    )
    outcome = runner._Outcome()
    args = argparse.Namespace(db=str(sandbox.db), json_output=True, send_mail=False)
    check_calls: list[int] = []
    gates_calls: list[int] = []
    monkeypatch.setattr(commands, "cmd_check", lambda *a, **k: _tap(check_calls, 1, 0))
    monkeypatch.setattr(runner, "run_gates", lambda *a, **k: gates_calls.append(1))

    assert runner._stage_check(progress, outcome, args, AS_OF) is True
    state = progress.stage(STAGE_CHECK)
    assert state["status"] == "OK"
    assert "gate=legacy" in state["message"]

    assert (
        runner._stage_gates(
            progress, outcome, args, AS_OF, AS_OF_COMPACT, progress.out_dir
        )
        is True
    )
    state_g = progress.stage(STAGE_GATES)
    assert state_g["status"] == "OK"
    assert "gate=legacy" in state_g["message"]

    assert (
        runner._stage_gates_recheck(
            progress, outcome, args, AS_OF, AS_OF_COMPACT, progress.out_dir
        )
        is True
    )
    assert progress.stage(STAGE_GATES)["status"] == "OK"
    assert "gate=legacy" in progress.stage(STAGE_GATES)["message"]
    assert check_calls == []
    assert gates_calls == []


# ---------------------------- screen 键（A-11~A-13） ----------------------------


def test_a11_screen_program_writes_products(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-11：screen=program 调 screen 1 次，产出 screen_<d>.json 与 全量明细_<d>.csv，退 0。"""
    _write_switches(sandbox)
    _seed_db(sandbox)
    calls: list[date] = []

    fake_result = SimpleNamespace(
        as_of=AS_OF,
        pool=1,
        main=SimpleNamespace(tier_a=1, tier_b=0, tier_c=0, tier_d=0, total=1),
        east=SimpleNamespace(tier_a=1, tier_b=0, tier_c=0, tier_d=0, total=1),
        m1_mode_full=1,
        m1_mode_lite=0,
        m1_mode_none=0,
        m1_mode_none_suspended=0,
        m1_mode_none_no_source=0,
        board_other=0,
    )

    def _fake_screen(as_of_date: date, port: Any) -> Any:
        calls.append(as_of_date)
        return fake_result

    class _FakePort:
        def __init__(self, db_path: Path) -> None:
            pass

        def pool(self, day_text: str) -> list[dict[str, str]]:
            return [{"code": "600000"}, {"code": "600001"}]

        def close(self) -> None:
            pass

    monkeypatch.setattr(commands, "HubDataPort", _FakePort)
    monkeypatch.setattr(commands, "screen", _fake_screen)
    monkeypatch.setattr(commands, "self_check", lambda result: (True, []))
    monkeypatch.setattr(
        commands, "rows_to_csv_lines", lambda result: [["600000", "浦发银行"]]
    )
    monkeypatch.setattr(commands, "to_payload", lambda result: {"pool": 1})
    code = cli_main(["screen", AS_OF_TEXT, "--db", str(sandbox.db), "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0
    assert payload["ok"] is True
    assert calls == [AS_OF]
    day_dir = sandbox.outputs / AS_OF_COMPACT
    screen_json = day_dir / f"screen_{AS_OF_COMPACT}.json"
    detail_csv = day_dir / f"全量明细_{AS_OF_COMPACT}.csv"
    assert screen_json.is_file()
    assert detail_csv.is_file()
    with detail_csv.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows[0]) == 23


def test_a12_screen_legacy_missing_file(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-12：screen=legacy 缺 tiered_<d>.json → 退 3、不调 screen、产物零写入。"""
    _write_switches(sandbox, screen="legacy")
    calls: list[int] = []
    monkeypatch.setattr(commands, "screen", lambda *a, **k: calls.append(1))
    code = cli_main(["screen", SAMPLE_TEXT, "--db", str(sandbox.db), "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 3, "data_missing", "screen=legacy")
    assert code == 3
    assert "tiered_20261211.json" in str(payload["message"])
    assert calls == []
    assert list(sandbox.outputs.rglob("*")) == []


def test_a13_screen_legacy_with_fixture(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-13：screen=legacy 有 N-1 样本 → 退 0、screen 0 次、两份产物逐项等于定稿值。"""
    _write_switches(sandbox, screen="legacy")
    calls: list[int] = []
    monkeypatch.setattr(commands, "screen", lambda *a, **k: calls.append(1))
    target = (
        sandbox.bot
        / "groups"
        / "股票投资组"
        / "股票筛选员"
        / "data"
        / f"tiered_{SAMPLE_COMPACT}.json"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(LEGACY_SAMPLE / f"tiered_{SAMPLE_COMPACT}.json", target)

    code = cli_main(["screen", SAMPLE_TEXT, "--db", str(sandbox.db), "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0, payload
    assert payload["ok"] is True
    assert payload["exit_code"] == 0
    assert calls == []

    day_dir = sandbox.outputs / SAMPLE_COMPACT
    screen_payload = json.loads(
        (day_dir / f"screen_{SAMPLE_COMPACT}.json").read_text(encoding="utf-8")
    )
    expected_payload = {
        "as_of": SAMPLE_TEXT,
        "pool": 4422,
        "main": {"A": 35, "B": 87, "C": 22, "D": 4278, "sum": 4422},
        "east": {"A": 4, "B": 28, "C": 10, "D": 4380, "sum": 4422},
        "m1_mode": {
            "full": 3965,
            "lite": 455,
            "none": 2,
            "none_suspended": 2,
            "none_no_source": 0,
        },
        "board_other": 0,
        "detail_csv": None,
    }
    assert screen_payload == expected_payload
    # --json stdout 与落盘同源：载荷相同并追加 ok / exit_code 两键
    assert payload == {**expected_payload, "ok": True, "exit_code": 0}

    with (day_dir / f"全量明细_{SAMPLE_COMPACT}.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        rows = list(csv.reader(handle))
    header = rows[0]
    data_rows = rows[1:]
    assert tuple(header) == (
        "code",
        "name",
        "board",
        "close_cents",
        "m1_mode",
        "m1_known",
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
        "m_pass",
        "p_any",
        "tier_main",
        "tier_east",
        "is_limit_up",
        "is_limit_down",
        "missing",
    )
    assert len(data_rows) == 4422
    assert all(len(row) == 23 for row in data_rows)
    index = {name: header.index(name) for name in header}
    assert sum(1 for row in data_rows if row[index["is_limit_up"]] == "1") == 56
    assert sum(1 for row in data_rows if row[index["is_limit_down"]] == "1") == 6
    assert all(row[index["missing"]] == "" for row in data_rows)
    assert sum(1 for row in data_rows if row[index["m1"]] == "") == 457
    assert [
        sum(1 for row in data_rows if row[index["tier_main"]] == tier)
        for tier in ("A", "B", "C", "D")
    ] == [35, 87, 22, 4278]
    assert [
        sum(1 for row in data_rows if row[index["tier_east"]] == tier)
        for tier in ("A", "B", "C", "D")
    ] == [4, 28, 10, 4380]


# ---------------------------- trader 键（A-14~A-18） ----------------------------


def test_a14_trader_program_no_legacy_flag(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-14：trader=program 的 build_payload 顶层不含 legacy_artifact。"""
    _write_switches(sandbox)
    db_path = _seed_db(sandbox)
    from stockgroup.data.port_impl import HubDataPort

    conn = data_db.connect(db_path)
    port = HubDataPort(db_path)
    try:
        account = trader_run.load_account(conn, "rightlong")
        payload = trader_run.build_payload(conn, port, account, AS_OF, AS_OF_TEXT)
    finally:
        port.close()
        conn.close()
    assert "legacy_artifact" not in payload


def test_a15_trader_legacy_missing_file(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-15：trader=legacy 缺 md → 退 3、程序策略实例化 0 次、不回落。"""
    _write_switches(sandbox, trader="legacy")
    db_path = _seed_db(sandbox)
    instantiations: list[int] = []

    def _forbidden(*args: Any, **kwargs: Any) -> Any:
        instantiations.append(1)
        raise AssertionError("legacy 下不得实例化程序策略")

    monkeypatch.setattr(trader_run, "get_trader_class", _forbidden)
    code = cli_main(
        ["trader", "rightlong", SAMPLE_TEXT, "--json", "--db", str(db_path)]
    )
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 3, "data_missing", "trader=legacy")
    assert code == 3
    assert instantiations == []


def _copy_legacy_trader_samples(bot_root: Path) -> None:
    """把三份 legacy 样本 md 复制到 BOT_ROOT 对应模板路径。"""
    pairs = (
        (
            f"右侧长期持有_复盘与挂单_{SAMPLE_COMPACT}.md",
            "右侧长期持有交易员/output/右侧长期持有_复盘与挂单_{day}.md",
        ),
        (
            f"左侧长期持有_复盘_{SAMPLE_COMPACT}.md",
            "左侧长期持有交易员/output/左侧长期持有_复盘_{day}.md",
        ),
        (
            f"右侧交易员_复盘与挂单_{SAMPLE_COMPACT}.md",
            "右侧交易员/output/右侧交易员_复盘与挂单_{day}.md",
        ),
    )
    for source_name, template in pairs:
        target = (
            bot_root / "groups" / "股票投资组" / template.format(day=SAMPLE_COMPACT)
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(LEGACY_SAMPLE / source_name, target)


def test_a16_trader_legacy_with_fixture(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-16：trader=legacy 有 N-1 样本 → 适配载荷逐项等于定稿 §3.9 值、策略计算 0 次、退 0。"""
    _write_switches(sandbox, trader="legacy")
    db_path = _seed_db(sandbox)
    _copy_legacy_trader_samples(sandbox.bot)
    instantiations: list[int] = []

    def _forbidden(*args: Any, **kwargs: Any) -> Any:
        instantiations.append(1)
        raise AssertionError("legacy 下不得实例化程序策略")

    monkeypatch.setattr(trader_run, "get_trader_class", _forbidden)

    expected_keys = {
        "trader_id",
        "trader",
        "as_of",
        "total_asset_cents",
        "principal_cents",
        "profit_cum_cents",
        "profit_cum_pct",
        "profit_day_cents",
        "profit_day_pct",
        "cash_cents",
        "market_value_cents",
        "realized_cents",
        "unrealized_cents",
        "holdings",
        "trades",
        "orders",
        "candidates",
        "candidate_count",
        "legacy_artifact",
    }
    expected_scalars = {
        "rightlong": {
            "trader": "右侧长期持有交易员",
            "total_asset_cents": 20454558,
            "cash_cents": 7257458,
            "market_value_cents": 13197100,
            "profit_cum_cents": 454558,
            "profit_cum_pct": 2.27279,
            "profit_day_cents": 46100,
            "profit_day_pct": 0.225887,
            "realized_cents": -128506,
            "unrealized_cents": 583064,
            "candidate_count": 0,
        },
        "leftlong": {
            "trader": "左侧长期持有交易员",
            "total_asset_cents": 18226875,
            "cash_cents": 81175,
            "market_value_cents": 18145700,
            "profit_cum_cents": -1773125,
            "profit_cum_pct": -8.87,
            "profit_day_cents": -330800,
            "profit_day_pct": -1.78,
            "realized_cents": -2425779,
            "unrealized_cents": 652654,
            "candidate_count": 214,
        },
        "right": {
            "trader": "右侧交易员",
            "total_asset_cents": 20000000,
            "cash_cents": 20000000,
            "market_value_cents": 0,
            "profit_cum_cents": 0,
            "profit_cum_pct": 0.0,
            "profit_day_cents": 0,
            "profit_day_pct": 0.0,
            "realized_cents": 0,
            "unrealized_cents": 0,
            "candidate_count": 1,
        },
    }
    payloads: dict[str, dict[str, Any]] = {}
    for trader_id, expected in expected_scalars.items():
        code = cli_main(
            ["trader", trader_id, SAMPLE_TEXT, "--json", "--db", str(db_path)]
        )
        out = capsys.readouterr()
        payload = _json_line(out.out)
        assert code == 0, payload
        assert set(payload) == expected_keys
        assert payload["trader_id"] == trader_id
        assert payload["as_of"] == SAMPLE_TEXT
        assert payload["principal_cents"] == 20000000
        assert payload["legacy_artifact"] is True
        assert payload["trader"] == expected["trader"]
        for key in (
            "total_asset_cents",
            "cash_cents",
            "market_value_cents",
            "profit_cum_cents",
            "profit_day_cents",
            "realized_cents",
            "unrealized_cents",
            "candidate_count",
        ):
            assert payload[key] == expected[key]
        assert payload["profit_cum_pct"] == pytest.approx(
            expected["profit_cum_pct"], abs=1e-9
        )
        assert payload["profit_day_pct"] == pytest.approx(
            expected["profit_day_pct"], abs=1e-9
        )
        assert payload["trades"] == []
        payloads[trader_id] = payload

    assert payloads["rightlong"]["holdings"] == [
        {
            "code": "600941",
            "name": "中国移动",
            "qty": 600,
            "cost_px_cents": 10203,
            "stop_price_cents": 10221,
            "buy_date": None,
            "last_cents": 10535,
            "market_value_cents": 6321000,
        },
        {
            "code": "601398",
            "name": "工商银行",
            "qty": 7700,
            "cost_px_cents": 843,
            "stop_price_cents": 877,
            "buy_date": None,
            "last_cents": 893,
            "market_value_cents": 6876100,
        },
    ]
    rightlong_orders = payloads["rightlong"]["orders"]
    assert len(rightlong_orders) == 2
    assert rightlong_orders[0] == {
        "code": "600941",
        "name": "中国移动",
        "side": "卖出",
        "source": "AGENTS 止损判定·甲/乙",
        "op_type": "止损",
        "price_cents": 10221,
        "exec_date": "2026-12-14",
        "deferred": False,
        "reason": "甲：连续 3 日收盘 < 102.2054、第 3 日确认 → 次日开盘市价卖；乙：盘中触及 96.9290700 按该价卖（跳空按开盘价）",
        "close_reason": "",
        "qty": 600,
    }
    assert rightlong_orders[1] == {
        "code": "601398",
        "name": "工商银行",
        "side": "卖出",
        "source": "AGENTS 止损判定·甲/乙",
        "op_type": "止损",
        "price_cents": 877,
        "exec_date": "2026-12-14",
        "deferred": False,
        "reason": "甲：连续 3 日收盘 < 8.7660、第 3 日确认 → 次日开盘市价卖；乙：盘中触及 8.0098300 按该价卖（跳空按开盘价）",
        "close_reason": "",
        "qty": 7700,
    }
    assert payloads["rightlong"]["candidates"] == []

    assert payloads["leftlong"]["holdings"] == [
        {
            "code": "600362",
            "name": "江西铜业",
            "qty": 2100,
            "cost_px_cents": 2787,
            "stop_price_cents": 2731,
            "buy_date": None,
            "last_cents": 2950,
            "market_value_cents": 6195000,
        },
        {
            "code": "002155",
            "name": "湖南黄金",
            "qty": 3500,
            "cost_px_cents": 1657,
            "stop_price_cents": 1610,
            "buy_date": None,
            "last_cents": 1756,
            "market_value_cents": 6146000,
        },
        {
            "code": "603659",
            "name": "璞泰来",
            "qty": 3300,
            "cost_px_cents": 1770,
            "stop_price_cents": 1676,
            "buy_date": None,
            "last_cents": 1759,
            "market_value_cents": 5804700,
        },
    ]
    assert payloads["leftlong"]["orders"] == []
    leftlong_candidates = payloads["leftlong"]["candidates"]
    assert len(leftlong_candidates) == 16
    assert [item["code"] for item in leftlong_candidates] == [
        "600999",
        "300627",
        "000612",
        "002709",
        "603588",
        "601702",
        "601600",
        "002378",
        "000672",
        "600497",
        "603659",
        "600345",
        "300277",
        "002155",
        "600362",
        "300008",
    ]
    assert all(item["tier"] == "" for item in leftlong_candidates)
    structure_by_code = {"600999": 1487, "300627": 1854, "002709": 2180}
    for item in leftlong_candidates:
        assert item["structure_cents"] == structure_by_code.get(item["code"])
    assert leftlong_candidates[0]["reason"] == (
        "①分位 0.2475%；② -31.18%；③ 163 天；④A/④B 61.95 / 71.24；"
        "⑤ 过；处置：备选第 1（持仓满 3/3，不挂）"
    )

    assert payloads["right"]["holdings"] == []
    assert payloads["right"]["orders"] == [
        {
            "code": "600930",
            "name": "华电新能",
            "side": "买入",
            "source": "开盘价市价买入",
            "op_type": "买入",
            "price_cents": 424,
            "exec_date": "2026-12-14",
            "deferred": False,
            "reason": "有效突破第 3 日收盘确认（12-11）→ 次日开盘买入；六条全过、A 级",
            "close_reason": "",
            "qty": 15700,
        }
    ]
    right_candidates = payloads["right"]["candidates"]
    assert len(right_candidates) == 1
    assert right_candidates[0]["code"] == "600930"
    assert right_candidates[0]["name"] == "华电新能"
    assert right_candidates[0]["tier"] == "A"
    assert right_candidates[0]["structure_cents"] == 414
    assert instantiations == []


def test_a17_trader_legacy_commit_rejected(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-17：trader=legacy 且带 --commit → 退 2、message 含 trader=legacy、四表与现金零变化。"""
    _write_switches(sandbox, trader="legacy")
    db_path = _seed_db(sandbox)
    _copy_legacy_trader_samples(sandbox.bot)
    before = _table_counts(db_path, "rightlong")
    code = cli_main(
        ["trader", "rightlong", SAMPLE_TEXT, "--commit", "--json", "--db", str(db_path)]
    )
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 2, "gate_failure", "trader=legacy")
    assert code == 2
    after = _table_counts(db_path, "rightlong")
    assert before == after


def test_a18_settle_orders_rejects_legacy_artifact(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-18：settle-orders 读上一交易日 legacy_artifact 产物（只预览）→ 退 2、四表零变化。"""
    _write_switches(sandbox)
    db_path = _seed_db(sandbox)
    prev_dir = sandbox.outputs / "20261203"
    prev_dir.mkdir(parents=True, exist_ok=True)
    (prev_dir / "trader_right_20261203.json").write_text(
        json.dumps(
            {
                "trader_id": "right",
                "as_of": "2026-12-03",
                "legacy_artifact": True,
                "orders": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    before = _table_counts(db_path, "right")
    code = cli_main(
        ["settle-orders", "right", AS_OF_TEXT, "--json", "--db", str(db_path)]
    )
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 2, "gate_failure", "trader=legacy")
    assert code == 2
    after = _table_counts(db_path, "right")
    assert before == after


# ---------------------------- ledger 键（A-19~A-21） ----------------------------


def _write_plan(sandbox: SimpleNamespace) -> Path:
    """写一份合法的 settle-buys 买入计划（1 条 600036 招商银行）。"""
    plan = [
        {
            "code": "600036",
            "name": "招商银行",
            "qty": 1500,
            "price_cents": 4218,
            "cost_total_cents": 6328898,
            "fee_cents": 1898,
            "tax_cents": 0,
            "trade_date": AS_OF_TEXT,
            "structure_cents": 4220,
        }
    ]
    path = sandbox.root / "plan.json"
    path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return path


def test_a19_ledger_program_commit_writes(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-19：ledger=program 时 settle-buys --commit 退 0，四表行数增 [1,1,1,3]、现金更新。"""
    _write_switches(sandbox)
    db_path = _seed_db(sandbox)
    plan_path = _write_plan(sandbox)
    before_counts, before_cash = _table_counts(db_path, "right")
    code = cli_main(
        [
            "settle-buys",
            "right",
            AS_OF_TEXT,
            "--plan",
            str(plan_path),
            "--commit",
            "--db",
            str(db_path),
            "--json",
        ]
    )
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0, payload
    after_counts, after_cash = _table_counts(db_path, "right")
    assert [after - before for before, after in zip(before_counts, after_counts)] == [
        1,
        1,
        1,
        3,
    ]
    assert after_cash == before_cash - 6328898


def test_a20_ledger_legacy_commit_rejected(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-20：ledger=legacy 时同命令 --commit 退 2、message 含 ledger=legacy、四表与现金零变化。"""
    _write_switches(sandbox, ledger="legacy")
    db_path = _seed_db(sandbox)
    plan_path = _write_plan(sandbox)
    before = _table_counts(db_path, "right")
    code = cli_main(
        [
            "settle-buys",
            "right",
            AS_OF_TEXT,
            "--plan",
            str(plan_path),
            "--commit",
            "--db",
            str(db_path),
            "--json",
        ]
    )
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 2, "gate_failure", "ledger=legacy")
    assert code == 2
    assert _table_counts(db_path, "right") == before


def test_a21_ledger_legacy_preview_matches_program(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-21：ledger=legacy 预览退 0、零写入，回执与 program 预览逐行相同。"""
    db_path = _seed_db(sandbox)
    plan_path = _write_plan(sandbox)

    _write_switches(sandbox)
    before = _table_counts(db_path, "right")
    code_program = cli_main(
        [
            "settle-buys",
            "right",
            AS_OF_TEXT,
            "--plan",
            str(plan_path),
            "--db",
            str(db_path),
        ]
    )
    out_program = capsys.readouterr()
    after_program = _table_counts(db_path, "right")
    assert code_program == 0
    assert after_program == before

    _write_switches(sandbox, ledger="legacy")
    code_legacy = cli_main(
        [
            "settle-buys",
            "right",
            AS_OF_TEXT,
            "--plan",
            str(plan_path),
            "--db",
            str(db_path),
        ]
    )
    out_legacy = capsys.readouterr()
    after_legacy = _table_counts(db_path, "right")
    assert code_legacy == 0
    assert after_legacy == before
    assert out_legacy.out.splitlines() == out_program.out.splitlines()


# ---------------------------- report 键（A-22~A-24） ----------------------------


def _report_payload(trader_id: str, trader_name: str) -> dict[str, Any]:
    """造一份最小的合法 trader 载荷（零持仓、零挂单、零成交）。"""
    return {
        "trader_id": trader_id,
        "trader": trader_name,
        "holdings": [],
        "orders": [],
        "trades": [],
        "total_asset_cents": 20_000_000,
        "principal_cents": 20_000_000,
        "profit_cum_cents": 0,
        "profit_cum_pct": 0.0,
        "profit_day_cents": 0,
        "profit_day_pct": 0.0,
        "cash_cents": 20_000_000,
        "market_value_cents": 0,
        "candidate_count": 0,
    }


def test_a22_report_program_products_and_selfcheck(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-22：report=program 在输入齐备的 tmp OUTPUTS_DIR 退 0，四产物两镜像存在、自检通过。"""
    _write_switches(sandbox)
    db_path = _seed_db(sandbox)
    day_dir = sandbox.outputs / AS_OF_COMPACT
    day_dir.mkdir(parents=True, exist_ok=True)
    screen_payload = {
        "pool": 2,
        "main": {"A": 1, "B": 1, "C": 0, "D": 0},
        "east": {"A": 1, "B": 1, "C": 0, "D": 0},
        "m1_mode": {
            "full": 2,
            "lite": 0,
            "none": 0,
            "none_suspended": 0,
            "none_no_source": 0,
        },
        "board_other": 0,
    }
    (day_dir / f"screen_{AS_OF_COMPACT}.json").write_text(
        json.dumps(screen_payload, ensure_ascii=False), encoding="utf-8"
    )
    (day_dir / f"全量明细_{AS_OF_COMPACT}.csv").write_text(
        "code,name,board,close_cents,m1_known,f1,f2,f3,f4,m1,m2,m3,p1,p2,p3,m_pass,p_any,tier_main,tier_east,is_limit_up,is_limit_down,missing\n",
        encoding="utf-8",
        newline="\n",
    )

    accounts = tuple(
        build_account(
            _report_payload(trader_id, config.ACCOUNT_TRADER_NAMES[trader_id]), None
        )
        for trader_id in config.ACCOUNT_IDS
    )
    funnel_stat = {
        "total": 0,
        "qual": 0,
        "no_data": 0,
        "too_short": 0,
        "pool_out": 0,
        "no_shape": 0,
        "graded": 0,
        "no_break": 0,
    }
    monkeypatch.setattr(
        report_run,
        "_collect_accounts",
        lambda conn, port, as_of, as_of_text: (accounts, funnel_stat),
    )
    monkeypatch.setattr(report_run, "_daily_calibers", lambda conn, as_of_text: ())
    args = argparse.Namespace(
        as_of=AS_OF, send_mail=False, db=str(db_path), json_output=True
    )
    code = report_run.run_report(args)
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0, payload
    names = (
        f"复盘简报_{AS_OF_COMPACT}.md",
        f"微信待推送_复盘_{AS_OF_COMPACT}.txt",
        f"邮件_{AS_OF_COMPACT}.html",
        f"全量明细_{AS_OF_COMPACT}.csv",
        "复盘简报_最新.md",
        "微信待推送_复盘_最新.txt",
    )
    for name in names:
        assert (day_dir / name).is_file(), name
    assert payload["self_check"]["team_balance"] == "OK"
    assert payload["self_check"]["funnel"] == "OK"
    assert payload["self_check"]["copies_md5"] == "OK"


def test_a23_report_legacy_skips(
    sandbox: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-23：report=legacy 退 0、OUTPUTS_DIR 零新增、文本含 report=legacy、JSON 形态固定。"""
    _write_switches(sandbox, report="legacy")
    day_dir = sandbox.outputs / AS_OF_COMPACT
    day_dir.mkdir(parents=True, exist_ok=True)
    args_text = argparse.Namespace(
        as_of=AS_OF, send_mail=False, db=str(sandbox.db), json_output=False
    )
    code_text = report_run.run_report(args_text)
    out_text = capsys.readouterr()
    assert code_text == 0
    assert "report=legacy" in out_text.out
    assert list(day_dir.iterdir()) == []

    args_json = argparse.Namespace(
        as_of=AS_OF, send_mail=False, db=str(sandbox.db), json_output=True
    )
    code_json = report_run.run_report(args_json)
    out_json = capsys.readouterr()
    payload = _json_line(out_json.out)
    assert code_json == 0
    assert payload == {
        "ok": True,
        "exit_code": 0,
        "legacy": True,
        "skipped": True,
        "skip_reason": "report=legacy",
    }
    assert list(day_dir.iterdir()) == []


def test_a24_report_legacy_in_run(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A-24：report=legacy 在 run 里阶段 8 OK、阶段 7 不调 run_gates、全程不调 _stage_mail。

    2026-12-29 21:33 拍板把邮件阶段移出 run 编排：改判为 `_stage_mail` 一次都
    不调（保留 monkeypatch 记账与 `mail_calls == []`）、进度里不再有「邮件」项；
    阶段 7 / 阶段 8 的 report=legacy 结论保留；另给新增的派生层两阶段加桩。
    """
    _write_switches(sandbox, report="legacy")
    out_dir = sandbox.outputs / AS_OF_COMPACT
    progress = RunProgress(out_dir=out_dir, as_of_text=AS_OF_TEXT)
    args = argparse.Namespace(db=str(sandbox.db), json_output=True, send_mail=True)
    gate_calls: list[int] = []
    mail_calls: list[int] = []
    monkeypatch.setattr(runner, "run_gates", lambda *a, **k: gate_calls.append(1))
    monkeypatch.setattr(runner, "_stage_mail", lambda *a, **k: mail_calls.append(1))

    for stage_name in (
        STAGE_COLLECT,
        STAGE_HUBBUILD,
        STAGE_INGEST_HUB,
        STAGE_CHECK,
        STAGE_SCREEN,
        STAGE_TRADERS,
        STAGE_GATES,
    ):
        monkeypatch.setattr(
            runner,
            _stage_function_name(stage_name),
            lambda progress, outcome, *a, _name=stage_name, **k: (
                progress.begin(_name, "桩"),
                progress.end(_name, "OK", "桩完成"),
                outcome.messages.__setitem__(_name, "桩完成"),
                True,
            )[-1],
        )

    result = runner._drive(progress, args, AS_OF, AS_OF_TEXT, AS_OF_COMPACT, out_dir)
    assert result.failed_stage is None
    assert result.report_legacy is True
    report_state = progress.stage(STAGE_REPORT)
    assert report_state["status"] == "OK"
    assert "report=legacy" in report_state["message"]
    gates_recheck_state = progress.stage(STAGE_GATES)
    assert gates_recheck_state["status"] == "OK"
    assert "report=legacy" in gates_recheck_state["message"]
    staged = tuple(item["name"] for item in progress.state["stages"])
    assert staged == STAGE_NAMES, f"进度里的阶段应与八阶段常量一致，实得 {staged}"
    assert "邮件" not in staged, "邮件阶段已移出 run 编排"
    assert gate_calls == []
    assert mail_calls == []


# ---------------------------- run 键（A-25~A-26） ----------------------------


def test_a25_run_program_all_stages(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-25：其余键全 program 时八阶段全部经桩调用、退 0、进度末态正常。"""
    _write_switches(sandbox)
    db_path = _seed_db(sandbox)
    calls: list[str] = []

    for stage_name in (
        STAGE_COLLECT,
        STAGE_HUBBUILD,
        STAGE_INGEST_HUB,
        STAGE_CHECK,
        STAGE_SCREEN,
        STAGE_TRADERS,
        STAGE_GATES,
        STAGE_REPORT,
    ):
        if stage_name == STAGE_COLLECT:

            def _stub_collect(
                progress: RunProgress, outcome: runner._Outcome, *a: Any, **k: Any
            ) -> bool:
                calls.append("collect")
                progress.end(STAGE_COLLECT, "OK", "桩：采集完成")
                outcome.messages[STAGE_COLLECT] = "桩：采集完成"
                return True

            monkeypatch.setattr(runner, "_stage_collect", _stub_collect)
        else:
            call_name = {
                STAGE_HUBBUILD: "hubbuild",
                STAGE_INGEST_HUB: "ingest_hub",
                STAGE_CHECK: "check",
                STAGE_SCREEN: "screen",
                STAGE_TRADERS: "traders",
                STAGE_GATES: "gates",
                STAGE_REPORT: "report",
            }[stage_name]
            monkeypatch.setattr(
                runner,
                _stage_function_name(stage_name),
                lambda progress, outcome, *a, _name=stage_name, _call=call_name, **k: (
                    _stage_stub(calls, _call, progress, _name, outcome)
                ),
            )

    def _stub_recheck(
        progress: RunProgress, outcome: runner._Outcome, *a: Any, **k: Any
    ) -> bool:
        calls.append("gates_recheck")
        progress.amend(STAGE_GATES, "OK", "桩：复核完成")
        outcome.messages[STAGE_GATES] = "桩：复核完成"
        return True

    monkeypatch.setattr(runner, "_stage_gates_recheck", _stub_recheck)

    args = argparse.Namespace(
        as_of=AS_OF, send_mail=False, force=False, db=str(db_path), json_output=True
    )
    code = runner.run_pipeline(args)
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0, payload
    assert payload["ok"] is True
    assert calls == [
        "collect",
        "hubbuild",
        "ingest_hub",
        "check",
        "screen",
        "traders",
        "gates",
        "report",
        "gates_recheck",
    ]
    progress_path = sandbox.outputs / AS_OF_COMPACT / PROGRESS_FILE_NAME
    progress_state = json.loads(progress_path.read_text(encoding="utf-8"))
    assert progress_state["overall_status"] == "SUCCESS"
    assert progress_state["exit_code"] == 0
    assert all(stage["status"] in ("OK", "SKIP") for stage in progress_state["stages"])
    assert progress_state["stages"][-1]["name"] == STAGE_REPORT
    assert progress_state["stages"][-1]["status"] == "OK"
    flag = sandbox.tmp / f"skip_daily_{AS_OF_COMPACT}.flag"
    assert flag.is_file()


def test_a26_run_legacy_rejected_before_lock(
    sandbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A-26：run=legacy 退 2、message 含 run=legacy、不取锁、进度/flag 零写入、阶段 0 次。"""
    _write_switches(sandbox, run="legacy")
    calls: list[str] = []
    for stage_name in (
        STAGE_COLLECT,
        STAGE_HUBBUILD,
        STAGE_INGEST_HUB,
        STAGE_CHECK,
        STAGE_SCREEN,
        STAGE_TRADERS,
        STAGE_GATES,
        STAGE_REPORT,
    ):
        monkeypatch.setattr(
            runner,
            _stage_function_name(stage_name),
            lambda *a, _name=stage_name, **k: calls.append(_name),
        )
    monkeypatch.setattr(runner, "_acquire_lock", lambda *a, **k: calls.append("lock"))
    code = cli_main(["run", AS_OF_TEXT, "--force", "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    _assert_failure_json(payload, 2, "gate_failure", "run=legacy")
    assert code == 2
    assert calls == []
    assert list(sandbox.outputs.rglob("*")) == []
    assert list(sandbox.tmp.iterdir()) == []


# ---------------------------- 出口不变（A-27） ----------------------------


def test_a27_switches_exit_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A-27：switches --json 退 0、九键齐全、kind 与常量一致、source 随文件变化。"""
    switch_file = tmp_path / "switches.json"
    monkeypatch.setattr(config, "SWITCHES_FILE", switch_file)
    sandbox = SimpleNamespace(switches=switch_file)
    for collect_value in ("legacy", "program"):
        _write_switches(sandbox, collect=collect_value)
        code = cli_main(["switches", "--json"])
        out = capsys.readouterr()
        payload = _json_line(out.out)
        assert code == 0
        assert set(payload["switches"].keys()) == set(config.SWITCH_MODULES)
        for module_name, entry in payload["switches"].items():
            assert entry["kind"] == config.SWITCH_KINDS[module_name]
        assert payload["switches"]["collect"]["source"] == collect_value
        assert payload["default_missing"] is False
        assert payload["switches_file"] == "switches.json"

    # default 缺省时回落 program 且 default_missing=true（照旧）
    config.SWITCHES_FILE.write_text(
        json.dumps({"modules": {"collect": "legacy"}}), encoding="utf-8"
    )
    code = cli_main(["switches", "--json"])
    out = capsys.readouterr()
    payload = _json_line(out.out)
    assert code == 0
    assert payload["default_missing"] is True
    assert payload["switches"]["collect"]["source"] == "legacy"
    assert payload["switches"]["ingest"]["source"] == "program"

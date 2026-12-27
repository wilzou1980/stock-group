"""W247：handler 内已知异常带 `--json` 也出四字段失败 JSON（契约 D.3 / D.8 R-1）。

功能：
    钉住 `stockgroup/cli/__init__.py::_dispatch_known` 的六类异常映射：只要带了
    `--json`，`UsageError`(1) / `MigrationError`(2) / `GateFailure`(2) /
    `IntegrityError`(2) / `DataMissingError`(3) / `NotImplementedError`(1) 都要在
    标准输出打一行四字段 JSON（键序 ok/code/message/exit_code，exit_code 与进程
    退出码相等），标准错误留空；文本模式行为不变（标准输出 0 字节、标准错误一行
    中文原文）。另钉住 `collect` 自带 JSON 失败路径不回退。

    覆盖的子命令：`settle-buys`（usage_error / gate_failure）、`k1` 与 `trader`
    （data_missing）、`init`（migration_error）、`switches`（not_implemented，注入
    替身）、`check`（data_missing）、`collect`（自带路径）。

为什么用子进程：
    退出码是进程属性；`--json` 下 `exit_code` 必须与真实进程退出码逐字相等，
    子进程能同时验 stdout 字节与 stderr 字节。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 附录 D.2 / D.3 / D.8 R-1。

副作用：在 `data/tmp/test_cli_json_failure/<uuid12>/` 下建临时目录与临时库，
        用例结束即删；不碰真实 `data/stockgroup.db`、`data/outputs/`、`data/collect/`。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from stockgroup import config
from stockgroup.cli import commands as cli_commands
from stockgroup.cli import main as cli_main
from stockgroup.data import contracts, db

# 仓库根：本文件在 tests/unit/ 下，向上两级
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# vendor 目录：子进程靠它找 pytest 等第三方依赖
VENDOR_DIR: Path = REPO_ROOT / "vendor"

# 项目解释器（3.12.14）：裸 python 是 3.15.2，vendor 轮子是 cp312，必须用这个
PY_EXE: str = (
    "D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
)

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区 ACL 限制
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_cli_json_failure"

# 种子 SQL：与 test_settle_orders / test_settle_buys 同一份 2026-12-04 样本
SEED_FILE: Path = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"

# 四字段失败 JSON 的固定键序（契约附录 D.2）：既验集合齐全，也验键序
FAILURE_KEYS: tuple[str, ...] = ("ok", "code", "message", "exit_code")

# 种子交易日：与 settle-buys 的 as_of 一致
AS_OF: str = "2026-12-04"

# 落库四表的固定顺序，快照逐项比对用
FOUR_TABLES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")

# 坏计划内容：缺 qty / price_cents / cost_total_cents / fee_cents / tax_cents / trade_date，
# 触发 `settle_buys.validate_plan` 的 GateFailure（退 2）
BAD_PLAN: str = '[{"code": "600036", "name": "x"}]\n'

# 坏计划缺键的完整原文（契约 §2.3.2），逐字比对用
BAD_PLAN_MESSAGE: str = (
    "门禁失败：--plan 第 1 个元素缺必填键 "
    "['qty', 'price_cents', 'cost_total_cents', 'fee_cents', 'tax_cents', 'trade_date']"
    "（契约 §2.3.2）"
)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_cli_json_failure/` 下建 `<uuid12>` 子目录，避开系统
        临时区 ACL 限制；目录名一次性，避免并发 pytest 互删。
    参数：无。
    返回：已创建的空目录路径。
    异常：目录创建失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建并最终删除 `CASE_ROOT/<uuid12>` 这一个目录。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _subprocess_env() -> dict[str, str]:
    """给出子进程环境变量，保证它找得到 `stockgroup` 与 vendor 依赖。

    功能：`os.environ.copy()` 打底（Windows 缺 SYSTEMROOT 会让 ssl 初始化失败），
        再把仓库根与 vendor 绝对路径拼进 PYTHONPATH，输出统一 UTF-8。
    参数：无。
    返回：环境变量字典。
    异常：无。
    副作用：无（只读 os.environ 副本）。
    """
    env = os.environ.copy()
    pieces = [str(REPO_ROOT), str(VENDOR_DIR)]
    inherited = env.get("PYTHONPATH", "")
    if inherited:
        pieces.append(inherited)
    env["PYTHONPATH"] = os.pathsep.join(pieces)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_cli(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    """起子进程跑一次真实 CLI（`python -m stockgroup ...`）。

    功能：UTF-8 回读 stdout/stderr，不抛异常，真实退出码由 `returncode` 给出。
    参数：
        arguments: 子命令与参数列表（不含 `-m stockgroup`）。
    返回：`CompletedProcess`，含 `returncode` / `stdout` / `stderr`。
    异常：无（子进程失败也返回结果对象）。
    副作用：启动一个子进程；只跑失败路径，不写生产库与产物。
    """
    return subprocess.run(
        [PY_EXE, "-m", "stockgroup", *arguments],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_subprocess_env(),
        timeout=300,
        check=False,
    )


def _single_line_json(stdout: str) -> dict[str, object]:
    """把「恰好一行」的 stdout 解成字典，并断言它确实是单行。

    功能：先断言非空行数为 1，再 `json.loads`；两步分开便于失败时定位。
    参数：
        stdout: 子进程的标准输出全文。
    返回：解析后的字典。
    异常：行数不为 1 或不是合法 JSON 即 AssertionError。
    副作用：无。
    """
    lines = [line for line in stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"stdout 应恰好一行，实际 {len(lines)} 行：{stdout!r}"
    payload = json.loads(lines[0])
    assert isinstance(payload, dict), (
        f"stdout 应是 JSON 对象，实际 {type(payload).__name__}"
    )
    return payload


def _assert_failure_json(
    result: subprocess.CompletedProcess[str],
    code: str,
    exit_code: int,
    message_prefix: str,
) -> dict[str, object]:
    """断言一次子进程运行符合 `--json` 失败形态四字段约定。

    功能：退出码等于预期且等于 JSON 的 `exit_code`；stdout 恰好一行、键序为
        ok/code/message/exit_code、`ok is False`、`code` 与 `message` 前缀匹配；
        stderr 必须是 0 字节（失败信息不许只放在 stderr）。
    参数：
        result: 子进程结果。
        code: 期望的失败码。
        exit_code: 期望的进程退出码。
        message_prefix: `message` 期望前缀（中文原文）。
    返回：解析后的字典。
    异常：任一断言不成立即 AssertionError。
    副作用：无。
    """
    assert result.returncode == exit_code, (
        f"退出码应为 {exit_code}，实际 {result.returncode}；stderr={result.stderr!r}"
    )
    payload = _single_line_json(result.stdout)
    assert list(payload) == list(FAILURE_KEYS), (
        f"四字段键序应为 {list(FAILURE_KEYS)}，实际 {list(payload)}"
    )
    assert payload["ok"] is False, f"ok 应为 false，实际 {payload['ok']!r}"
    assert payload["code"] == code, f"code 应为 {code}，实际 {payload['code']!r}"
    assert isinstance(payload["message"], str) and payload["message"].startswith(
        message_prefix
    ), f"message 应以 {message_prefix!r} 开头，实际 {payload['message']!r}"
    assert payload["exit_code"] == exit_code, (
        f"exit_code 应为 {exit_code}，实际 {payload['exit_code']!r}"
    )
    assert payload["exit_code"] == result.returncode, (
        "JSON 的 exit_code 与进程退出码必须相等"
    )
    assert result.stderr == "", f"json 模式下 stderr 必须为空，实际 {result.stderr!r}"
    return payload


def _assert_text_failure(
    result: subprocess.CompletedProcess[str], exit_code: int, stderr_prefix: str
) -> None:
    """断言一次子进程运行符合文本模式失败约定（stdout 0 字节、stderr 一行中文）。

    功能：防回归——补齐前文本模式就是 stderr 一行 `<前缀>：<原文>`、stdout 空。
    参数：
        result: 子进程结果。
        exit_code: 期望的进程退出码。
        stderr_prefix: stderr 首行期望前缀。
    返回：无。
    异常：任一断言不成立即 AssertionError。
    副作用：无。
    """
    assert result.returncode == exit_code, (
        f"退出码应为 {exit_code}，实际 {result.returncode}；stderr={result.stderr!r}"
    )
    assert result.stdout == "", f"文本模式 stdout 必须 0 字节，实际 {result.stdout!r}"
    lines = result.stderr.splitlines()
    assert len(lines) == 1, (
        f"文本模式 stderr 应恰好一行，实际 {len(lines)} 行：{result.stderr!r}"
    )
    assert lines[0].startswith(stderr_prefix), (
        f"stderr 应以 {stderr_prefix!r} 开头，实际 {lines[0]!r}"
    )


def _build_seed(db_path: Path) -> None:
    """在指定路径建库、跑生产迁移、灌入 2026-12-04 种子并清空 caliber。

    功能：复用生产 `db.connect` / `db.apply_migrations`；清空 caliber 避免
        迁移 004 自带的口径行干扰本文件用例。
    参数：
        db_path: 目标库文件路径（父目录须已存在）。
    返回：无。
    异常：迁移或种子执行失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建库文件与 `-wal`/`-shm` 旁文件，并写入种子数据。
    """
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
        conn.executescript(SEED_FILE.read_text(encoding="utf-8"))
        conn.execute("DELETE FROM caliber")
        conn.commit()
    finally:
        conn.close()


def _snapshot(db_path: Path) -> tuple[list[int], int]:
    """取四表行数与 rightlong 的现金，作为「是否被写」的客观判据。

    功能：失败路径不许留下半截写入，跑前跑后逐项相等才算零写入。
    参数：
        db_path: 库路径。
    返回：`(四表行数列表, cash_cents)`。
    异常：表不存在时抛出（迁移没跑），不吞。
    副作用：只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        counts = [
            int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
            for table in FOUR_TABLES
        ]
        cash = int(
            conn.execute(
                "SELECT cash_cents FROM account WHERE id = ?", ("rightlong",)
            ).fetchone()[0]
        )
    finally:
        conn.close()
    return counts, cash


def _relative_text(path: Path) -> str:
    """把仓库内路径转成 `_display_path` 同形的相对路径字符串。

    功能：期望消息里要带 `_display_path` 给出的相对路径（Windows 反斜杠），
        用例自己算一份，不从被测输出里截取。
    参数：
        path: 仓库内的绝对路径。
    返回：相对仓库根的路径字符串。
    异常：路径不在仓库内时 `ValueError` 上抛。
    副作用：无。
    """
    return str(path.resolve().relative_to(REPO_ROOT.resolve()))


# ------------------------------------------------------------ UsageError（退 1）


def test_usage_error_settle_buys_missing_plan_json_and_text(case_dir: Path) -> None:
    """`settle-buys` 缺 --plan 文件：`--json` 退 1 出 usage_error，文本模式退 1 打 stderr。

    功能：`load_plan_file` 抛 `UsageError`，由 handler 冒出到 `_dispatch_known`；
        钉住 `--json` 下 stdout 一行四字段 JSON、stderr 空，文本模式 stdout 0 字节。
    参数：
        case_dir: 用例临时目录（缺失计划放在它下面，确保文件不存在）。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：起两个子进程；缺失文件不会因此被创建。
    """
    missing = case_dir / "no_such_plan.json"
    expected_message = f"用法错误：--plan 文件不存在：{_relative_text(missing)}"

    json_result = _run_cli(
        ["settle-buys", "right", AS_OF, "--plan", str(missing), "--json"]
    )
    payload = _assert_failure_json(
        json_result, "usage_error", 1, "用法错误：--plan 文件不存在："
    )
    assert payload["message"] == expected_message, (
        f"message 应为 {expected_message!r}，实际 {payload['message']!r}"
    )

    text_result = _run_cli(["settle-buys", "right", AS_OF, "--plan", str(missing)])
    _assert_text_failure(text_result, 1, "用法错误：--plan 文件不存在：")
    assert text_result.stderr.rstrip("\n") == expected_message, (
        f"文本模式 stderr 应为 {expected_message!r}，实际 {text_result.stderr!r}"
    )
    assert not missing.exists(), "失败路径不得顺手建出计划文件"


# --------------------------------------------------------- DataMissingError（退 3）


def test_data_missing_k1_json_and_text(case_dir: Path) -> None:
    """`k1` 缺库：`--json` 退 3 出 data_missing，文本模式退 3 打 stderr。

    功能：`run_k1` 在 `_run_all` 里抛 `DataMissingError`；钉住 `_dispatch_known`
        翻成 data_missing/3 的 JSON 与文本两条出口，且不得建出缺的库文件。
    参数：
        case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：起两个子进程；只读 `data/collect` 的目录存在性，不写它。
    """
    missing_db = case_dir / "none.db"
    expected_message = (
        f"数据缺失：数据库文件不存在：{_relative_text(missing_db)}，请先执行 init"
    )

    json_result = _run_cli(
        [
            "k1",
            "--db",
            str(missing_db),
            "--src",
            "data/collect",
            "--no-ingest",
            "--json",
        ]
    )
    payload = _assert_failure_json(
        json_result, "data_missing", 3, "数据缺失：数据库文件不存在："
    )
    assert payload["message"] == expected_message, (
        f"message 应为 {expected_message!r}，实际 {payload['message']!r}"
    )

    text_result = _run_cli(
        ["k1", "--db", str(missing_db), "--src", "data/collect", "--no-ingest"]
    )
    _assert_text_failure(text_result, 3, "数据缺失：数据库文件不存在：")
    assert text_result.stderr.rstrip("\n") == expected_message, (
        f"文本模式 stderr 应为 {expected_message!r}，实际 {text_result.stderr!r}"
    )
    assert not missing_db.exists(), "缺库路径不得被顺手建出来"


def test_data_missing_trader_json_and_text(case_dir: Path) -> None:
    """`trader` 缺库：`--json` 退 3 出 data_missing，文本模式退 3 打 stderr。

    功能：与 k1 不同入口（`trader_run.run_trader` 自己的库存在性校验），
        证明映射在分发层而不是某条命令特判。
    参数：
        case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：起两个子进程；不写库。
    """
    missing_db = case_dir / "none.db"

    json_result = _run_cli(
        ["trader", "rightlong", "2026-12-11", "--db", str(missing_db), "--json"]
    )
    _assert_failure_json(json_result, "data_missing", 3, "数据缺失：数据库文件不存在：")

    text_result = _run_cli(
        ["trader", "rightlong", "2026-12-11", "--db", str(missing_db)]
    )
    _assert_text_failure(text_result, 3, "数据缺失：数据库文件不存在：")
    assert not missing_db.exists(), "缺库路径不得被顺手建出来"


def test_data_missing_check_json_and_text(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`check` 缺派生层目录：`--json` 退 3 出 data_missing，文本模式退 3 打 stderr。

    功能：`cmd_check` 在 `run_check` 之前校验生效的派生层根目录；用 monkeypatch
        把它指向不存在的临时目录，进程内调 `cli_main` 验两条出口。
        **两个常量必须一起改**：`config.hub_root()` 在 hub=program 下取
        `DATA_HUB_BUILT_DIR`、在 hub=legacy 下取 `DATA_HUB_DIR`，只改后者会让
        hub=program 时仍去读真实 `data/hub`（那里只有 20261222/20261223 两天份），
        用例结果就随「本机建过哪几天」飘。
    参数：
        case_dir: 用例临时目录。
        monkeypatch: pytest 夹具（改两个派生层根目录常量）。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：在 case_dir 下建一个空派生层目录。
    """
    no_hub = case_dir / "no_hub_dir"
    monkeypatch.setattr(config, "DATA_HUB_DIR", no_hub)
    monkeypatch.setattr(config, "DATA_HUB_BUILT_DIR", no_hub)
    expected_message = f"数据缺失：派生层源目录不存在：{no_hub}"

    capsys.readouterr()
    assert cli_main(["check", AS_OF, "--json"]) == 3
    captured = capsys.readouterr()
    payload = _single_line_json(captured.out)
    assert list(payload) == list(FAILURE_KEYS), f"四字段键序不符：{list(payload)}"
    assert payload["ok"] is False
    assert payload["code"] == "data_missing"
    assert payload["message"] == expected_message, (
        f"message 应为 {expected_message!r}，实际 {payload['message']!r}"
    )
    assert payload["exit_code"] == 3
    assert captured.err == "", f"json 模式下 stderr 必须为空，实际 {captured.err!r}"

    assert cli_main(["check", AS_OF]) == 3
    captured = capsys.readouterr()
    assert captured.out == "", f"文本模式 stdout 必须 0 字节，实际 {captured.out!r}"
    assert captured.err.rstrip("\n") == expected_message, (
        f"文本模式 stderr 不符：{captured.err!r}"
    )

    # 第二段：目录在、当日份没造齐——属「数据在但不对」，退 2 而不是退 3
    partial_hub = case_dir / "partial_hub"
    compact = AS_OF.replace("-", "")
    pool_dir = partial_hub / "标的池"
    pool_dir.mkdir(parents=True)
    (pool_dir / f"universe_{compact}.csv").write_text(
        ",".join(contracts.UNIVERSE_DAILY_COLUMNS) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    monkeypatch.setattr(config, "DATA_HUB_DIR", partial_hub)
    monkeypatch.setattr(config, "DATA_HUB_BUILT_DIR", partial_hub)

    capsys.readouterr()
    assert cli_main(["check", AS_OF, "--json"]) == 2
    captured = capsys.readouterr()
    partial_payload = _single_line_json(captured.out)
    assert partial_payload["ok"] is False
    assert partial_payload["code"] == "gate_failure"
    assert partial_payload["exit_code"] == 2
    assert int(cast("int", partial_payload["fail"])) >= 1, (
        f"缺当日份必须记 FAIL：{partial_payload!r}"
    )
    details_text = " ".join(
        str(item.get("message", ""))
        for item in cast("list[dict[str, Any]]", partial_payload["details"])
    )
    # 只在沙箱里造了标的池当日份，故意缺的收盘快照当日份必须被点名
    assert f"snapshot_{compact}.csv" in details_text, (
        f"应点名缺 snapshot_{compact}.csv：{details_text!r}"
    )


# ----------------------------------------------------------- GateFailure（退 2）


def test_gate_failure_settle_buys_bad_plan_json_and_text(case_dir: Path) -> None:
    """`settle-buys` 坏计划：`--json` 退 2 出 gate_failure，文本模式退 2，库零写入。

    功能：`validate_plan` 对缺必填键的计划抛 `GateFailure`；钉住四字段 JSON 与
        文本两条出口，并断言四表行数与现金跑前跑后相等（失败不落库）。
    参数：
        case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建临时种子库与坏计划文件；起两个子进程（均失败，不写库）。
    """
    db_path = case_dir / "seed.db"
    _build_seed(db_path)
    bad_plan = case_dir / "bad_plan.json"
    bad_plan.write_text(BAD_PLAN, encoding="utf-8", newline="\n")
    before = _snapshot(db_path)

    json_result = _run_cli(
        [
            "settle-buys",
            "right",
            AS_OF,
            "--plan",
            str(bad_plan),
            "--db",
            str(db_path),
            "--json",
        ]
    )
    payload = _assert_failure_json(
        json_result, "gate_failure", 2, "门禁失败：--plan 第 1 个元素缺必填键"
    )
    assert payload["message"] == BAD_PLAN_MESSAGE, (
        f"message 应为 {BAD_PLAN_MESSAGE!r}，实际 {payload['message']!r}"
    )
    assert _snapshot(db_path) == before, (
        f"json 失败路径写了库：跑前 {before} 跑后 {_snapshot(db_path)}"
    )

    text_result = _run_cli(
        ["settle-buys", "right", AS_OF, "--plan", str(bad_plan), "--db", str(db_path)]
    )
    _assert_text_failure(text_result, 2, "门禁失败：--plan 第 1 个元素缺必填键")
    assert text_result.stderr.rstrip("\n") == BAD_PLAN_MESSAGE, (
        f"文本模式 stderr 应为 {BAD_PLAN_MESSAGE!r}，实际 {text_result.stderr!r}"
    )
    assert _snapshot(db_path) == before, (
        f"文本失败路径写了库：跑前 {before} 跑后 {_snapshot(db_path)}"
    )


# --------------------------------------------------------- MigrationError（退 2）


def test_migration_error_init_json_and_text(case_dir: Path) -> None:
    """`init` 遇到契约外用户表：`--json` 退 2 出 migration_error，文本模式退 2。

    功能：`_verify_schema` 抛 `db.MigrationError`；钉住 `_dispatch_known` 的
        migration_error/2 分支两条出口。
    参数：
        case_dir: 用例临时目录。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：建临时库并加一张残留表 `t_residue`；起两个子进程（均失败）。
    """
    db_path = case_dir / "extra_table.db"
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn, config.MIGRATIONS_DIR)
        conn.execute("CREATE TABLE t_residue (x INTEGER)")
        conn.commit()
    finally:
        conn.close()

    json_result = _run_cli(["init", "--db", str(db_path), "--json"])
    payload = _assert_failure_json(
        json_result,
        "migration_error",
        2,
        "迁移失败：库内存在契约之外的用户表：t_residue",
    )
    assert "（期望只有" in str(payload["message"]), (
        f"message 应带期望表清单，实际 {payload['message']!r}"
    )

    text_result = _run_cli(["init", "--db", str(db_path)])
    _assert_text_failure(
        text_result, 2, "迁移失败：库内存在契约之外的用户表：t_residue"
    )


# ------------------------------------------------------- NotImplementedError（退 1）


def test_not_implemented_switches_json_and_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`switches` 处理函数抛 `NotImplementedError`：`--json` 退 1 出 not_implemented，文本模式退 1。

    功能：真实 CLI 已无未实现子命令，故把 `commands.cmd_switches` 换成抛
        `NotImplementedError` 的替身（`build_parser` 每次调用都重新取 handler），
        进程内调 `cli_main` 验 `_dispatch_known` 的 not_implemented/1 分支。
    参数：
        monkeypatch: pytest 夹具（替换处理函数）。
        capsys: 输出捕获。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：无（不写盘）。
    """

    def _boom(namespace: object) -> int:
        """替身处理函数：一被调用就抛 `NotImplementedError`。"""
        raise NotImplementedError("W247 注入未实现")

    monkeypatch.setattr(cli_commands, "cmd_switches", _boom)

    capsys.readouterr()
    assert cli_main(["switches", "--json"]) == 1
    captured = capsys.readouterr()
    payload = _single_line_json(captured.out)
    assert list(payload) == list(FAILURE_KEYS), f"四字段键序不符：{list(payload)}"
    assert payload["ok"] is False
    assert payload["code"] == "not_implemented"
    assert payload["message"] == "尚未实现：W247 注入未实现"
    assert payload["exit_code"] == 1
    assert captured.err == "", f"json 模式下 stderr 必须为空，实际 {captured.err!r}"

    assert cli_main(["switches"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "", f"文本模式 stdout 必须 0 字节，实际 {captured.out!r}"
    assert captured.err == "尚未实现：W247 注入未实现\n", (
        f"文本模式 stderr 不符：{captured.err!r}"
    )


# ------------------------------------------------ collect 自带失败路径不得回退


def test_collect_json_failure_path_unchanged() -> None:
    """`collect` 自带失败路径：`--json` 仍是一行 JSON、文本模式仍带 `[collect]` 前缀。

    功能：`cmd_collect` 自己捕获异常走 `_emit_collect_failure`，不经过
        `_dispatch_known`；本用例确保分发层改动没有把它改回 stderr 中文或丢字段。
        用「--out 指向只读区」触发 UsageError，守卫在 mkdir 之前就抛出，不写盘。
    参数：无。
    返回：无（断言）。
    异常：断言失败即 AssertionError。
    副作用：起两个子进程；只读区判定在写盘前抛出，不建目录、不写文件。
    """
    readonly_out = str(config.BOT_ROOT)

    json_result = _run_cli(["collect", AS_OF, "--out", readonly_out, "--json"])
    payload = _assert_failure_json(
        json_result, "usage_error", 1, "落盘目录不得指向只读区"
    )
    assert "请用本仓库 data/ 下的路径" in str(payload["message"])

    text_result = _run_cli(["collect", AS_OF, "--out", readonly_out])
    _assert_text_failure(text_result, 1, "[collect] 落盘目录不得指向只读区")

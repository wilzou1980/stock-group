"""`ingest-hub` 目标库解析：`--hub-db` / `--db` / 缺省派生层库 三档优先级。

功能：把 W188 的目标库选择规则钉成回归防线。规则来自
      `contracts/cli-contracts.md:839`（`--db` 与 `--hub-db` 都可单独指定）与
      §命令 11「双库前提」（派生层数据落 `data/stockgroup_hub.db`），外加一条
      向后兼容：2026-12-12 之前本命令只有 `--db`，历史调用（如
      `ingest-hub --db tmp/rebuild_test.db`）必须继续灌到那个库，不得被静默
      改道去写生产派生层库。

为什么不用 pytest 的 `tmp_path`：本机 pytest 的 basetemp 落在系统临时区，该目录
被当前沙箱 ACL 拒绝访问（`PermissionError: [WinError 5]`），会在用例建立阶段
直接 ERROR。因此用例自建临时目录到仓库 `data/tmp/` 下（已 gitignore），用后删除。

问「写进哪个库」的方式是**真看磁盘**：用例替换掉读 `data_hub` 的
`ingest_range`（那是 2209 行的数据读取逻辑，与本单无关），但目标库连接、建表校验、
写库、落盘全部走真实实现，最后用 `sqlite3` 打开目标文件确认那一行在、其余候选
文件不在——只在 `_resolve_ingest_hub_db` 上做返回值断言是不够的，函数改对了而
调用点没用它，返回值断言照样全绿。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md:839`、§命令 11；
      `docs/规范/代码编写规范_20261204.md` §2.4（函数说明与中文注释）。

副作用：在 `data/tmp/test_ingest_hub_db_target/` 下建临时目录与临时库，
        测试结束即删除；不碰真实 `data_hub`、不碰生产派生层库。
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.cli import commands
from stockgroup.cli import main as cli_main
from stockgroup.data import ingest_hub

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区的 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_ingest_hub_db_target"
)

# 写入标记：每一次假灌库都往 `ingest_gap` 塞这一行，事后按它认库
PROBE_DETAIL: str = "w188_target_probe"

# 区间取两个合法紧凑日期，只为过 `parse_date` 与 `--from <= --to` 校验
DATE_FROM: str = "20261106"
DATE_TO: str = "20261204"


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：
        在 `data/tmp/test_ingest_hub_db_target/` 下建 `<uuid12>` 子目录，避开系统
        临时区的 ACL 限制（本机 pytest basetemp 在系统临时区，被沙箱拒绝访问）。

        目录名必须是一次性 uuid、不是固定名字：两个 pytest 进程同时跑同一文件时
        （组里天天发生），固定目录名会让后起的进程 `rmtree` 掉先起进程正在用的库，
        实测报 `9 errors` / `FileExistsError`；uuid 后两进程各用各的目录，互不干扰。
        **前缀一律不删**——删 `CASE_ROOT` 本身会连累别人的目录。
        正例见 `tests/unit/test_check.py:83`。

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


@pytest.fixture()
def hub_source(case_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把 `config.DATA_HUB_DIR` 指向一个空的临时源目录。

    功能：`cmd_ingest_hub` 会先查源目录是否存在，不存在就抛 `DataMissingError`。
          本单测的不是源目录校验，故造一个空目录让流程往下走到目标库解析。
    参数：
        case_dir: 用例独占目录。
        monkeypatch: 自动还原 `config.DATA_HUB_DIR`。
    返回：临时源目录路径。
    异常：无。
    副作用：创建目录；改模块级常量（monkeypatch 保证还原）。
    """
    source = case_dir / "data_hub"
    source.mkdir()
    monkeypatch.setattr(config, "DATA_HUB_DIR", source)
    return source


@pytest.fixture(autouse=True)
def isolate_default_paths(case_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把两个缺省库路径都指到临时目录，任何用例都碰不到生产库。

    功能：`config.DB_PATH` 与 `config.HUB_DB_PATH` 是本命令的两个候选缺省值。用例里
          有「没写进另一个库」这类断言；只要有一个缺省路径还指着 `data/` 下的真库，
          实现写错时就会真的把行写进生产库（2026-12-12 实测发生过一次：变异版本把
          探针写进了 `data/stockgroup.db`，事后手工删除）。故此处把两个缺省路径一并
          改到临时目录，断言的对象就全都是临时文件。

    参数：
        case_dir: 用例独占目录。
        monkeypatch: 自动还原两个模块级常量。
    返回：无。
    异常：无。
    副作用：改 `config.DB_PATH` 与 `config.HUB_DB_PATH`（monkeypatch 保证还原）。
    """
    monkeypatch.setattr(config, "DB_PATH", case_dir / "default_market.db")
    monkeypatch.setattr(config, "HUB_DB_PATH", case_dir / "default_hub.db")


def _init_db(db_path: Path) -> None:
    """按契约建库建表（`ingest_gap` 等 24 张表由 `init` 建，不是 `ingest-hub` 建的）。

    功能：调用真实 `init` 子命令完成迁移，让后续的 `_require_hub_tables` 能过。
    参数：
        db_path: 目标库路径。
    返回：无。
    异常：建库失败即断言失败（前置条件被破坏）。
    副作用：创建库文件与全部业务表。
    """
    assert cli_main(["init", "--db", str(db_path)]) == 0


def _stub_ingest_range(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """把 `ingest_range` 换成「往当前连接写一行探针并返回固定统计」的假实现。

    功能：本单只验目标库选择，不验数据读取。假实现只替换读 `data_hub` 的那步，
          仍用真实连接写真实表，故「写进了哪个库文件」由磁盘决定，不由桩决定。
          同时把每次调用收到的库文件路径记进返回的列表，供用例核对调用次数与顺序。
    参数：
        monkeypatch: 自动还原 `ingest_hub.ingest_range`。
    返回：
        调用记录列表，每调用一次追加一个库文件路径字符串。
    异常：无。
    副作用：改 `stockgroup.data.ingest_hub.ingest_range`（monkeypatch 保证还原）。
    """
    calls: list[str] = []

    def fake_ingest_range(
        conn: sqlite3.Connection, date_from: object, date_to: object
    ) -> ingest_hub.HubIngestStat:
        """假灌库：写一行探针到 `ingest_gap`，返回全零以外的可识别统计。

        功能：让 `cmd_ingest_hub` 的打印与退出码路径照常走完，同时在目标库里留下
              可事后查证的痕迹。
        参数：
            conn: `cmd_ingest_hub` 已连好的目标库连接。
            date_from: 区间起点，本桩不校验。
            date_to: 区间终点，本桩不校验。
        返回：一个各字段都为 0 的 `HubIngestStat`。
        异常：`sqlite3.Error` 由真实写入抛出，本桩不吞。
        副作用：向目标库 `ingest_gap` 插一行；记录调用时连的是哪个库文件。
        """
        # 从连接的库里反查文件名：这是唯一能证明「真的连到那个库」的证据
        row = conn.execute("PRAGMA database_list").fetchone()
        calls.append(str(row[2]))
        conn.execute(
            "INSERT INTO ingest_gap (as_of, dataset, missing_reason, detail,"
            " detected_by, created_at, updated_at)"
            " VALUES ('2026-11-06', 'universe', 'no_source', ?, 'hub_file',"
            " '2026-12-12 00:00:00', '2026-12-12 00:00:00')",
            (PROBE_DETAIL,),
        )
        conn.commit()
        return ingest_hub.HubIngestStat()

    monkeypatch.setattr(ingest_hub, "ingest_range", fake_ingest_range)
    return calls


def _probe_hits(db_path: Path) -> int:
    """数出某个库文件里有多少行探针。

    功能：直接开库查 `detail = PROBE_DETAIL` 的行数，作为「写进了这个库」的硬证据。
    参数：
        db_path: 目标库路径（不存在时返回 0）。
    返回：探针行数。
    异常：库文件损坏时由 sqlite3 抛出。
    副作用：只读打开库文件（`mode=ro`，不会建旁文件、不改一行）。
    """
    if not db_path.is_file():
        return 0
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        found = conn.execute(
            "SELECT COUNT(*) FROM ingest_gap WHERE detail = ?", (PROBE_DETAIL,)
        ).fetchone()
    finally:
        conn.close()
    return int(found[0]) if found else 0


def _run_ingest_hub(*extra: str) -> int:
    """以真实 CLI 入口执行一次 `ingest-hub`，返回退出码。

    功能：走 `cli_main` 全链路（参数解析 → 分发 → 异常翻退出码），测的是用户
          实际拿到的退出码，而不是内部函数的返回值。
    参数：
        *extra: `ingest-hub` 之后的额外参数（`--hub-db` / `--db`）。
    返回：进程退出码。
    异常：无（项目异常都在 `cli_main` 内被翻成退出码）。
    副作用：写库；向标准输出/错误打印文本。
    """
    return cli_main(["ingest-hub", "--from", DATE_FROM, "--to", DATE_TO, *extra])


def test_only_hub_db_writes_that_db(
    case_dir: Path, hub_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只给 `--hub-db` 时，数据必须写进该库，且不碰 `--db` 缺省行情层库。

    功能：`--hub-db` 是契约新增的目标库开关，优先级最高。
    参数：
        case_dir: 用例独占目录。
        hub_source: 临时 `data_hub` 源目录。
        monkeypatch: 自动还原改动的全局与模块属性。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：建临时库、写库、删除临时目录（由 fixture 收尾）。
    """
    hub_db = case_dir / "hub_given.db"
    _init_db(hub_db)
    calls = _stub_ingest_range(monkeypatch)

    assert _run_ingest_hub("--hub-db", str(hub_db)) == 0

    assert len(calls) == 1, "ingest_range 应当恰好被调用一次"
    assert Path(calls[0]).resolve() == hub_db.resolve(), (
        f"连接落到了 {calls[0]}，应写 --hub-db 指定的 {hub_db}"
    )
    assert _probe_hits(hub_db) == 1, "探针必须落在 --hub-db 指定的库里"
    assert _probe_hits(config.DB_PATH) == 0, "不许写进缺省行情层库 data/stockgroup.db"


def test_only_db_writes_that_db_for_backward_compat(
    case_dir: Path, hub_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只给 `--db` 时，数据必须写进该库（向后兼容，不许静默改道）。

    功能：2026-12-12 之前本命令只有 `--db`，历史调用靠它指定灌库目标。若实现改成
          只认 `--hub-db`，这些调用会被静默改去写生产派生层库——那是事故，不是重构。
    参数：
        case_dir: 用例独占目录。
        hub_source: 临时 `data_hub` 源目录。
        monkeypatch: 自动还原改动的全局与模块属性。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：建临时库、写库、删除临时目录（由 fixture 收尾）。
    """
    legacy_db = case_dir / "legacy_db.db"
    _init_db(legacy_db)
    calls = _stub_ingest_range(monkeypatch)

    assert _run_ingest_hub("--db", str(legacy_db)) == 0

    assert len(calls) == 1, "ingest_range 应当恰好被调用一次"
    assert Path(calls[0]).resolve() == legacy_db.resolve(), (
        f"连接落到了 {calls[0]}，应写 --db 指定的 {legacy_db}"
    )
    assert _probe_hits(legacy_db) == 1, "探针必须落在 --db 指定的库里"
    assert _probe_hits(config.HUB_DB_PATH) == 0, "只给 --db 时不许写生产派生层库"


def test_no_option_writes_default_hub_db(
    case_dir: Path, hub_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两者都不给时，数据必须写进 `config.HUB_DB_PATH` 的缺省派生层库。

    功能：本命令的目标库缺省已由行情层库改为派生层库，这是 W188 的核心变更。
    参数：
        case_dir: 用例独占目录。
        hub_source: 临时 `data_hub` 源目录。
        monkeypatch: 把 `config.HUB_DB_PATH` 改到临时目录，绝不真写生产库。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：把 `config.HUB_DB_PATH` 指到临时路径；建临时库、写库、删除临时目录。
    """
    default_db = case_dir / "stockgroup_hub.db"
    _init_db(default_db)
    # 缺省路径改到临时目录：用例不许碰真的 data/stockgroup_hub.db
    monkeypatch.setattr(config, "HUB_DB_PATH", default_db)
    calls = _stub_ingest_range(monkeypatch)

    assert _run_ingest_hub() == 0

    assert len(calls) == 1, "ingest_range 应当恰好被调用一次"
    assert Path(calls[0]).resolve() == default_db.resolve(), (
        f"连接落到了 {calls[0]}，应写缺省派生层库 {default_db}"
    )
    assert _probe_hits(default_db) == 1, "探针必须落在缺省派生层库里"
    assert _probe_hits(config.DB_PATH) == 0, "不许退回行情层库 data/stockgroup.db"


def test_hub_db_wins_over_db(
    case_dir: Path, hub_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两个都给时 `--hub-db` 优先，`--db` 指定的库一行不写。

    功能：优先级必须是 `--hub-db` > `--db`，否则「两个都能单独指定」在同时给出时
          没有确定语义，同一命令可能落到两个不同库。
    参数：
        case_dir: 用例独占目录。
        hub_source: 临时 `data_hub` 源目录。
        monkeypatch: 自动还原改动的模块属性。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：建两个临时库、写库、删除临时目录（由 fixture 收尾）。
    """
    hub_db = case_dir / "winner_hub.db"
    other_db = case_dir / "loser_db.db"
    _init_db(hub_db)
    _init_db(other_db)
    calls = _stub_ingest_range(monkeypatch)

    assert _run_ingest_hub("--db", str(other_db), "--hub-db", str(hub_db)) == 0

    assert len(calls) == 1, "ingest_range 应当恰好被调用一次"
    assert Path(calls[0]).resolve() == hub_db.resolve(), (
        f"连接落到了 {calls[0]}，两个都给时应写 --hub-db 的 {hub_db}"
    )
    assert _probe_hits(hub_db) == 1, "探针必须落在 --hub-db 指定的库里"
    assert _probe_hits(other_db) == 0, "同时给出时 --db 的库一行都不许写"


def test_resolve_tolerates_namespace_without_the_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """命名空间缺 `hub_db` / `db` 两个属性时，解析函数不得抛 `AttributeError`。

    功能：`argparse` 的命名空间在多命令共用 `_add_common_options` 时属性并不总是
          齐全，用 `getattr` 取值才稳；直接 `args.hub_db` 会在缺属性时崩。
    参数：
        monkeypatch: 把 `config.HUB_DB_PATH` 改到临时值，便于断言。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：改 `config.HUB_DB_PATH`（monkeypatch 保证还原）。
    """
    fallback = CASE_ROOT / "fallback_hub.db"
    monkeypatch.setattr(config, "HUB_DB_PATH", fallback)

    resolved = commands._resolve_ingest_hub_db(argparse.Namespace())

    assert resolved == fallback, "两个属性都缺时应退回 config.HUB_DB_PATH"


def test_resolve_prefers_hub_db_over_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """纯函数层也守一遍优先级，避免只靠端到端用例定位不到是哪一档错了。

    功能：三档优先级的最小断言，失败时能立刻指出是优先级写反还是调用点没接。
    参数：
        monkeypatch: 把 `config.HUB_DB_PATH` 改到一个可区分的路径。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：改 `config.HUB_DB_PATH`（monkeypatch 保证还原）。
    """
    monkeypatch.setattr(config, "HUB_DB_PATH", CASE_ROOT / "should_not_be_used.db")

    both = commands._resolve_ingest_hub_db(
        argparse.Namespace(hub_db="/tmp/hub.db", db="/tmp/db.db")
    )
    assert both == Path("/tmp/hub.db"), "两个都给时应取 --hub-db"

    only_db = commands._resolve_ingest_hub_db(
        argparse.Namespace(hub_db=None, db="/tmp/db.db")
    )
    assert only_db == Path("/tmp/db.db"), "只给 --db 时应取 --db（向后兼容）"

    neither = commands._resolve_ingest_hub_db(argparse.Namespace(hub_db=None, db=None))
    assert neither == CASE_ROOT / "should_not_be_used.db", (
        "两者都没给时应取缺省派生层库"
    )

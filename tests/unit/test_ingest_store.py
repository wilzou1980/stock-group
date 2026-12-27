"""`bar` 表入库层与 `ingest` 命令的回归用例。

功能：把 W31 独立审计报出的三处缺陷钉成回归防线——
      ① `ingest <date> --full` 的 DELETE 与 INSERT 必须同事务，坏表头时整批回滚
      ② 未 `init` 时 `ingest` 必须抛 `DataMissingError`（退出码 3）而非裸
         `OperationalError` 崩 traceback
      ③ `--all` 与 `--full` 同时给出必须抛 `UsageError`（退出码 1），不许静默
         丢掉 `--full`
      另覆盖 `--full` 的删除边界、价格刷新、UPSERT 后 `created_at` 不被覆盖，
      以及元转分的 ROUND_HALF_UP 分歧值。

为什么不用 pytest 的 `tmp_path`：本机 pytest 的 basetemp 落在系统临时区，
该目录被当前沙箱 ACL 拒绝访问（`PermissionError: [WinError 5]`），会在用例
建立阶段直接 ERROR。因此用例自建临时目录到仓库 `data/tmp/` 下（已 gitignore），
用后自行删除。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 第 3 节（`ingest`
      验收与退出码 0/2/3）；`data-model.md` §2.1（`bar` 表）、§5.1（元分换算）；
      `docs/规范/代码编写规范_20261204.md` §3.2-11（金额禁 float 与内置 round）。

副作用：在 `data/tmp/test_ingest_store/` 下建临时目录与临时库，测试结束即删除；
        不碰真实 `trade_data` 与真实库。
"""

from __future__ import annotations

import shutil
import sqlite3
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.cli import main as cli_main
from stockgroup.data import db, store
from stockgroup.data.money import yuan_to_cents
from stockgroup.errors import DataMissingError

# 单个 K 线 CSV 的契约表头（独立写死，实现改表头时用例要立刻失败）
KLINE_HEADER: str = "date,open,high,low,close,vol"

# 造最小源：三只证券 × 两个交易日 = 6 行，方便数出「整批是否回滚」
DEFAULT_CODES: tuple[str, ...] = ("000001", "000002", "000003")
DEFAULT_DATES: tuple[str, ...] = ("2026-10-01", "2026-11-02")

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区的 ACL 限制
CASE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_ingest_store"
)


def _build_source(
    base: Path,
    codes: tuple[str, ...] = DEFAULT_CODES,
    dates: tuple[str, ...] = DEFAULT_DATES,
) -> None:
    """在 `base` 下造三个类别目录与指定数量的 K 线 CSV。

    功能：每个代码文件按 `dates` 各写一行，价格按日期序号递增，便于识别来源。
    参数：
        base: 临时源根目录。
        codes: 证券代码列表。
        dates: 交易日列表。
    返回：无。
    异常：无（写入失败由 OSError 直接暴露）。
    副作用：在 `base` 下创建 `daily`/`etf`/`index` 子目录与 CSV 文件。
    """
    for kind in ("daily", "etf", "index"):  # 三个类别目录都要建，否则 list 返回空
        (base / kind).mkdir(parents=True, exist_ok=True)
    for code in codes:  # 每个代码一份独立 CSV
        lines = [KLINE_HEADER]
        for index, date in enumerate(dates):  # 价格按序号递增，重建后可比
            price = 10.00 + index
            lines.append(
                f"{date},{price:.2f},{price + 0.10:.2f},{price - 0.10:.2f},{price:.2f},1000"
            )
        (base / "daily" / f"{code}.csv").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )


def _run_ingest(db_path: Path, *args: str) -> int:
    """以真实 CLI 入口执行一次 `ingest`，返回退出码。

    功能：走 `cli_main` 全链路（参数解析 → 分发 → 异常翻退出码），确保测的是
          用户实际拿到的退出码，而不是内部函数的返回值。
    参数：
        db_path: 目标库路径。
        *args: `ingest` 之后的参数（日期、`--all`、`--full` 等）。
    返回：进程退出码。
    异常：无（项目异常都在 `cli_main` 内被翻成退出码）。
    副作用：写库；向标准输出/错误打印文本。
    """
    return cli_main(["ingest", *args, "--db", str(db_path)])


def _init_db(db_path: Path) -> None:
    """按契约建库建表（`bar` 表由 `init` 建，不是 `ingest` 建的）。

    功能：调用 `init` 子命令完成迁移。
    参数：db_path: 目标库路径。
    返回：无。
    异常：AssertionError —— 建库失败即视为前置条件被破坏。
    副作用：创建库文件与七张业务表。
    """
    assert cli_main(["init", "--db", str(db_path)]) == 0


def _daily_counts(db_path: Path) -> list[tuple[str, int]]:
    """读 `daily` 类别按交易日的行数分布。

    功能：用「逐日行数」而非总行数做断言——总行数相同但日子错位的情况必须能
          被抓出来（这正是 `--full` 只删不补时的表现）。
    参数：db_path: 目标库路径。
    返回：`[(trade_date, 行数), ...]`，按日期升序。
    异常：无。
    副作用：无，只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT trade_date, count(*) FROM bar WHERE kind = 'daily' "
            "GROUP BY trade_date ORDER BY trade_date"
        ).fetchall()
        return [(str(row[0]), int(row[1])) for row in rows]
    finally:
        conn.close()


def _all_kind_counts(db_path: Path) -> list[tuple[str, int]]:
    """读全部类别合计按交易日的行数分布。

    功能：跨类别验证「整批回滚」时需要不分 kind 的逐日行数——daily 已写入、
          etf 才崩的场景里，daily 的行也必须消失，用 daily 单独数可以看出，
          但用合计更直观且能同时抓 etf 残留。
    参数：db_path: 目标库路径。
    返回：`[(trade_date, 行数), ...]`，按日期升序。
    异常：无。
    副作用：无，只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT trade_date, count(*) FROM bar GROUP BY trade_date ORDER BY trade_date"
        ).fetchall()
        return [(str(row[0]), int(row[1])) for row in rows]
    finally:
        conn.close()


def _close_cents(db_path: Path, code: str) -> list[tuple[str, int]]:
    """读某只证券按交易日的收盘价（整数分）。

    功能：用于确认重建后价格真的被刷新。
    参数：
        db_path: 目标库路径。
        code: 6 位证券代码。
    返回：`[(trade_date, close_cents), ...]`。
    异常：无。
    副作用：无，只读。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT trade_date, close_cents FROM bar WHERE kind = 'daily' AND code = ? "
            "ORDER BY trade_date",
            (code,),
        ).fetchall()
        return [(str(row[0]), int(row[1])) for row in rows]
    finally:
        conn.close()


@pytest.fixture()
def workdir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """建一个独立临时用例目录，并把 `config.TRADE_DATA_DIR` 指到它下面。

    功能：隔离真实行情源，任何用例都不读 `D:\\AI文档\\BOT` 下的数据；目录名带
          随机后缀，多个用例并发也不会互相踩。
    参数：
        monkeypatch: 用例结束后自动还原 `config.TRADE_DATA_DIR`。
    返回：该用例专属目录（其下有 `trade_data/` 源子树与库文件）。
    异常：无。
    副作用：创建并最终删除该目录；改模块级常量（monkeypatch 保证还原）。
    """
    CASE_ROOT.mkdir(parents=True, exist_ok=True)
    case_dir = CASE_ROOT / f"case_{uuid.uuid4().hex[:12]}"
    case_dir.mkdir()
    try:
        yield case_dir
    finally:
        # 库连接已在各用例内关闭；忽略 Windows 偶发占用导致的删除失败
        shutil.rmtree(case_dir, ignore_errors=True)


@pytest.fixture()
def source_tree(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """在临时目录造源并把 `config.TRADE_DATA_DIR` 指过去。

    功能：把「造源」与「改常量」合成一个夹具，用例只管写业务断言。
    参数：
        workdir: 用例专属目录夹具。
        monkeypatch: 自动还原 `config.TRADE_DATA_DIR`。
    返回：临时源根目录。
    异常：无。
    副作用：创建源目录与 CSV 文件。
    """
    base = workdir / "trade_data"
    _build_source(base)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", base)
    # W230（W5 脱离 BOT）：真实开关 ingest=program，`ingest` 改读 COLLECT_OUT_DIR；
    # 这里一并把采集目录指到同一临时源，保证用例仍只读写沙箱、绝不灌真实 data/collect
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", base)
    return base


def test_full_rolls_back_entire_batch_when_last_file_has_bad_header(
    source_tree: Path, workdir: Path
) -> None:
    """`--full` 遇到坏表头时必须整批回滚，删掉的行要回来。

    功能：W31 报的 P0——DELETE 与 INSERT 分属两个事务时，坏文件会让「该日及
          之后」的行只删不补。本用例把坏文件放在字母序**最后**（daily 已灌完
          才崩），确认两日行数仍是 3+3。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 行数变化即数据丢失。
    副作用：写临时库。
    """
    db_path = workdir / "case_last.db"  # 临时库，与真实库无关
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0
    assert _daily_counts(db_path) == [("2026-10-01", 3), ("2026-11-02", 3)]

    bad = source_tree / "daily" / "000003.csv"  # 字母序最后，最后才被读到
    bad.write_text(
        "date,open,high,low,WRONG,vol\n2026-10-01,10,10,10,10,1\n", encoding="utf-8"
    )

    assert _run_ingest(db_path, "2026-10-01", "--full") == 2  # 门禁失败
    assert _daily_counts(db_path) == [
        ("2026-10-01", 3),
        ("2026-11-02", 3),
    ], "坏表头时 --full 必须整批回滚，不许留下只删不补的缺口"


def test_full_rolls_back_entire_batch_when_first_file_has_bad_header(
    source_tree: Path, workdir: Path
) -> None:
    """`--full` 在字母序**第一个**文件就坏时同样必须整批回滚。

    功能：与上一条互补——第一个文件就抛错时，DELETE 之后立刻中断，最容易暴露
          「DELETE 已独立提交」的实现。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 行数变化即数据丢失。
    副作用：写临时库。
    """
    db_path = workdir / "case_first.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0

    bad = source_tree / "daily" / "000001.csv"  # 字母序最前，第一个被读到
    bad.write_text(
        "date,open,high,low,WRONG,vol\n2026-10-01,10,10,10,10,1\n", encoding="utf-8"
    )

    assert _run_ingest(db_path, "2026-10-01", "--full") == 2
    assert _daily_counts(db_path) == [("2026-10-01", 3), ("2026-11-02", 3)]


def test_full_rolls_back_when_later_kind_has_bad_header(
    source_tree: Path, workdir: Path
) -> None:
    """`--full` 在 daily 已灌完后 etf 表头坏掉时，daily 也必须回滚。

    功能：三类别共用一个事务。若实现按类别分别开事务，daily 会先提交、etf 回滚，
          当日就会缺 3 行——本用例专抓这种「部分提交」。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 出现部分提交即失败。
    副作用：写临时库。
    """
    (source_tree / "etf" / "510300.csv").write_text(
        f"{KLINE_HEADER}\n2026-10-01,4.00,4.10,3.90,4.00,100\n", encoding="utf-8"
    )
    db_path = workdir / "case_kind.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0
    # 全类别逐日行数：daily 3 + etf 1 = 4（10-01），daily 3（11-02）
    assert _all_kind_counts(db_path) == [("2026-10-01", 4), ("2026-11-02", 3)]

    (source_tree / "etf" / "510300.csv").write_text(
        "date,open,high,low,BAD,vol\n2026-10-01,4,4,4,4,1\n", encoding="utf-8"
    )
    assert _run_ingest(db_path, "2026-10-01", "--full") == 2
    assert _all_kind_counts(db_path) == [
        ("2026-10-01", 4),
        ("2026-11-02", 3),
    ], "etf 坏表头时 daily 已写入的部分也必须一并回滚"


def test_full_rebuild_keeps_history_before_since_date(
    source_tree: Path, workdir: Path
) -> None:
    """`--full` 只重建该日及之后，更早的历史行必须保留。

    功能：确认 DELETE 带 `trade_date >= ?` 边界，不是清空全表。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 历史被误删即失败。
    副作用：写临时库。
    """
    for code in DEFAULT_CODES:  # 追加更早的一日，共三日
        path = source_tree / "daily" / f"{code}.csv"
        original = path.read_text(encoding="utf-8")
        path.write_text(
            f"{KLINE_HEADER}\n2026-09-01,9.00,9.10,8.90,9.00,500\n"
            + original.split("\n", 1)[1],
            encoding="utf-8",
        )
    db_path = workdir / "case_history.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0
    assert _daily_counts(db_path) == [
        ("2026-09-01", 3),
        ("2026-10-01", 3),
        ("2026-11-02", 3),
    ]

    assert _run_ingest(db_path, "2026-10-01", "--full") == 0
    assert _daily_counts(db_path) == [
        ("2026-09-01", 3),
        ("2026-10-01", 3),
        ("2026-11-02", 3),
    ], "2026-09-01 在重建起点之前，必须原样保留"


def test_full_rebuild_refreshes_prices(source_tree: Path, workdir: Path) -> None:
    """`--full` 成功路径：重建后价格必须被刷新成源文件里的新值。

    功能：确认 rebuild 不只是「删了再原样写回」——价格确实取到了改动后的值，
          且退出码为 0（成功路径不受 P0 修复影响）。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 价格未刷新即失败。
    副作用：写临时库。
    """
    db_path = workdir / "case_refresh.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0
    assert _close_cents(db_path, "000002") == [
        ("2026-10-01", 1000),
        ("2026-11-02", 1100),
    ]

    (source_tree / "daily" / "000002.csv").write_text(
        f"{KLINE_HEADER}\n2026-10-01,99.00,99.10,98.90,99.00,1000\n"
        f"2026-11-02,98.00,98.10,97.90,98.00,2000\n",
        encoding="utf-8",
    )
    assert _run_ingest(db_path, "2026-10-01", "--full") == 0
    assert _close_cents(db_path, "000002") == [
        ("2026-10-01", 9900),
        ("2026-11-02", 9800),
    ]


def test_ingest_without_init_raises_data_missing(
    source_tree: Path, workdir: Path
) -> None:
    """未 `init` 就 `ingest` 必须按「数据缺失」退 3，不许崩 traceback。

    功能：W31 报的 P1-a——原实现在缺 `bar` 表时抛裸 `sqlite3.OperationalError`，
          未被 `cli_main` 捕获，进程以 1 退出（与「用法错误」撞码），脚本无法
          区分「参数写错」与「库没建」。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（故意不建库）。
    返回：无。
    异常：AssertionError —— 退出码不是 3 即失败。
    副作用：写临时库文件（实现选择保留空库，不删）。
    """
    db_path = workdir / "never_initialized.db"
    assert not db_path.exists()
    assert _run_ingest(db_path, "--all") == 3


def test_require_bar_table_raises_data_missing_error(workdir: Path) -> None:
    """`_require_bar_table` 缺表时必须抛 `DataMissingError`，不是 `OperationalError`。

    功能：在函数层钉死异常类型——退出码 3 是 `DataMissingError` 翻出来的。
          若实现改回裸 `OperationalError`，退出码断言可能靠别的路径偶然成立，
          但这里会立刻失败。
    参数：workdir: 用例专属目录。
    返回：无。
    异常：AssertionError —— 异常类型或消息内容不符即失败。
    副作用：创建并关闭一个空库连接。
    """
    from stockgroup.cli.commands import _require_bar_table  # 私有，但正是被测对象

    db_path = workdir / "empty.db"
    conn = db.connect(db_path)
    try:
        with pytest.raises(DataMissingError) as excinfo:
            _require_bar_table(conn, db_path)
        message = str(excinfo.value)
        assert "bar" in message, "错误消息要点明缺的是 bar 表"
        assert "init" in message, "错误消息要给出可照抄的修复命令"
    finally:
        conn.close()


def test_all_and_full_together_exits_usage_error() -> None:
    """`--all` 与 `--full` 同时给出必须退 1。

    功能：W31 报的 P1-b——原实现静默丢弃 `--full` 并退 0，用户会误以为已经按
          预期重建。两者语义冲突，必须显式拒绝。
    参数：无（不读库、不读源目录，参数校验在最前）。
    返回：无。
    异常：AssertionError —— 退出码不是 1 即失败。
    副作用：无（校验早于任何 IO）。
    """
    assert (
        cli_main(["ingest", "--all", "--full", "--db", "data/tmp/_unused_w34.db"]) == 1
    )


def test_ingest_requires_date_or_all() -> None:
    """`ingest` 既不给日期也不给 `--all`，必须退 1（用法错误）。

    功能：守住「必须给日期参数，或使用 --all」这条互斥规则的另一半。
    参数：无。
    返回：无。
    异常：AssertionError —— 退出码不是 1 即失败。
    副作用：无。
    """
    assert cli_main(["ingest", "--db", "data/tmp/_unused_w34.db"]) == 1


def test_ingest_rejects_date_together_with_all() -> None:
    """日期参数与 `--all` 同时给出，必须退 1。

    功能：契约 `cli-contracts.md` 第 3 节明写二者互斥。
    参数：无。
    返回：无。
    异常：AssertionError —— 退出码不是 1 即失败。
    副作用：无。
    """
    assert (
        cli_main(["ingest", "2026-12-04", "--all", "--db", "data/tmp/_unused_w34.db"])
        == 1
    )


def test_upsert_keeps_created_at_and_refreshes_updated_at(
    source_tree: Path, workdir: Path
) -> None:
    """重复灌同一日时 `created_at` 保持首值，只刷新 `updated_at`。

    功能：`store.py` 用 `ON CONFLICT ... DO UPDATE` 而非 `INSERT OR REPLACE`，
          正是为了让 `created_at` 不被覆盖（`REPLACE` 会连 `id` 一起换）。本用例
          把该语义钉死：改价后重灌，`created_at` 必须一字不差。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 时间戳语义不符即失败。
    副作用：写临时库；用例内等 1.1s 让秒级时间戳可区分。
    """
    db_path = workdir / "case_timestamps.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0

    def read_stamps() -> tuple[str, str]:
        """读出一行的创建时间与最后更新时间两个字段值。"""
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute(
                "SELECT created_at, updated_at FROM bar "
                "WHERE kind = 'daily' AND code = '000001' AND trade_date = '2026-10-01'"
            ).fetchone()
            return str(row[0]), str(row[1])
        finally:
            conn.close()

    created_first, updated_first = read_stamps()
    assert created_first == updated_first, "首灌时两个时间戳应相同"

    time.sleep(1.1)  # 时间戳精度到秒，等过一秒才能区分更新
    (source_tree / "daily" / "000001.csv").write_text(
        f"{KLINE_HEADER}\n2026-10-01,12.00,12.10,11.90,12.00,1000\n"
        f"2026-11-02,11.00,11.10,10.90,11.00,2000\n",
        encoding="utf-8",
    )
    assert _run_ingest(db_path, "2026-10-01") == 0

    created_second, updated_second = read_stamps()
    assert created_second == created_first, "UPSERT 不得覆盖 created_at"
    assert updated_second > updated_first, "UPSERT 必须刷新 updated_at"


def test_store_rebuild_from_deletes_only_on_or_after_date(
    source_tree: Path, workdir: Path
) -> None:
    """`_ingest_kinds` 的 `rebuild_from` 边界是 `>=`，起点当日必须被替换。

    功能：边界写错（`>` 与 `>=`）会让「重建起点当日」的行漏删、旧价残留。这里
          用改价重建证明当日确实被替换。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 边界不符即失败。
    副作用：写临时库。
    """
    db_path = workdir / "case_boundary.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0

    (source_tree / "daily" / "000003.csv").write_text(
        f"{KLINE_HEADER}\n2026-10-01,77.00,77.10,76.90,77.00,1000\n"
        f"2026-11-02,11.00,11.10,10.90,11.00,2000\n",
        encoding="utf-8",
    )
    assert _run_ingest(db_path, "2026-10-01", "--full") == 0
    assert _close_cents(db_path, "000003") == [
        ("2026-10-01", 7700),  # 起点当日必须被删后重灌
        ("2026-11-02", 1100),
    ]


def test_full_with_unparsable_price_skips_row_and_exits_two(
    source_tree: Path, workdir: Path
) -> None:
    """价格无法解析的坏行按契约「跳过并计数」退 2，不整批回滚。

    功能：坏行与坏表头是两种不同处置——坏表头整批回滚（结构错），坏行只跳过
          该行（值错）。本用例固定这一区别，避免把两者混为一谈。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 计数或行数不符即失败。
    副作用：写临时库。
    """
    db_path = workdir / "case_badrow.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0

    (source_tree / "daily" / "000002.csv").write_text(
        f"{KLINE_HEADER}\n2026-10-01,abc,10.10,9.90,10.00,1000\n"
        f"2026-11-02,11.00,11.10,10.90,11.00,2000\n",
        encoding="utf-8",
    )
    assert _run_ingest(db_path, "2026-10-01", "--full") == 2

    conn = sqlite3.connect(str(db_path))
    try:
        total = store.count_rows(conn, "daily")
    finally:
        conn.close()
    # 000002 的 2026-10-01 坏行被跳过，故该日只剩 2 行；另一日仍 3 行
    assert total == 5
    assert _daily_counts(db_path) == [("2026-10-01", 2), ("2026-11-02", 3)]


def test_ingest_since_signature_keeps_rebuild_from_optional(
    source_tree: Path, workdir: Path
) -> None:
    """`ingest_all` 签名不变，`ingest_since` 只追加可选 `rebuild_from`。

    功能：本轮修复不许破坏既有调用面——`ingest_all` 必须仍是 `(conn) -> IngestStat`，
          `ingest_since` 的 `rebuild_from` 必须默认为 None（纯增量不删行）。
    参数：
        source_tree: 隔离后的临时源目录。
        workdir: 用例专属目录（放临时库）。
    返回：无。
    异常：AssertionError —— 签名或默认值不符即失败。
    副作用：写临时库。
    """
    import inspect

    assert list(inspect.signature(store.ingest_all).parameters.keys()) == ["conn"]
    params = inspect.signature(store.ingest_since).parameters
    assert list(params.keys()) == ["conn", "since_date", "rebuild_from"]
    assert params["rebuild_from"].default is None, "默认必须是不删行的纯增量"

    # 行为面再确认：不传 rebuild_from 时只 UPSERT，行数不变
    db_path = workdir / "case_sig.db"
    _init_db(db_path)
    assert _run_ingest(db_path, "--all") == 0
    conn = db.connect(db_path)
    try:
        before = store.count_rows(conn)
        store.ingest_since(conn, "2026-11-02")  # 不传 rebuild_from
        after = store.count_rows(conn)
    finally:
        conn.close()
    assert before == after == 6


# (元字面量, 期望整数分)：后三条是「×100 恰好为 .5 分」的分歧样本，
# 内置 round 会因银行家舍入给出小 1 的值，必须由 ROUND_HALF_UP 定案
ROUND_HALF_UP_CASES: tuple[tuple[str, int], ...] = (
    ("205173.27", 20517327),
    ("9265.27", 926527),
    ("-20379.25", -2037925),
    ("1.7050", 171),  # 1.7050 × 100 = 170.5 → ROUND_HALF_UP 171，内置 round 170
    ("1.7850", 179),  # 178.5 → 179，内置 round 178
    ("2.675", 268),  # float 直乘得 267.49999…，Decimal 才对
    ("3140.055", 314006),  # 三位小数末位 5 进位
)


@pytest.mark.parametrize(("yuan_literal", "expected_cents"), ROUND_HALF_UP_CASES)
def test_yuan_to_cents_uses_round_half_up(
    yuan_literal: str, expected_cents: int
) -> None:
    """元转分必须按 ROUND_HALF_UP，不许走 float 相乘或内置 round。

    功能：守住规范 §3.2-11 与 `data-model.md` §5.1。分歧样本（×100 恰为 .5 分）
          是唯一能区分两种舍入的输入，普通值两种算法都得同一结果、测不出问题。
    参数：
        yuan_literal: 元价字面量（字符串形态，避免 float 先污染）。
        expected_cents: 契约要求的整数分。
    返回：无。
    异常：AssertionError —— 换算结果不符即失败。
    副作用：无（纯函数）。
    """
    assert yuan_to_cents(yuan_literal) == expected_cents

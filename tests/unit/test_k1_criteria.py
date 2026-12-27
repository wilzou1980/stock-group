"""`k1` 命令把 W102 真跑时两次漏判的变异钉成回归。

功能：
    关卡 1 的八条判据（`docs/运维/替换顺序表_20261208.md` §3.1）此前只在临时
    脚本 `data/_w102_verify/k1_check.py` 里实现过旧七条，且**只比行数**。实测
    它放过两类变异，本文件把这两类各钉一条用例：

    ① **改值**：把某只证券全部收盘价改成 1 分。行数、日期集合都不变，旧七条
       全 PASS。新判据必须由 K1-8 抓出来（抽样逐根比五列 + 全库值哨兵）。
    ② **改日**：把某一根 K 线的交易日改成一个不存在的日期。行数不变、总值
       一致，旧七条同样全 PASS。新判据必须由 K1-1（日期集合双向）与 K1-4
       （多余 = 0）分别抓出来。

    另覆盖：干净库八条全过、非缺省源记 WARN、库/源缺失给退出码 3、`--json`
    的流分配、GBK 控制台下的 U+2212 降级、K1-6 的余量三段判线、以及抽样名单
    必含强制代码。K1-6 的锚点常量在用例里改成小值：判据逻辑与常量数值是两件
    事，用真实 4,602 行就得往临时库塞四万根 K 线，只会拖慢用例而不增加覆盖。

为什么不用 pytest 的 `tmp_path`：本机 pytest 的 basetemp 落在系统临时区，该
目录被当前沙箱 ACL 拒绝访问（`PermissionError: [WinError 5]`），会在用例建立
阶段直接 ERROR。故用例自建目录到仓库 `data/tmp/` 下（已 gitignore），用后删。

依据：`docs/运维/替换顺序表_20261208.md` §3.1（八条判据）、§3.1.1（判定口径与
      退出码）、§3.1.2（`mut_value.db` / `mut_date.db` 两个反例）。

副作用：在 `data/tmp/test_k1/` 下建临时源与临时库，每个用例结束即删除；
        不碰真实 `trade_data` 与真实库。
"""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import sys
import uuid
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config
from stockgroup.cli import k1, k1_checks, k1_source, parser
from stockgroup.cli import main as cli_main

# 单个 K 线 CSV 的契约表头（独立写死：实现改表头时本用例要立刻失败）
KLINE_HEADER: str = "date,open,high,low,close,vol"

# 用例自建临时目录的根（`data/tmp` 已 gitignore，避开系统临时区的 ACL 限制）
CASE_ROOT: Path = Path(__file__).resolve().parents[2] / "data" / "tmp" / "test_k1"

# 造最小源用的代码：`002731` 在 `SAMPLE_FORCED` 里，改它的值必然被抽样命中，
# 不必依赖随机种子恰好抽到。四只固定例外（`SAMPLE_EXCEPTIONS`）也必须真造出来——
# 它们是无条件并入抽样名单的，源里缺文件会让 K1-8 直接抛「CSV 文件不存在」。
CODES: tuple[str, ...] = (
    "000001",
    "002717",
    "002731",
    "301139",
    "600519",
    "603213",
    "603778",
)

# 造源用的交易日。末日取 `2026-11-02` 作锚点日：锚点常量在用例里改成小值，
# 免得往临时库塞四万根 K 线
DATES: tuple[str, ...] = ("2026-10-29", "2026-10-30", "2026-11-02")

# 锚点日与会话里那一根对应的 daily 行数（三只证券 → 三行）
ANCHOR_DAY: str = "2026-11-02"
ANCHOR_ROWS: int = len(CODES)

# 窗口容量 636 是判据的实质参数（640 根滚动窗口减 4 天缓冲），不随用例规模缩小；
# 只有锚点日与锚点行数被缩小，故这里独立写死，防止实现改常量时用例静默跟着变
ANCHOR_CAPACITY: int = 636


def _shrink_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    """把 K1-6 的锚点日与锚点行数换成本用例规模的小值。

    功能：
        锚点常量是「真库某一根 K 线在会话里对应的行数」（4,602），要复现它就得
        往临时库塞四万多行。判据逻辑与常量数值是两件事，故只缩小规模、不动
        `ANCHOR_CAPACITY` / `ANCHOR_WARN_MARGIN` 两个判线参数。

    参数：
        monkeypatch: 用例结束后自动还原。

    返回：无。
    异常：无。
    副作用：改 `k1_checks` 的两个模块常量（自动还原）。
    """
    monkeypatch.setattr(k1_checks, "ANCHOR_DAY", ANCHOR_DAY)
    monkeypatch.setattr(k1_checks, "ANCHOR_ROWS", ANCHOR_ROWS)


@pytest.fixture()
def workdir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """建一个独立临时目录，并把 `config.TRADE_DATA_DIR` 指到它下面的源。

    功能：
        `ingest` / `probe_ingest` 都只认 `config.TRADE_DATA_DIR`，因此要测「干净
        库八条全过」就必须让缺省源指向用例自己造的源，而不是真源。

    参数：
        monkeypatch: 用例结束后自动还原被改的常量。

    返回：
        临时用例目录（其下 `src/` 是源、`db.sqlite3` 是库）。

    异常：无。
    副作用：建目录；改 `config.TRADE_DATA_DIR`（自动还原）。
    """
    base = CASE_ROOT / uuid.uuid4().hex[:12]
    base.mkdir(parents=True, exist_ok=False)
    source = base / "src"
    _build_source(source)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", source)
    # W230（W5 脱离 BOT）：真实开关 ingest=program，`ingest` 改读 COLLECT_OUT_DIR；
    # 这里一并把采集目录指到同一临时源，保证用例仍只读写沙箱、绝不灌真实 data/collect
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", source)
    # 锚点判据的常量改成与用例规模匹配的小值，逻辑不变、只缩规模
    _shrink_anchor(monkeypatch)
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _build_source(base: Path) -> None:
    """在 `base` 下造三个类别目录与 `CODES × DATES` 的 K 线 CSV。

    功能：
        每个代码一份 CSV，价格按日期序号递增（三只证券同一天的价格相同，便于
        人读），成交量固定。`etf` 与 `index` 各只放一只，用于验证判据不只扫
        `daily`。

    参数：
        base: 源根目录。

    返回：无。
    异常：无（写入失败由 OSError 直接暴露）。
    副作用：创建目录与 CSV 文件。
    """
    for kind in ("daily", "etf", "index"):
        (base / kind).mkdir(parents=True, exist_ok=True)
    for code in CODES:
        (base / "daily" / f"{code}.csv").write_text(_csv_text(), encoding="utf-8")
    # etf / index 各一只：验证判据按 kind 分开比对，不把三类混成一类
    (base / "etf" / "510300.csv").write_text(_csv_text(), encoding="utf-8")
    (base / "index" / "000001.csv").write_text(_csv_text(), encoding="utf-8")


def _csv_text() -> str:
    """造一份三行 K 线的 CSV 文本。

    功能：
        价格按 `DATES` 序号递增 1 元，高低各偏 0.10，成交量 1000 手。四舍五入
        风险为零（全是两位小数），故比分时不会被换算误差干扰。

    参数：无。

    返回：
        含表头与三行数据的文本。

    异常：无。
    副作用：无（纯字符串拼接）。
    """
    lines = [KLINE_HEADER]
    for index, day in enumerate(DATES):
        price = 10.00 + index
        lines.append(
            f"{day},{price:.2f},{price + 0.10:.2f},{price - 0.10:.2f},{price:.2f},1000"
        )
    return "\n".join(lines) + "\n"


def _init_and_ingest(base: Path) -> Path:
    """建库并把用例源全量灌进去，返回库路径。

    功能：
        `k1` 的前置条件就是「库已按源灌过」，故建库与灌库都走真实 CLI，确保
        用例断言的是用户实际能跑出来的状态。

    参数：
        base: 临时用例目录。

    返回：
        库路径。

    异常：
        AssertionError: 建库或灌库失败（前置条件被破坏）。

    副作用：创建库文件并写入 `bar` 表。
    """
    db_path = base / "db.sqlite3"
    assert cli_main(["init", "--db", str(db_path)]) == 0, "init 必须成功"
    assert cli_main(["ingest", "--all", "--db", str(db_path)]) == 0, "ingest 必须成功"
    return db_path


def _run_k1(db_path: Path, source: Path, *extra: str) -> int:
    """以真实 CLI 入口跑一次 `k1`，返回退出码。

    功能：
        走 `cli_main` 全链路，测的是用户实际拿到的退出码。

    参数：
        db_path: 目标库。
        source: 源目录（显式给 `--src`，避免依赖缺省常量）。
        *extra: 追加参数（如 `--no-ingest`、`--json`）。

    返回：
        进程退出码。

    异常：无（项目异常都在 `cli_main` 内被翻成退出码）。
    副作用：只读库与源；未给 `--no-ingest` 时建并删临时库。
    """
    return cli_main(["k1", "--db", str(db_path), "--src", str(source), *extra])


def _states(db_path: Path, source: Path, *extra: str) -> dict[str, str]:
    """跑一次 `k1 --json`，把八条判据的编号映射到三态。

    功能：
        断言「哪一条 FAIL」需要按编号取值；用 JSON 载荷而不是解析人读文本，
        免得文案一改用例就红。

    参数：
        db_path: 目标库。
        source: 源目录。
        *extra: 追加参数。

    返回：
        `{"K1-1": "PASS", ...}`。

    异常：
        AssertionError: 标准输出不是一行合法 JSON（接口被破坏）。

    副作用：只读库与源。
    """
    capture = _capture_stdout(lambda: _run_k1(db_path, source, *extra, "--json"))
    payload = json.loads(capture.decode("utf-8").strip())
    return {item["label"]: item["state"] for item in payload["checks"]}


def _capture_stdout(write: Callable[[], Any]) -> bytes:
    """把一段动作的 stdout 捕获成 UTF-8 字节。

    功能：
        `--json` 的载荷写在 stdout、人读行写在 stderr；要解析 JSON 就得只抓
        stdout。此处用 BytesIO 包裹真实流，测后立即还原。

    参数：
        write: 要执行的动作。

    返回：
        stdout 字节。

    异常：原样向外抛。
    副作用：临时替换 `sys.stdout`。
    """
    buffer = io.BytesIO()
    wrapper = io.TextIOWrapper(buffer, encoding="utf-8", newline="")
    original = sys.stdout
    sys.stdout = wrapper
    try:
        write()
    finally:
        wrapper.flush()
        sys.stdout = original
    return buffer.getvalue()


def test_clean_db_passes_all_eight(workdir: Path) -> None:
    """干净库（按当前源全量灌过）八条必须全 PASS、退出码 0。

    功能：
        这是「实现没把判据写反」的总闸：任一条在干净数据上 FAIL，都说明判据
        本身有缺陷，而不是数据有问题。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：建库、灌库、跑 k1。
    """
    db_path = _init_and_ingest(workdir)
    assert _run_k1(db_path, workdir / "src") == 0
    states = _states(db_path, workdir / "src")
    assert set(states) == set(k1.CRITERION_LABELS), "八条判据必须一条不少"
    failed = {
        label: state for label, state in states.items() if state != k1_checks.STATE_PASS
    }
    assert not failed, f"干净库上不应有非 PASS：{failed}"


def test_value_mutation_caught_by_k1_8(workdir: Path) -> None:
    """改值（全部收盘价 → 1 分）必须只由 K1-8 抓出，其余结构性判据仍 PASS。

    功能：
        复刻 W102 的 `mut_value.db`：旧七条对它全 PASS。新判据必须抓到，且
        抓它的路径包含两条——抽样逐根比（`002731` 在强制名单里）与全库值哨兵
        （收盘价掉到 1 分后 `low > min(open, close)` 必成立）。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：复制并改写一份临时库。
    """
    db_path = _init_and_ingest(workdir)
    mutated = workdir / "mut_value.sqlite3"
    shutil.copyfile(db_path, mutated)
    conn = sqlite3.connect(str(mutated))
    try:
        changed = conn.execute(
            "UPDATE bar SET close_cents = 1 WHERE code = '002731' AND kind = 'daily'"
        ).rowcount
        conn.commit()
    finally:
        conn.close()
    assert changed == len(DATES), "改值应覆盖该只证券的全部 K 线"
    assert _run_k1(mutated, workdir / "src", "--no-ingest") == 2
    states = _states(mutated, workdir / "src", "--no-ingest")
    assert states["K1-8"] == k1_checks.STATE_FAIL, "改值必须由 K1-8 抓出"
    for label in ("K1-1", "K1-2", "K1-3", "K1-4"):
        assert states[label] == k1_checks.STATE_PASS, (
            f"{label} 判的是结构，改值不该动它"
        )


def test_date_mutation_caught_by_k1_1_and_k1_4(workdir: Path) -> None:
    """改日（一根 K 线的交易日改成不存在的日期）必须由 K1-1 与 K1-4 抓出。

    功能：
        复刻 W102 的 `mut_date.db`：行数不变、总值一致，旧七条全 PASS。K1-1 靠
        日期集合双向比出「源独有 1 天 / 库独有 1 天」，K1-4 靠「多余 = 0」再报
        一次。同时断言 K1-8 仍 PASS，证明这条变异不是值的问题。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：复制并改写一份临时库。
    """
    db_path = _init_and_ingest(workdir)
    mutated = workdir / "mut_date.sqlite3"
    shutil.copyfile(db_path, mutated)
    conn = sqlite3.connect(str(mutated))
    try:
        changed = conn.execute(
            "UPDATE bar SET trade_date = '2026-11-01' "
            "WHERE code = '000001' AND kind = 'daily' AND trade_date = ?",
            (DATES[-1],),
        ).rowcount
        conn.commit()
    finally:
        conn.close()
    assert changed == 1, "改日应只动一根 K 线"
    assert _run_k1(mutated, workdir / "src", "--no-ingest") == 2
    states = _states(mutated, workdir / "src", "--no-ingest")
    assert states["K1-1"] == k1_checks.STATE_FAIL, "日期集合双向比必须抓到改日"
    assert states["K1-4"] == k1_checks.STATE_FAIL, (
        "交易日覆盖的「多余 = 0」必须抓到改日"
    )
    assert states["K1-2"] == k1_checks.STATE_PASS, "改日不改行数"
    assert states["K1-8"] == k1_checks.STATE_PASS, "改日不改值"


def test_missing_row_caught_by_three_checks(workdir: Path) -> None:
    """删一根 K 线必须被 K1-1、K1-2 同时抓出。

    功能：
        行数少一根会同时改变逐只比对与总量比对，两条都应 FAIL；K1-3（唯一性）
        不受影响。这条盯的是「只实现一条判据就以为够了」的偷懒。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：复制并改写一份临时库。
    """
    db_path = _init_and_ingest(workdir)
    mutated = workdir / "mut_drop.sqlite3"
    shutil.copyfile(db_path, mutated)
    conn = sqlite3.connect(str(mutated))
    try:
        removed = conn.execute(
            "DELETE FROM bar WHERE code = '600519' AND kind = 'daily' AND trade_date = ?",
            (DATES[0],),
        ).rowcount
        conn.commit()
    finally:
        conn.close()
    assert removed == 1
    assert _run_k1(mutated, workdir / "src", "--no-ingest") == 2
    states = _states(mutated, workdir / "src", "--no-ingest")
    assert states["K1-1"] == k1_checks.STATE_FAIL
    assert states["K1-2"] == k1_checks.STATE_FAIL
    assert states["K1-3"] == k1_checks.STATE_PASS


def test_no_ingest_marks_k1_5_and_k1_7_warn(workdir: Path) -> None:
    """`--no-ingest` 时 K1-5 与 K1-7 记 WARN 且写明未测，不影响退出码。

    功能：
        WARN 不是 FAIL（§3.1.1），但必须出现在判定里。同一条判据若在没测的
        情况下报 PASS，就等于拿「没有证据」冒充「证据表明没问题」。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：建库、灌库。
    """
    db_path = _init_and_ingest(workdir)
    assert _run_k1(db_path, workdir / "src", "--no-ingest") == 0
    states = _states(db_path, workdir / "src", "--no-ingest")
    assert states["K1-5"] == k1_checks.STATE_WARN
    assert states["K1-7"] == k1_checks.STATE_WARN


def test_non_default_source_marks_ingest_checks_warn(workdir: Path) -> None:
    """源目录不是缺省值、又没给 `--no-ingest` 时，两条灌库判据仍记 WARN。

    功能：
        `store.ingest_all()` 只认 `config.TRADE_DATA_DIR`，不支持按 `--src` 换源。
        这时**没有真测**，必须如实记 WARN 并写明原因，不能默认通过。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：建库、灌库；另造一个只放了 daily 的旁源。
    """
    db_path = _init_and_ingest(workdir)
    other = workdir / "src_other"
    _build_source(other)
    # 把缺省源指回真源是危险的，故改为把 `--src` 指到旁源、缺省源仍在 workdir/src；
    # 两者路径不同即触发「非缺省」分支
    states = _states(db_path, other)
    assert states["K1-5"] == k1_checks.STATE_WARN
    assert states["K1-7"] == k1_checks.STATE_WARN


def test_missing_db_and_source_exit_3(workdir: Path) -> None:
    """库不存在、源目录不存在都必须是退出码 3（数据缺失，不是数据不对）。

    功能：
        契约 §附录 B 把 3 定义成「缺数据」、2 定义成「数据在但不对」。两者混用
        会让调用方把「跑错路径」当成「数据有问题」去查。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：无（故意指向不存在的路径）。
    """
    assert _run_k1(workdir / "nope.sqlite3", workdir / "src") == 3
    db_path = _init_and_ingest(workdir)
    assert _run_k1(db_path, workdir / "no_such_src") == 3


def test_json_puts_payload_on_stdout_and_human_lines_on_stderr(workdir: Path) -> None:
    """`--json` 时 stdout 恰好一行合法 JSON，人读判据行写在 stderr。

    功能：
        契约附录 D.1 的流分配：调用方要能直接 `json.loads(stdout)`，不必跳过
        人读行。这条同时防止「以后加了一条 print 把 JSON 挤到第二行」。

    参数：
        workdir: 临时用例目录夹具。

    返回：无（断言）。
    异常：无。
    副作用：建库、灌库。
    """
    db_path = _init_and_ingest(workdir)
    err_buffer = io.BytesIO()
    err_wrapper = io.TextIOWrapper(err_buffer, encoding="utf-8", newline="")
    original_err = sys.stderr
    sys.stderr = err_wrapper
    try:
        out = _capture_stdout(
            lambda: _run_k1(db_path, workdir / "src", "--no-ingest", "--json")
        )
    finally:
        err_wrapper.flush()
        sys.stderr = original_err
    lines = out.decode("utf-8").strip().splitlines()
    assert len(lines) == 1, f"stdout 必须恰好一行，实际 {len(lines)} 行"
    payload = json.loads(lines[0])
    assert payload["ok"] is True
    assert payload["exit_code"] == 0
    assert payload["summary"]["total"] == 8
    err_text = err_buffer.getvalue().decode("utf-8")
    assert "[k1] K1-1" in err_text, "人读判据行应写在 stderr"
    assert "SUMMARY" in err_text


def test_render_lines_downgrade_math_minus_for_gbk() -> None:
    """渲染出口必须把 U+2212 降级成 ASCII `-`，否则 GBK 控制台直接崩。

    功能：
        K1-2 的文案里是 `库 2907472 − 源 2907472`，那个减号是 U+2212（数学减号），
        GBK 编不出来。缺陷单 `缺陷单_20261212_bench编码.md` §二 已就同一坑立过单，
        本判据不得重犯。断言两件事：①源文案里确实有 U+2212（否则本用例是空的）；
        ②渲染结果里没有，且写进 GBK 流不抛异常。

    参数：无。

    返回：无（断言）。
    异常：无。
    副作用：无（只在内存里造 BytesIO）。
    """
    index = k1_source.SourceIndex()
    for day in DATES:
        index.intern(day)
    index.source_ids = frozenset(index.day_text)
    index.row_counts[("daily", CODES[0])] = len(DATES)
    result = k1_checks.check_total_rows(index, len(DATES) + 5)
    assert "\u2212" in result.message, "K1-2 文案应含数学减号，否则本用例不成立"
    lines = k1._render_lines([result])
    assert all("\u2212" not in line for line in lines), "渲染出口必须已降级"
    buffer = io.BytesIO()
    wrapper = io.TextIOWrapper(buffer, encoding="gbk", newline="")
    original = sys.stdout
    sys.stdout = wrapper
    try:
        k1._print_result(_text_args(), lines, {})
    finally:
        wrapper.flush()
        sys.stdout = original
    assert buffer.getvalue(), "GBK 下必须真的写出了内容"


def test_anchor_margin_tiers(monkeypatch: pytest.MonkeyPatch) -> None:
    """K1-6 的余量三段判线：>60 PASS、(0,60] WARN、<=0 FAIL。

    功能：
        锚点是慢漂判据，余量告警是它存在的理由。三段各造一次，防止有人把
        `<=` 写成 `<` 导致余量刚好 60 时不告警、或余量 0 时仍 PASS。

    参数：
        monkeypatch: 把锚点常量换成用例规模的小值。

    返回：无（断言）。
    异常：无。
    副作用：在内存库里造 `bar` 表并插入 `ANCHOR_ROWS` 行。
    """
    _shrink_anchor(monkeypatch)
    for advanced, expect in (
        (0, k1_checks.STATE_PASS),
        (ANCHOR_CAPACITY - k1_checks.ANCHOR_WARN_MARGIN, k1_checks.STATE_WARN),
        (ANCHOR_CAPACITY, k1_checks.STATE_FAIL),
    ):
        conn = _memory_bar(ANCHOR_ROWS)
        try:
            index = _index_with_days(advanced)
            result = k1_checks.check_anchor(conn, index)
        finally:
            conn.close()
        margin = k1_checks.ANCHOR_CAPACITY - advanced
        assert result.state == expect, (
            f"余量 {margin} 格应判 {expect}，实得 {result.state}"
        )


def test_anchor_row_mismatch_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """锚点日行数不符必须 FAIL，且文案点明「锚点行数不符」。

    功能：
        余量判线是「未来会不会失效」，行数判线是「现在还在不在」。后者红时
        前者仍可能绿（余量还大），故两条都要断言。

    参数：
        monkeypatch: 把锚点常量换成用例规模的小值。

    返回：无（断言）。
    异常：无。
    副作用：在内存库里造 `bar` 表。
    """
    _shrink_anchor(monkeypatch)
    conn = _memory_bar(ANCHOR_ROWS - 1)
    try:
        result = k1_checks.check_anchor(conn, _index_with_days(0))
    finally:
        conn.close()
    assert result.state == k1_checks.STATE_FAIL
    assert "锚点行数不符" in result.message


def test_sample_keys_always_include_forced_codes() -> None:
    """抽样名单必须恒含 `SAMPLE_FORCED` 与 `SAMPLE_EXCEPTIONS`。

    功能：
        固定种子抽 20 只在全池上跑起来实测抽不到 `600519`（W102 的两个变异库
        里改值的正是它），故停牌股与四只例外是**强制**并入的。若有人把
        `chosen.add(...)` 改成只 `sample`，改值变异就可能漏判。

    参数：无。

    返回：无（断言）。
    异常：无。
    副作用：无。
    """
    index = k1_source.SourceIndex()
    for code in (
        "000001",
        "000002",
        *k1_checks.SAMPLE_FORCED,
        *k1_checks.SAMPLE_EXCEPTIONS,
    ):
        index.row_counts[("daily", code)] = 1
    sample = k1_checks._sample_keys(index)
    keys = set(sample)
    for code in (*k1_checks.SAMPLE_FORCED, *k1_checks.SAMPLE_EXCEPTIONS):
        assert ("daily", code) in keys, f"{code} 必须强制入样"
    assert sample == sorted(sample), "名单必须定序，否则日志无法逐行比对"


def test_parser_registers_k1_with_its_options() -> None:
    """`k1` 必须注册进解析器，`--src` / `--no-ingest` 缺省值正确。

    功能：
        子命令没注册时 `python -m stockgroup k1` 会退化成用法错误（退出码 1），
        与「判据跑完发现有 FAIL」（退出码 2）撞在一起，调用方无从区分。

    参数：无。

    返回：无（断言）。
    异常：无。
    副作用：无（只构造解析器）。
    """
    args = parser.build_parser().parse_args(["k1"])
    assert args.command == "k1"
    assert args.src is None, "--src 缺省必须为 None，才能落到 config.TRADE_DATA_DIR"
    assert args.no_ingest is False, "--no-ingest 缺省必须为 False"
    assert args.json_output is False
    from stockgroup.cli import commands

    assert args.handler is commands.cmd_k1
    assert parser.SUBCOMMAND_PURPOSE["k1"], "help 文案不能空"


def _text_args() -> Any:
    """造一个 `json_output=False` 的最小命名空间。

    功能：
        `_print_result` 只读 `json_output` 一个属性，用轻量对象即可，不必过
        完整的参数解析器。

    参数：无。

    返回：
        带 `json_output=False` 的对象。

    异常：无。
    副作用：无。
    """
    return type("Args", (), {"json_output": False})()


def _memory_bar(rows: int) -> sqlite3.Connection:
    """在内存库里建 `bar` 表并插入 `rows` 行锚点日数据。

    功能：
        `check_anchor` 只查 `COUNT(*) FROM bar WHERE kind='daily' AND trade_date=?`，
        故内存库足以覆盖它的三态判定。

    参数：
        rows: 要插入的锚点日行数。

    返回：
        已建好数据的连接（调用方负责 `close()`）。

    异常：无。
    副作用：建表写内存库。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE bar (code TEXT, kind TEXT, trade_date TEXT, "
        "open_cents INTEGER, high_cents INTEGER, low_cents INTEGER, "
        "close_cents INTEGER, vol INTEGER)"
    )
    conn.executemany(
        "INSERT INTO bar VALUES (?, 'daily', ?, 1000, 1000, 1000, 1000, 1)",
        [(f"{index:06d}", ANCHOR_DAY) for index in range(rows)],
    )
    conn.commit()
    return conn


def _index_with_days(advanced: int) -> k1_source.SourceIndex:
    """造一个源索引，使锚点日之后恰好有 `advanced` 个交易日。

    功能：
        余量 = `ANCHOR_CAPACITY - advanced`，因此三段判线全靠这一个参数驱动。

    参数：
        advanced: 锚点日之后的交易日个数。

    返回：
        已完成 `intern()` 并钉死 `source_ids` 的索引。

    异常：无。
    副作用：无。
    """
    index = k1_source.SourceIndex()
    start = date.fromisoformat(ANCHOR_DAY)
    index.intern(ANCHOR_DAY)
    for offset in range(1, advanced + 1):
        index.intern((start + timedelta(days=offset)).isoformat())
    index.source_ids = frozenset(index.day_text)
    return index

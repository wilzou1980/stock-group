"""`run` 的总编排：取锁 → 八个阶段串行推进 → 写 skip flag。

功能：
    把 `cli-contracts.md` 命令 9 的阶段编排落成一份可执行的实现：

    ```
    lock → 采集行情 → 派生层生产 → 派生层灌库 → 数据门禁 → 选股 → 交易员决策 → 全轮校验 → 报告 → skip flag
    ```

    **本模块不重复实现任何阶段业务**：阶段 1/2/3/4/5/8 直接转调 `cli/commands.py` 的
    `cmd_collect`/`cmd_build_hub`/`cmd_ingest_hub`/`cmd_check`/`cmd_screen`/`cmd_report`
    （以 `--json` 形态取回机器可读结果），阶段 6 转调 `cli/trader_run.py` 的
    `build_payload`，阶段 7 转调 `pipeline/gates.py`。这样「`run` 与逐条命令跑出来
    一致」是结构上只有一份实现。

    「邮件」阶段 2026-12-29 21:33 起已移出 `run` 编排（`docs/决策/裁定_20261229_去掉邮件阶段.md`）：
    `_stage_mail` 与 `report/mail.py` 原样保留但不再被调度，需要发信时单独调命令 8。

    三处需要写清的边界：

    ① **进度文件第一版写在采集之前**（契约 §9.1）：采集实测 514~914 秒，若等它跑完
       才第一次写进度，UI 会在这 8~15 分钟里显示「未运行」，用户会以为按钮没生效。
    ② **取锁失败一个字节都不写**（契约 L457）：不写进度文件、不写 `FAILED.json`，
       只在 stderr 打持锁 PID 与取锁时间，退 2。否则第二个进程会把正在跑的那份
       进度覆盖成「刚启动、零阶段」，UI 上进度条突然归零，比不显示更坏。
    ③ **`.lock` 的释放时机契约未定**（grep 全文只有「STALLED 时不得删 .lock」）：
       本实现的选择是**正常结束（成功或门禁失败）时删除**，进程被强杀时留下锁由
       UI 按 30 分钟无更新判疑似中断、人工清理。理由与替代方案已写进回执登记缺口。

    阶段 7 与阶段 8 的先后与契约 §9.1 的「六项全过」有矛盾（附件指纹、两处副本要读
    阶段 8 才生成的简报与微信版）。本实现按契约的阶段表执行：阶段 7 判能判的六项、
    两项记 `DEFERRED`；阶段 8 报告落盘后再复核一次这两项，不过则整轮判失败、
    `error.stage` 仍记「全轮校验」。矛盾已写进回执，不改契约。

参数：无（模块级只有常量与函数）。
返回：`run_pipeline` 返回进程退出码。
异常：
    `UsageError`: 当日已完成且未给 `--force`。
    `DataMissingError` / `GateFailure`: 各阶段透传（由 `cli.main()` 翻成 3 / 2）。
副作用：
    建 `data/outputs/<YYYYMMDD>/`；写进度文件、`FAILED.json`、四份产物、`bar` 表；
    写 `data/hub` 与派生层库（hub=program 时）；写 `data/tmp/skip_daily_<YYYYMMDD>.flag`。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 9 与 §9.1；
      `plan.md:196`、`quickstart.md:124`（skip flag 路径）；
      `.specify/memory/constitution.md:70`（UI「启动复盘」从数据采集开始）。
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import inspect
import io
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.cli import commands, trader_run
from stockgroup.cli.report_io import md5_of, product_names
from stockgroup.cli.report_mail import deliver_mail
from stockgroup.cli.schema import _display_path
from stockgroup.data import check, db, fetch
from stockgroup.data.hubbuild.build import DATASET_SPECS, DATASETS, DEFAULT_WORKERS
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import DataMissingError, GateFailure, UsageError
from stockgroup.pipeline.gates import (
    GATE_ATTACHMENT_MD5,
    GATE_BAN_PERIOD,
    GATE_COPIES_MD5,
    GATE_FUNNEL,
    GATE_STOP_COUNT,
    GATE_TEAM_EQUATIONS,
    GATE_TEN_CRITERIA,
    GATE_TIER_SUM,
    ITEM_DEFERRED,
    ITEM_FAIL,
    ITEM_OK,
    GateResult,
    run_gates,
)
from stockgroup.pipeline.progress import (
    STAGE_CHECK,
    STAGE_COLLECT,
    STAGE_GATES,
    STAGE_HUBBUILD,
    STAGE_INGEST_HUB,
    STAGE_MAIL,
    STAGE_REPORT,
    STAGE_SCREEN,
    STAGE_TRADERS,
    RunProgress,
)

# 当日锁定文件的名字：`O_CREAT|O_EXCL` 独占创建，内容不参与判定
LOCK_FILE_NAME: str = ".lock"

# 失败记录文件的名字（契约 L463 要求门禁失败时写）
FAILED_FILE_NAME: str = "FAILED.json"

# 当日门禁明细文件名模板（W115：门禁阶段结束即落盘，供 UI 读取）
GATES_FILE_TEMPLATE: str = "gates_{compact}.json"

# 门禁项中文名 → 固定 key（W115 契约，八项一一对应）
_GATE_ITEM_KEYS: dict[str, str] = {
    GATE_TEAM_EQUATIONS: "team_equations",
    GATE_TIER_SUM: "tier_sum",
    GATE_FUNNEL: "funnel",
    GATE_TEN_CRITERIA: "ten_criteria",
    GATE_ATTACHMENT_MD5: "attachment_md5",
    GATE_COPIES_MD5: "copies_md5",
    GATE_STOP_COUNT: "stop_count",
    GATE_BAN_PERIOD: "ban_period",
}

# 门禁内部三值 → UI 三值（OK 显示 PASS；DEFERRED 中性，不染红）
_GATE_STATUS: dict[str, str] = {
    ITEM_OK: "PASS",
    ITEM_FAIL: "FAIL",
    ITEM_DEFERRED: "DEFERRED",
}

# skip flag 的文件名模板，落在 `data/tmp/` 下（`plan.md:196`）
SKIP_FLAG_TEMPLATE: str = "skip_daily_{compact}.flag"

# 交易日三位交易员的固定标识与顺序，取自 `config.ACCOUNT_IDS`
TRADER_IDS: tuple[str, ...] = config.ACCOUNT_IDS

# 采集阶段的并发，取 `fetch.WORKERS_DEFAULT` 同值（契约 D.5.3 允许 2~32）
COLLECT_WORKERS: int = 16

# 步骤内进度落盘的最小间隔（秒）：采集回调很密，故节流到至多每 2 秒一次（W300）
PROGRESS_MIN_INTERVAL_SEC: float = 2.0

# 报告阶段写出的四份产物键，供「报告」阶段拼 message
REPORT_PRODUCT_KEYS: tuple[str, ...] = ("brief", "wechat", "mail_html", "detail_csv")

# `--commit` 要报行数变化的四张表，顺序与契约 §9.0.2 列的一致
COMMIT_TABLE_NAMES: tuple[str, ...] = ("trade", "holding", "ratchet", "stopcount")


def run_pipeline(args: argparse.Namespace) -> int:
    """`run` 子命令入口：跑完一整天的流水线。

    功能：
        按契约的顺序推进八个阶段。任一阶段失败立即停、写 `FAILED.json`、下游一个都
        不跑；全部 `OK`/`SKIP` 即写 skip flag（2026-12-29 起不再看邮件实发）。

    参数：
        args: 含 `as_of`（`date`）、`send_mail`（bool）、`force`（bool）、`db`、`json_output`。

    返回：
        进程退出码：0 全过；1 用法错误（当日已完成且没给 `--force`）；2 门禁或
        阶段失败；3 数据缺失（派生层未就绪、库没建）。

    异常：
        `DataMissingError`: 库文件不存在（由各阶段抛出）。
        `GateFailure`: 门禁失败（本函数捕获后转成 FAILED.json 与退出码，不再外抛）。

    副作用：
        建产物目录；写进度文件、`FAILED.json`、`bar` 表、四份产物、skip flag；
        `data/hub` 与派生层库（hub=program 时）；`run` 不再连 SMTP。
    """
    # run=legacy：程序编排整体停用，必须在取锁与任何写文件之前退 2
    if config.source_of("run") == "legacy":
        raise GateFailure(
            "run=legacy：程序编排已停用；请把 switches.json 的 run 改回 program，"
            "或按模块分步执行"
        )

    as_of: date = args.as_of
    as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
    as_of_compact = as_of.strftime(config.DATE_FORMAT_COMPACT)
    out_dir = config.OUTPUTS_DIR / as_of_compact

    # 当日已完成检查必须在取锁之前：`--force` 只跳这一检查，不跳任何门禁
    flag_path = config.TMP_DIR / SKIP_FLAG_TEMPLATE.format(compact=as_of_compact)
    if flag_path.is_file() and not args.force:
        print(
            f"[run] 当日已完成（{_display_path(flag_path)} 存在），"
            f"如需重跑请加 --force",
            file=sys.stderr,
        )
        return 1

    # 取锁：目录必须先建出来，否则首个 run 会因目录不存在而取不到锁（契约 L462）
    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path = out_dir / LOCK_FILE_NAME
    lock_handle = _acquire_lock(lock_path)
    if lock_handle is None:
        # 契约 L457：取锁失败一个字节都不写，只在 stderr 报持锁 PID 与时间
        held = _read_lock_owner(lock_path)
        print(f"[run] 当日已有进程在跑，取锁失败：{held}", file=sys.stderr)
        stale_note = _stale_lock_note(lock_path)
        if stale_note is not None:
            # 陈锁：进程已不在（或 PID 被复用）。**不自动删锁、不自动接管**——
            # 两个进程同跑会互相覆盖进度文件，比停下来更坏（契约 L517 的口径）
            print(f"[run] {stale_note}", file=sys.stderr)
        return 2

    started = time.monotonic()
    progress = RunProgress(out_dir=out_dir, as_of_text=as_of_text)
    try:
        # 第一版进度必须写在采集之前（契约 §9.1）：先 begin 把「采集行情」置为
        # RUNNING 并落盘（begin 内部即 flush），current_stage 与该项 status 才一致
        progress.begin(STAGE_COLLECT, "抓全池前复权日K与当日快照")
        _log(args, f"[run] {as_of_text} lock acquired pid={os.getpid()}")

        outcome = _drive(progress, args, as_of, as_of_text, as_of_compact, out_dir)
        elapsed = round(time.monotonic() - started, 1)
        if outcome.failed_stage is not None:
            exit_code = _finish_failure(progress, outcome, out_dir, elapsed)
        else:
            exit_code = _finish_success(progress, outcome, args, flag_path, elapsed)
        if args.json_output:
            # 契约 D.1：--json 时标准输出只有这一行，人读摘要一律已在 _log 里改走 stderr
            print(
                json.dumps(
                    _result_payload(progress, outcome, out_dir, elapsed, exit_code),
                    ensure_ascii=False,
                )
            )
        return exit_code
    finally:
        # 正常结束（含门禁失败）释放锁；被强杀时锁会留下，由 UI 判疑似中断后人工清
        lock_handle.close()
        try:
            lock_path.unlink()
        except OSError:
            # 删不掉不改变结论：锁只是个标记，退出码已经由上面定了
            pass


class _Outcome:
    """一次编排的结果载体。

    功能：
        在阶段函数之间传「已完成哪些阶段、每个阶段的摘要、失败在哪」。
        用可变对象而不是返回值层层往上传，是因为阶段是线性推进的，中途失败时
        前面的摘要素要原样保留给进度文件与 `--json`。

    参数：
        见字段注释。

    返回：无。

    异常：无。

    副作用：无。
    """

    # 失败阶段名；None 表示全过
    failed_stage: str | None = None
    # 失败码，如 gate_failure / data_missing
    failed_code: str = ""
    # 面向人的失败摘要
    failed_message: str = ""
    # 失败阶段的退出码（2 或 3）
    failed_exit_code: int = 2
    # 各阶段的结果摘要，键为阶段名；在 `__init__` 里赋值（可变默认值不能挂在类属性上）
    messages: dict[str, str]
    # 三份交易员载荷，阶段 7 要用
    trader_payloads: dict[str, dict[str, Any]]
    # 筛选摘要，阶段 7 要用
    screen_payload: dict[str, Any]
    # 全轮校验结论；未跑到该阶段时为空
    gates: GateResult | None = None
    # `--commit` 的落库结果；未给该开关时为 None（`--json` 里据此输出 enabled=false）
    commit: dict[str, Any] | None = None
    # report=legacy 时置真（邮件阶段已移出编排，此字段只供摘要与追溯）
    report_legacy: bool = False

    def __init__(self) -> None:
        """初始化空结果。

        功能：把可变默认值放在实例上，避免类属性共享。
        参数：无。
        返回：无。
        异常：无。
        副作用：无。
        """
        self.messages = {}
        self.trader_payloads = {}
        self.screen_payload = {}
        self.gates = None
        self.commit = None
        self.failed_stage = None
        self.failed_code = ""
        self.failed_message = ""
        self.failed_exit_code = 2
        self.report_legacy = False


def _drive(
    progress: RunProgress,
    args: argparse.Namespace,
    as_of: date,
    as_of_text: str,
    as_of_compact: str,
    out_dir: Path,
) -> _Outcome:
    """阶段 1~8 的线性推进。

    功能：
        每阶段开始写一次进度、结束写一次；失败立即返回（下游保持 PENDING）。
        2026-12-29 21:33 起「邮件」阶段已移出编排，这里只推进八个阶段。

    参数：
        progress: 进度对象。
        args: 命令行参数。
        as_of: 跑批日。
        as_of_text: 跑批日文本。
        as_of_compact: 跑批日紧凑形式。
        out_dir: 当日产物目录。

    返回：结果载体（`failed_stage` 非空表示失败）。

    异常：无（阶段异常被收进结果）。

    副作用：写进度文件与各阶段产物。
    """
    outcome = _Outcome()

    # ---------- 阶段 1：采集行情 ----------
    if not _stage_collect(progress, outcome, args, as_of_compact):
        return outcome

    # ---------- 阶段 2：派生层生产 ----------
    if not _stage_hubbuild(progress, outcome, args, as_of):
        return outcome

    # ---------- 阶段 3：派生层灌库 ----------
    if not _stage_ingest_hub(progress, outcome, args, as_of):
        return outcome

    # ---------- 阶段 4：数据门禁 ----------
    if not _stage_check(progress, outcome, args, as_of):
        return outcome

    # ---------- 阶段 5：选股 ----------
    if not _stage_screen(progress, outcome, args, as_of, as_of_compact, out_dir):
        return outcome

    # ---------- 阶段 6：交易员决策 ----------
    if not _stage_traders(
        progress, outcome, args, as_of, as_of_text, as_of_compact, out_dir
    ):
        return outcome

    # ---------- 阶段 7：全轮校验（阶段 7 时点，报告两项 DEFERRED） ----------
    if not _stage_gates(progress, outcome, args, as_of, as_of_compact, out_dir):
        return outcome

    # ---------- 阶段 8：报告（不含发信） ----------
    if not _stage_report(
        progress, outcome, args, as_of, as_of_text, as_of_compact, out_dir
    ):
        return outcome

    # ---------- 阶段 8 后复核：附件指纹与两处副本 ----------
    if not _stage_gates_recheck(progress, outcome, args, as_of, as_of_compact, out_dir):
        return outcome

    return outcome


def _invoke_stage(handler: Any, stage_args: argparse.Namespace) -> tuple[int, str]:
    """转调一个子命令处理函数，把它的标准输出收走再改道到标准错误。

    功能：
        被转调的子命令在 `--json` 下都会往**标准输出**打一行 JSON（`collect` /
        `check` / `screen` / `report` 四处的契约形态都是这样）。而 `run --json`
        的契约 D.1 规定标准输出**只允许 `run` 自己那一行**结果 JSON——子命令那四行
        混进去会让 `json.loads(stdout)` 直接失败。

        所以这里在调用期间把标准输出接到一个缓冲区，调用完再把缓冲区内容整段写到
        标准错误。子命令的实现一个字都不用改（它们各自的契约形态保持不变，单独跑时
        照旧打 stdout），而 `run` 的标准输出保持干净；子命令的 JSON 也没丢，它连同
        人读日志一起落在标准错误里，排查时照样能看。

        **缓冲区内容回给调用方**：阶段 4 需要用它区分「派生层当日份缺失」（契约
        要求退 3、`error.code=data_missing`）与「数据在但不对」（退 2、`gate_failure`），
        而这个区分只有 `check` 的结果 JSON 里有。不解析就没有依据，只能一律猜 2。

    参数：
        handler: 子命令处理函数，如 `commands.cmd_check`。
        stage_args: 为该子命令组装的命名空间。

    返回：
        `(退出码, 子命令写往标准输出的原文)`。后者为空串表示该子命令没往 stdout
        写东西（文本模式下人读摘要走的就是 stdout，故不会为空）。

    异常：无（子命令项目异常由调用方按阶段分别捕获）。

    副作用：写标准错误；被调用的子命令自身的副作用照旧。
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = int(handler(stage_args))
    captured = buffer.getvalue()
    if captured:
        print(captured, file=sys.stderr, end="" if captured.endswith("\n") else "\n")
    return code, captured


def _log(args: argparse.Namespace, line: str) -> None:
    """按 `--json` 与否把人读日志写到正确的流上。

    功能：
        契约 D.1 规定 `--json` 时**标准输出只允许一行 JSON**，其余人读内容一律
        改走标准错误。所有阶段摘要都必须经本函数打印，否则 `--json` 模式下
        `json.loads(stdout)` 会因前面那几行摘要素直接失败。

    参数：
        args: 命令行参数（取 `json_output`）。
        line: 要打印的一行。

    返回：无。

    异常：无。

    副作用：写标准输出或标准错误。
    """
    print(line, file=sys.stderr if args.json_output else sys.stdout)


def _result_payload(
    progress: RunProgress,
    outcome: _Outcome,
    out_dir: Path,
    elapsed: float,
    exit_code: int,
) -> dict[str, Any]:
    """组装契约 L1527-1538 规定的 `--json` 结果对象。

    功能：
        字段逐项取契约：`as_of`、`stages[]`（`name`/`status`/`elapsed_sec`，成功与
        失败阶段另带 `detail`）、`total_elapsed_sec`、`failed_json`、`progress_json`，
        另加 `ok`/`exit_code` 与失败时的 `code`/`message`（与其它命令的 `--json` 同形）。

        `stages[].status` 只取 `OK`/`FAIL`/`SKIP`——契约明确 `PENDING`/`RUNNING`
        不会出现在跑完的结果里，故未跑到的下游阶段在这里**剔掉**，不原样照搬进度文件。

    参数：
        progress: 进度对象（取阶段状态与产物路径）。
        outcome: 结果载体（取失败码与消息）。
        out_dir: 当日产物目录。
        elapsed: 总耗时（秒）。
        exit_code: 最终退出码。

    返回：可直接 `json.dumps` 的字典。

    异常：无。

    副作用：无（只读内存状态）。
    """
    stages: list[dict[str, Any]] = []
    for item in progress.state["stages"]:
        status = str(item["status"])
        if status not in ("OK", "FAIL", "SKIP"):
            continue
        entry: dict[str, Any] = {
            "name": item["name"],
            "status": status,
            "elapsed_sec": item["elapsed_sec"],
        }
        if status in ("OK", "FAIL"):
            entry["detail"] = item["message"]
        stages.append(entry)
    payload: dict[str, Any] = {
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "as_of": progress.state["as_of"],
        "stages": stages,
        "total_elapsed_sec": elapsed,
        "failed_json": (
            str(out_dir / FAILED_FILE_NAME)
            if outcome.failed_stage is not None
            else None
        ),
        "progress_json": str(out_dir / "run_progress.json"),
    }
    if outcome.failed_stage is not None:
        payload["code"] = outcome.failed_code
        payload["message"] = outcome.failed_message
        payload["error"] = dict(progress.state.get("error") or {})
    payload["commit"] = _commit_result(outcome)
    return payload


def _commit_result(outcome: _Outcome) -> dict[str, Any]:
    """给出 `--json` 里的 `commit` 块（契约 §9.0.2 可观测项 ②）。

    功能：
        关时给 `{"enabled": false}`——键必须在、值要能自明「本轮没落库」；
        开时给四表增量、三账户现金合计与 `insert`/`skip` 计数。

    参数：
        outcome: 结果载体（取阶段 6 写下的 `commit`）。

    返回：可直接 `json.dumps` 的字典。

    异常：无。

    副作用：无（只读内存状态，且复制一层避免外部改到载体）。
    """
    if outcome.commit is None:
        return {"enabled": False}
    return dict(outcome.commit)


def _mark_failure(
    progress: RunProgress,
    outcome: _Outcome,
    stage: str,
    code: str,
    message: str,
    exit_code: int,
) -> None:
    """把某阶段记为失败并写进结果载体。

    功能：
        同时推进度（`end(FAIL)`）与结果对象，避免两处各写一遍导致不一致。
        门禁类失败还要写 `FAILED.json`（契约 L463），这一步在 `_finish_failure` 里做。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        stage: 阶段名。
        code: 失败码。
        message: 面向人的摘要。
        exit_code: 该阶段的真实退出码。

    返回：无。

    异常：无。

    副作用：写一次进度文件。
    """
    progress.end(stage, "FAIL", message)
    outcome.failed_stage = stage
    outcome.failed_code = code
    outcome.failed_message = message
    outcome.failed_exit_code = exit_code


def _expected_collect_total() -> int | None:
    """取本轮采集的应抓只数：全池个股 + ETF + 指数（W300）。

    功能：
        供采集阶段开始前把 `progress` 置成 `0/应抓只数`。`load_universe()` 读不到
        源清单时返回 `None`，调用方就保持 `begin()` 时写下的 `0/1`——不编造总数，
        因为 `cmd_collect` 自己会按同样顺序抛出 `DataMissingError` 并把阶段判失败。

    参数：无。

    返回：
        应抓只数（正整数），或 `None` 表示 universe 源缺失、无法得知总数。

    异常：无（源缺失被转成 `None`）。

    副作用：只读 universe 源文件。
    """
    try:
        universe = fetch.load_universe()
    except DataMissingError:
        return None
    return len(universe) + len(fetch.ETF_CODES) + len(fetch.INDEX_CODES)


def _make_collect_sink(progress: RunProgress) -> Callable[[int, int], None]:
    """造采集阶段的进度回调：按 `PROGRESS_MIN_INTERVAL_SEC` 节流落盘（W300）。

    功能：
        抓全池时每完成一只就回调一次（约 4600 次），每次都写进度文件代价过大。
        节流规则：第一次必写；最后一次（`done == total`）必写，保证结案前进度
        做满；其余情况距上次落盘不足 `PROGRESS_MIN_INTERVAL_SEC` 秒就跳过。
        不按时间估算任何百分比——只写回调送来的真实计数。

    参数：
        progress: 进度对象。

    返回：
        回调 `(done, total) -> None`。

    异常：无（`set_progress` 的校验异常不吞，原样上抛）。

    副作用：每次放行写一次进度文件。
    """
    last_written: list[float | None] = [None]

    def _sink(done: int, total: int) -> None:
        """节流后把一次真实计数写进进度文件。"""
        now = time.monotonic()
        is_last = total > 0 and done >= total
        previous = last_written[0]
        if (
            previous is not None
            and not is_last
            and now - previous < PROGRESS_MIN_INTERVAL_SEC
        ):
            return
        progress.set_progress(STAGE_COLLECT, done, total)
        last_written[0] = now

    return _sink


@contextlib.contextmanager
def _collect_progress_hook(sink: Callable[[int, int], None]) -> Iterator[None]:
    """调用期间给 `fetch.collect_all` 注入进度回调，退出即还原（W300）。

    功能：
        流水线经 `commands.cmd_collect` 间接调 `fetch.collect_all(out_dir, workers=…)`，
        而该处不在本单改动边界内。故在调用期间临时替换模块属性：仅当原函数签名
        含 `on_progress` 形参时才注入回调，签名不含（旧替身）就原样转调，避免
        测试里的 `fake_collect_all(out_dir, workers)` 被多传参数打断。`finally`
        无条件还原，即使子命令抛异常也不把替身留在模块上。

    参数：
        sink: 进度回调 `(done, total) -> None`。

    返回：上下文管理器，无返回值。

    异常：无（被调函数自身的异常原样外抛）。

    副作用：临时改写 `stockgroup.data.fetch.collect_all` 属性，退出时还原。
    """
    original = fetch.collect_all
    try:
        accepts_progress = "on_progress" in inspect.signature(original).parameters
    except (TypeError, ValueError):
        accepts_progress = False
    if accepts_progress:

        def _wrapped(*a: Any, **kw: Any) -> Any:
            """带回调转调原 `collect_all`；调用方已显式给回调时尊重之。"""
            kw.setdefault("on_progress", sink)
            return original(*a, **kw)

        fetch.collect_all = _wrapped  # type: ignore[assignment]
    try:
        yield
    finally:
        fetch.collect_all = original  # type: ignore[assignment]


def _stage_collect(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of_compact: str,
) -> bool:
    """阶段 1：采集行情（等价命令 12 `collect`）。

    功能：
        转调 `cmd_collect`，用一份合成的 `argparse.Namespace` 把参数固定成流水线
        该有的值（`--json` 必开、`--out` 用默认值、并发取 `COLLECT_WORKERS`）。
        `cmd_collect` 的返回码 0 才算通过；2/3 直接透传。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只取 `db`）。
        as_of_compact: 跑批日紧凑形式（仅用于日志）。

    返回：True 表示该阶段通过。

    异常：无。

    副作用：抓数、落盘、写 `bar` 表、写进度（首版 `begin` 已由 `run_pipeline`
        在取锁后、进本阶段前写好，这里只负责 `end`）。
    """
    collect_args = argparse.Namespace(
        as_of=None,
        workers=COLLECT_WORKERS,
        out=None,
        db=args.db,
        json_output=True,
    )
    # W300：开始前把步骤内计数置成 0/应抓只数；取不到应抓只数则保持 begin 的 0/1
    expected_total = _expected_collect_total()
    if expected_total is not None:
        progress.set_progress(STAGE_COLLECT, 0, expected_total)
    try:
        with _collect_progress_hook(_make_collect_sink(progress)):
            code, _ = _invoke_stage(commands.cmd_collect, collect_args)
    except DataMissingError as err:
        _mark_failure(progress, outcome, STAGE_COLLECT, "data_missing", str(err), 3)
        return False
    except GateFailure as err:
        _mark_failure(progress, outcome, STAGE_COLLECT, "gate_failure", str(err), 2)
        return False
    except UsageError as err:
        _mark_failure(progress, outcome, STAGE_COLLECT, "usage_error", str(err), 1)
        return False
    if code != 0:
        _mark_failure(
            progress,
            outcome,
            STAGE_COLLECT,
            "fetch_failed",
            f"采集未通过，退出码 {code}",
            code if code in (1, 2, 3) else 2,
        )
        return False
    # `cmd_collect` 在 `--json` 下把结果打在 stdout，这里不解析它（解析会与契约
    # D.5.3 的单行 JSON 绑死，改一处就崩两处）；摘要直接取池内只数事实
    message = f"采集完成，落盘目录 {_display_path(config.COLLECT_OUT_DIR)}"
    progress.end(STAGE_COLLECT, "OK", message)
    outcome.messages[STAGE_COLLECT] = message
    _log(args, f"[run] {STAGE_COLLECT}  OK  {message}")
    return True


def _invoke_hub_stage(
    progress: RunProgress,
    outcome: _Outcome,
    stage: str,
    handler: Any,
    stage_args: argparse.Namespace,
) -> tuple[bool, str]:
    """转调一个派生层子命令，把异常与退出码映射成阶段失败。

    功能：
        派生层生产与派生层灌库两步共用同一套失败映射：项目异常按类型归到
        `data_missing`/3、`gate_failure`/2、`usage_error`/1；返回码非 0 时按
        1/2/3 对应 usage_error/gate_failure/data_missing，其余一律 `fetch_failed`/2
        （沿用 `_stage_collect` 的 `code in (1,2,3)` 规则）。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        stage: 阶段名（派生层生产 / 派生层灌库）。
        handler: 子命令处理函数。
        stage_args: 为该子命令组装的命名空间。

    返回：
        `(是否通过, 子命令写往标准输出的原文)`；失败时第二项为空串。

    异常：无（项目异常已转成失败记录）。

    副作用：写进度文件；被调用的子命令自身副作用照旧。
    """
    try:
        code, stdout_text = _invoke_stage(handler, stage_args)
    except DataMissingError as err:
        _mark_failure(progress, outcome, stage, "data_missing", str(err), 3)
        return False, ""
    except GateFailure as err:
        _mark_failure(progress, outcome, stage, "gate_failure", str(err), 2)
        return False, ""
    except UsageError as err:
        _mark_failure(progress, outcome, stage, "usage_error", str(err), 1)
        return False, ""
    if code != 0:
        code_names: dict[int, str] = {
            1: "usage_error",
            2: "gate_failure",
            3: "data_missing",
        }
        _mark_failure(
            progress,
            outcome,
            stage,
            code_names.get(code, "fetch_failed"),
            f"{stage}未通过，退出码 {code}",
            code if code in (1, 2, 3) else 2,
        )
        return False, ""
    return True, stdout_text


def _hub_is_program() -> bool:
    """判派生层开关是否 program（只经 `config.hub_root()` 这一个裁决点）。

    功能：
        契约 A-07 要求 hub 开关只在 `config.py` 读一次，消费方一律不得再读；
        `hub_root()` 在 program 返回自产的 `DATA_HUB_BUILT_DIR`、legacy 返回
        只读区的派生层根，故以「是否等于自产目录」判定，不新开第二个真相源。

    参数：无。

    返回：True 表示 `hub=program`。

    异常：
        `ContractError`: switches.json 损坏或取值非法（由 `hub_root()` 抛出）。

    副作用：只读 switches.json。
    """
    return config.hub_root() == config.DATA_HUB_BUILT_DIR


def _hubbuild_summary(stdout_text: str, as_of: date) -> tuple[str, str]:
    """解析 build-hub 的 `--json` 结果并复核 12 份当日 meta。

    功能：
        契约 §9.1 阶段 2 的成功判据：`--json` 的 `datasets` 键集 == 全部已实现数据集键、
        `as_of` == 目标日，且落盘的每份当日 meta 的 `as_of` 也等于目标日。任一条
        不满足即判不通过——命令返回 0 不等于产物齐，不补数、不兜底。

    参数：
        stdout_text: 子命令写往标准输出的原文（`--json` 下是一行 JSON）。
        as_of: 目标交易日。

    返回：
        `(成功摘要, 失败原因)`；失败原因为空串表示通过。

    异常：无（解析失败被转成失败原因）。

    副作用：只读 `config.DATA_HUB_BUILT_DIR` 下的当日 meta 文件。
    """
    try:
        payload = json.loads(stdout_text.strip())
    except (ValueError, TypeError):
        return "", "派生层生产的产出摘要读不懂（不是合法 JSON）"
    datasets = payload.get("datasets") if isinstance(payload, dict) else None
    keys: list[str] = (
        [
            item["key"]
            for item in datasets
            if isinstance(item, dict) and isinstance(item.get("key"), str)
        ]
        if isinstance(datasets, list)
        else []
    )
    expected_day = as_of.isoformat()
    if sorted(keys) != sorted(DATASETS) or len(keys) != len(DATASETS):
        return "", f"派生层生产的数据集不是全 {len(DATASETS)} 个（实际 {len(keys)} 个）"
    if payload.get("as_of") != expected_day:
        return "", f"派生层生产的 as_of 不是目标日 {expected_day}"
    compact = as_of.strftime(config.DATE_FORMAT_COMPACT)
    for key in DATASETS:
        spec = DATASET_SPECS.get(key)
        meta_path = (
            (
                config.DATA_HUB_BUILT_DIR
                / spec.subdir
                / f"{spec.prefix}_{compact}.meta.json"
            )
            if spec is not None
            else None
        )
        if meta_path is None or not meta_path.is_file():
            return "", f"派生层生产的 {key} 当日份 meta 缺失"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "", f"派生层生产的 {key} 当日份 meta 读不懂"
        if not isinstance(meta, dict) or meta.get("as_of") != expected_day:
            return "", f"派生层生产的 {key} 当日份 meta 的 as_of 不是目标日"
    gaps_total = payload.get("gaps_total")
    summary = f"派生层生产完成，{len(DATASETS)} 个数据集"
    if isinstance(gaps_total, int):
        summary = f"{summary}，gaps={gaps_total}"
    return summary, ""


def _stage_hubbuild(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
) -> bool:
    """阶段 2：派生层生产（等价命令 18 `build-hub`）。

    功能：
        转调 `cmd_build_hub`，显式给齐 `--only` 全部数据集键（缺省只有 W1 三键）、
         `--out` 取 `config.DATA_HUB_BUILT_DIR`、`--src` 取 `config.COLLECT_OUT_DIR`。
        `hub=legacy` 时记 `SKIP`（不调命令、不写自产目录），与 `gate=legacy` 同向。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只用于 `_log`）。
        as_of: 跑批日。

    返回：True 表示该阶段通过。

    异常：无。

    副作用：写派生层当日份、进度文件；被调用的子命令副作用照旧。
    """
    if not _hub_is_program():
        message = "hub=legacy：跳过派生层生产"
        progress.skip(STAGE_HUBBUILD, message)
        outcome.messages[STAGE_HUBBUILD] = message
        _log(args, f"[run] {STAGE_HUBBUILD}  SKIP  {message}")
        return True
    progress.begin(STAGE_HUBBUILD, "生产当日派生层数据")
    build_args = argparse.Namespace(
        as_of=as_of,
        out=str(config.DATA_HUB_BUILT_DIR),
        src=str(config.COLLECT_OUT_DIR),
        only=",".join(DATASETS),
        skip=None,
        workers=DEFAULT_WORKERS,
        db=None,
        json_output=True,
    )
    ok, stdout_text = _invoke_hub_stage(
        progress, outcome, STAGE_HUBBUILD, commands.cmd_build_hub, build_args
    )
    if not ok:
        return False
    message, error = _hubbuild_summary(stdout_text, as_of)
    if error:
        _mark_failure(progress, outcome, STAGE_HUBBUILD, "gate_failure", error, 2)
        return False
    progress.end(STAGE_HUBBUILD, "OK", message)
    outcome.messages[STAGE_HUBBUILD] = message
    _log(args, f"[run] {STAGE_HUBBUILD}  OK  {message}")
    return True


def _stage_ingest_hub(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
) -> bool:
    """阶段 3：派生层灌库（等价命令 4 `ingest-hub`）。

    功能：
        转调 `cmd_ingest_hub` 灌当日单日区间，目标库显式取 `config.HUB_DB_PATH`
        （不给 `hub_db` 时 `--db` 会灌进行情库）。`hub=legacy` 时记 `SKIP`。
        命令返回 0 还要求标准输出里有那两行 `[ingest-hub]` 汇总，缺了判不通过。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只用于 `_log`）。
        as_of: 跑批日。

    返回：True 表示该阶段通过。

    异常：无。

    副作用：写派生层库、进度文件；被调用的子命令副作用照旧。
    """
    if not _hub_is_program():
        message = "hub=legacy：跳过派生层灌库"
        progress.skip(STAGE_INGEST_HUB, message)
        outcome.messages[STAGE_INGEST_HUB] = message
        _log(args, f"[run] {STAGE_INGEST_HUB}  SKIP  {message}")
        return True
    progress.begin(STAGE_INGEST_HUB, "灌入当日派生层库")
    ingest_args = argparse.Namespace(
        date_from=as_of,
        date_to=as_of,
        hub_db=str(config.HUB_DB_PATH),
        db=None,
        json_output=True,
    )
    ok, stdout_text = _invoke_hub_stage(
        progress, outcome, STAGE_INGEST_HUB, commands.cmd_ingest_hub, ingest_args
    )
    if not ok:
        return False
    lines = [
        line for line in stdout_text.splitlines() if line.startswith("[ingest-hub]")
    ]
    if len(lines) < 2:
        message = "派生层灌库没有返回两行汇总"
        _mark_failure(progress, outcome, STAGE_INGEST_HUB, "gate_failure", message, 2)
        return False
    message = "派生层灌库完成，写入 1 个交易日"
    progress.end(STAGE_INGEST_HUB, "OK", message)
    outcome.messages[STAGE_INGEST_HUB] = message
    _log(args, f"[run] {STAGE_INGEST_HUB}  OK  {message}")
    return True


def _stage_check(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
) -> bool:
    """阶段 4：数据门禁（等价命令 5 `check`）。

    功能：
        转调 `cmd_check`。派生层当日份未就绪时按契约 L443 记 `data_missing`、退 3
        ——UI 显示「派生层未就绪，请先让数据整理员出数」，不得显示成程序故障。
        `cmd_check` 对「缺当日份」与「数据在但不对」的退出码都是 2，故用它的结果
        明细区分（见 `_check_missing_daily`）。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只取 `db`，`check` 不读库但保留一致性）。
        as_of: 跑批日。

    返回：True 表示通过。

    异常：无。

    副作用：只读派生层；写进度。
    """
    progress.begin(STAGE_CHECK, "校验派生层当日份与 meta")
    # gate=legacy：阶段 4 不调 cmd_check，直接记 OK（run_check 一次都不调）
    if not check.gate_enabled():
        message = "gate=legacy：跳过数据门禁（check.run_check 未调用）"
        progress.end(STAGE_CHECK, "OK", message)
        outcome.messages[STAGE_CHECK] = message
        _log(args, f"[run] {STAGE_CHECK}  OK  {message}")
        return True
    check_args = argparse.Namespace(as_of=as_of, db=args.db, json_output=True)
    try:
        code, stdout_text = _invoke_stage(commands.cmd_check, check_args)
    except DataMissingError as err:
        _mark_failure(progress, outcome, STAGE_CHECK, "data_missing", str(err), 3)
        return False
    except GateFailure as err:
        _mark_failure(progress, outcome, STAGE_CHECK, "gate_failure", str(err), 2)
        return False
    if code != 0:
        # 契约 L443 把「派生层当日份未就绪」单列成退 3 / `data_missing`，与「数据在
        # 但不对」的退 2 必须可区分：UI 对前者显示「请先让数据整理员出数」，不显示成
        # 程序故障。`cmd_check` 对这两种情况的退出码都是 2，唯一依据是它的结果 JSON
        # 里 `details[].message` 是否含「缺当日份」（`data/check.py:552` 的原文）。
        missing = _check_missing_daily(stdout_text)
        if missing:
            _mark_failure(progress, outcome, STAGE_CHECK, "data_missing", missing, 3)
            return False
        _mark_failure(
            progress,
            outcome,
            STAGE_CHECK,
            "gate_failure",
            f"数据门禁未过（FAIL 或 mismatch 非 0），退出码 {code}",
            code if code in (1, 2, 3) else 2,
        )
        return False
    message = "FAIL=0 mismatch=0"
    progress.end(STAGE_CHECK, "OK", message)
    outcome.messages[STAGE_CHECK] = message
    _log(args, f"[run] {STAGE_CHECK}  OK  {message}")
    return True


def _check_missing_daily(stdout_text: str) -> str:
    """从 `check` 的结果 JSON 里判断失败是否因「派生层当日份缺失」而起。

    功能：
        契约把「派生层当日份未就绪」定为退 3 / `error.code=data_missing`，UI 对
        它显示「请先让数据整理员出数」；而 `cmd_check` 对「缺当日份」与「数据在
        但不对」都返回 2，两者只能用明细区分。

        判据取 `data/check.py:552` 那句失败的原文「缺当日份」（不含退回 latest 的
        路径——该模块已明确删掉那条路）。只要有一条明细命中，就判为数据缺失：
        当日份都没到，其余校验本来就无从谈起，先报「没到」比报「不对」准确。

    参数：
        stdout_text: `cmd_check` 在 `--json` 下写到标准输出的那行 JSON。

    返回：
        命中时返回面向人的一句（带首个缺失数据集），未命中的返回空串。

    异常：无（JSON 坏、字段缺都按未命中处理，退回 exit 2 的通路）。

    副作用：无。
    """
    try:
        payload = json.loads(stdout_text)
    except (json.JSONDecodeError, TypeError):
        return ""
    details = payload.get("details")
    if not isinstance(details, list):
        return ""
    for item in details:
        if not isinstance(item, dict):
            continue
        message = str(item.get("message") or "")
        if "缺当日份" in message:
            return f"派生层当日份未就绪，请先让数据整理员出数：{message}"
    return ""


def _stage_screen(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
    as_of_compact: str,
    out_dir: Path,
) -> bool:
    """阶段 5：选股（等价命令 7 `screen`）。

    功能：
        转调 `cmd_screen`，随后把当日 `screen_<d>.json` 读回来存进结果载体——
        阶段 7 的「分档合计」与「十判据计数」要用它，且必须是**落盘的那一份**，
        不能另算一遍（否则两项校验变成自己比自己）。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只取 `db`）。
        as_of: 跑批日。
        as_of_compact: 紧凑形式，用于定位产物。
        out_dir: 当日产物目录。

    返回：True 表示通过。

    异常：无。

    副作用：写两份产物（全量明细、筛选摘要）与进度。
    """
    progress.begin(STAGE_SCREEN, "十判据 + 两套口径分档")
    screen_args = argparse.Namespace(
        as_of=as_of, db=args.db, json_output=True, detail_csv=None
    )
    try:
        code, _ = _invoke_stage(commands.cmd_screen, screen_args)
    except DataMissingError as err:
        _mark_failure(progress, outcome, STAGE_SCREEN, "data_missing", str(err), 3)
        return False
    except GateFailure as err:
        _mark_failure(progress, outcome, STAGE_SCREEN, "gate_failure", str(err), 2)
        return False
    if code != 0:
        _mark_failure(
            progress,
            outcome,
            STAGE_SCREEN,
            "gate_failure",
            f"筛选自检未过，退出码 {code}",
            code if code in (1, 2, 3) else 2,
        )
        return False

    screen_path = out_dir / product_names(as_of_compact)["screen_json"]
    try:
        outcome.screen_payload = json.loads(screen_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        _mark_failure(
            progress,
            outcome,
            STAGE_SCREEN,
            "gate_failure",
            f"筛选摘要读不动：{err}",
            2,
        )
        return False

    main_block = outcome.screen_payload.get("main") or {}
    east_block = outcome.screen_payload.get("east") or {}
    pool = outcome.screen_payload.get("pool")
    message = (
        f"pool={pool} main A={main_block.get('A')} B={main_block.get('B')} "
        f"C={main_block.get('C')} D={main_block.get('D')} sum={main_block.get('sum')}；"
        f"east sum={east_block.get('sum')}"
    )
    progress.end(STAGE_SCREEN, "OK", message)
    outcome.messages[STAGE_SCREEN] = message
    _log(args, f"[run] {STAGE_SCREEN}  OK  {message}")
    return True


def _count_rows(conn: Any) -> dict[str, int]:
    """读 `--commit` 关心的四张表的当前行数。

    功能：
        作为落库前后的比对基准：差值才是「本轮写了多少行」，绝对值会被历史数据干扰。
        四张表名取自 `COMMIT_TABLE_NAMES`，与契约 §9.0.2 列的四个名字同源。

    参数：
        conn: 已打开的连接。

    返回：表名到行数的字典。

    异常：
        `sqlite3.OperationalError`: 表不存在（迁移没跑）时抛出，不吞。

    副作用：只读。
    """
    return {
        name: int(conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0])
        for name in COMMIT_TABLE_NAMES
    }


def _account_cash(conn: Any, account_id: str) -> int:
    """读某账户的现金（分）。

    功能：
        现金是落库的第五处持久状态，必须与四表一起比对变化量。
        账户行缺失按 0 处理会掩盖问题，故直接抛错。

    参数：
        conn: 已打开的连接。
        account_id: 账户标识。

    返回：`cash_cents` 整数（分）。

    异常：
        `GateFailure`: 该账户没有 `account` 行。

    副作用：只读。
    """
    row = conn.execute(
        "SELECT cash_cents FROM account WHERE id = ?", (account_id,)
    ).fetchone()
    if row is None:
        raise GateFailure(f"account 表缺账户行：{account_id}")
    return int(row[0])


def _commit_one_trader(
    conn: Any,
    account: Any,
    payload: dict[str, Any],
    as_of: date,
    as_of_text: str,
    port: Any = None,
) -> dict[str, Any]:
    """把一位交易员的已定价卖出决策落库，并给出四表与现金的变化量。

    功能：
        直接转调 `cli/trader_run.py::_commit_sells`——落库判据、事务、幂等与
        `trader --commit` 完全同一份实现，本模块不重复实现任何落库逻辑（分层铁律）。
        变化量在落库前后各取一次快照相减，回执里的数字是**本轮增量**而不是表总行数。

    参数：
        conn: 该交易员独占的连接（事务要用它，调用方须在 `finally` 之前调用）。
        account: 该交易员的账户。
        payload: `build_payload` 的产物，取其中的 `orders`。
        as_of: 交易日（`date`）。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：
        `{"tables": {表名: 行数增量}, "cash_cents": 现金增量,
        "receipts": {"insert": N, "skip": N}}`。

    异常：
        `GateFailure`: 持仓行缺失、卖出股数超持仓、现金重放为负、账户行缺失。
        `sqlite3.IntegrityError`: 列约束或外键被违反（整笔已回滚）。

    副作用：写四表与 `account.cash_cents`；事务提交或整体回滚。
    """
    before_tables = _count_rows(conn)
    before_cash = _account_cash(conn, str(account.account_id))
    # Q-6 共用入口：sell 落库 + 棘轮/stopcount 刷新（refresh 需 port，缺省为 None 时跳过刷新）
    writes = trader_run.commit_one(conn, account, payload, as_of, as_of_text, port)
    receipts = writes["receipts"]
    after_tables = _count_rows(conn)
    after_cash = _account_cash(conn, str(account.account_id))
    return {
        "tables": {
            name: after_tables[name] - before_tables[name]
            for name in COMMIT_TABLE_NAMES
        },
        "cash_cents": after_cash - before_cash,
        "receipts": {
            "insert": sum(1 for item in receipts if item.get("action") == "insert"),
            "skip": sum(1 for item in receipts if item.get("action") == "skip"),
        },
    }


def _blank_commit_totals() -> dict[str, Any]:
    """给出 `--commit` 汇总的零值骨架。

    功能：
        三位交易员的落库增量要相加，故先备一份全零的累加器；
        `tables` 的键集固定取 `COMMIT_TABLE_NAMES`，避免某位没写该表时缺键。

    参数：无。

    返回：
        `{"tables": {表名: 0}, "cash_cents": 0, "receipts": {"insert": 0, "skip": 0}}`。

    异常：无。

    副作用：无。
    """
    return {
        "tables": dict.fromkeys(COMMIT_TABLE_NAMES, 0),
        "cash_cents": 0,
        "receipts": {"insert": 0, "skip": 0},
    }


def _merge_commit_totals(totals: dict[str, Any], part: dict[str, Any]) -> None:
    """把一位交易员的落库增量并进汇总累加器（原地修改）。

    功能：
        四表行数、现金、`insert`/`skip` 计数逐项相加；不覆盖，只累加。

    参数：
        totals: `_blank_commit_totals()` 产出的累加器。
        part: `_commit_one_trader()` 的返回值。

    返回：无。

    异常：无。

    副作用：修改 `totals` 的三处计数。
    """
    for name in COMMIT_TABLE_NAMES:
        totals["tables"][name] += int(part["tables"][name])
    totals["cash_cents"] += int(part["cash_cents"])
    totals["receipts"]["insert"] += int(part["receipts"]["insert"])
    totals["receipts"]["skip"] += int(part["receipts"]["skip"])


def _write_trader_payload(
    out_dir: Path, trader_id: str, as_of_compact: str, payload: dict[str, Any]
) -> None:
    """把一位交易员的载荷写成 `trader_<id>_<d>.json`（`data-model.md:19`）。

    功能：
        UTF-8、`indent=2`、LF 换行，与其余产物文件的写法保持一致。

    参数：
        out_dir: 当日产物目录。
        trader_id: 交易员标识。
        as_of_compact: 紧凑日期，用于文件名。
        payload: `build_payload` 的产物。

    返回：无。

    异常：
        `OSError`: 目录不存在或写不进（不吞：产物写不成整轮就是假的）。

    副作用：写一个文件。
    """
    target = out_dir / f"trader_{trader_id}_{as_of_compact}.json"
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _run_one_trader(
    db_path: Path,
    trader_id: str,
    as_of: date,
    as_of_text: str,
    commit_enabled: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """跑一位交易员：出载荷，`--commit` 为真时顺手落库。

    功能：
        每位交易员独占一条连接（SQLite 连接不可跨线程共享），跑完即关。
        落库调用必须留在 `finally` 之前——事务要用这条连接，连接一关就写不进去。

    参数：
        db_path: 库文件路径。
        trader_id: 交易员标识。
        as_of: 跑批日。
        as_of_text: 跑批日文本。
        commit_enabled: 是否落库。

    返回：
        `(载荷, 落库增量或 None)`；`commit_enabled` 为假时第二项恒为 None。

    异常：
        `DataMissingError`: 库或必需表缺失。
        `GateFailure`: 账户行缺失、四等式不平、落库时持仓行缺失等。
        `sqlite3.IntegrityError`: 落库撞列约束或外键。

    副作用：`--commit` 时写四表与 `account.cash_cents`；否则只读。
    """
    conn = db.connect(db_path)
    port: HubDataPort | None = None
    try:
        trader_run.require_tables(conn, db_path)
        account = trader_run.load_account(conn, trader_id)
        port = HubDataPort(db_path)
        payload = trader_run.build_payload(conn, port, account, as_of, as_of_text)
        # 只消费 build_payload 的裁决结果：带 legacy 标记的产物不得落程序账本
        if commit_enabled and payload.get("legacy_artifact") is True:
            raise GateFailure(
                "trader=legacy：旧 Bot 交易员产物不得落程序账本（--commit 被拒绝）"
            )
        part = (
            _commit_one_trader(conn, account, payload, as_of, as_of_text, port)
            if commit_enabled
            else None
        )
    finally:
        if port is not None:
            port.close()
        conn.close()
    return payload, part


def _traders_message(totals: dict[str, Any], commit_enabled: bool) -> str:
    """拼阶段 6 的结果摘要。

    功能：
        基础文案恒为「三份载荷已落盘，四等式平」；`--commit` 时追加四表增量
        与三账户现金合计，落在 `run_progress.json` 的 `stages[].message`
        （即 `--json` 的 `stages[].detail`，契约 §9.0.2 可观测项 ①）。

    参数：
        totals: `--commit` 汇总累加器；关闭时内容不被读取。
        commit_enabled: 是否给了 `--commit`。

    返回：结果摘要文本。

    异常：无。

    副作用：无。
    """
    message = f"{' '.join(TRADER_IDS)} 三份载荷已落盘，四等式平"
    if not commit_enabled:
        return message
    detail = " ".join(
        f"{name}={totals['tables'][name]:+d}" for name in COMMIT_TABLE_NAMES
    )
    return f"{message}；commit {detail} cash={totals['cash_cents']:+d}"


def _do_one_trader(
    progress: RunProgress,
    outcome: _Outcome,
    db_path: Path,
    trader_id: str,
    as_of: date,
    as_of_text: str,
    as_of_compact: str,
    out_dir: Path,
    commit_enabled: bool,
    totals: dict[str, Any],
) -> bool:
    """跑一位交易员并落盘载荷；`--commit` 时把落库增量并进 `totals`。

    功能：
        把「跑决策 → 落 JSON → 累加落库增量」与三类异常的转失败处理收在一处，
        让 `_stage_traders` 的主循环只剩调用与判定。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        db_path: 库文件路径。
        trader_id: 交易员标识。
        as_of: 跑批日。
        as_of_text: 跑批日文本。
        as_of_compact: 紧凑日期（产物文件名用）。
        out_dir: 当日产物目录。
        commit_enabled: 是否落库。
        totals: 落库增量累加器（原地累加）。

    返回：True 表示该位通过；False 表示已由本函数把失败写进 `outcome`。

    异常：无（`DataMissingError`/`GateFailure`/`IntegrityError` 均在此转成失败阶段）。

    副作用：写一份交易员 JSON 与进度；`--commit` 时可能有落库写入。
    """
    try:
        payload, part = _run_one_trader(
            db_path, trader_id, as_of, as_of_text, commit_enabled
        )
    except DataMissingError as err:
        _mark_failure(progress, outcome, STAGE_TRADERS, "data_missing", str(err), 3)
        return False
    except (GateFailure, sqlite3.IntegrityError) as err:
        _mark_failure(
            progress, outcome, STAGE_TRADERS, "gate_failure", f"{trader_id}：{err}", 2
        )
        return False
    _write_trader_payload(out_dir, trader_id, as_of_compact, payload)
    outcome.trader_payloads[trader_id] = payload
    if part is not None:
        _merge_commit_totals(totals, part)
    return True


def _commit_snapshot(totals: dict[str, Any]) -> dict[str, Any]:
    """把累加器拍成一份与累加器脱钩的结果块。

    功能：
        给 `outcome.commit` 用。逐层复制 `tables` 与 `receipts`，使结果块不再持有
        累加器里的嵌套字典——否则后续累加会顺手改掉已经上报的数字，那就不再是
        「那一刻的快照」。

        老实说：当前调用点每跑完一位交易员就重拍一次，最后一次必然是最新值，
        所以浅拷贝在本实现里**看不出差别**（变异成浅拷贝，两条用例仍全绿，实测如此）。
        这里仍取逐层复制，是因为它把「快照」这件事写成了不依赖调用顺序的性质，
        以后若有人把重拍挪出循环，也不会悄悄退化成共享可变状态。

    参数：
        totals: `_blank_commit_totals()` 产出的累加器。

    返回：`{"enabled": true, "tables": {...}, "cash_cents": int, "receipts": {...}}`。

    异常：无。

    副作用：无（不修改入参）。
    """
    return {
        "enabled": True,
        "tables": dict(totals["tables"]),
        "cash_cents": int(totals["cash_cents"]),
        "receipts": dict(totals["receipts"]),
    }


def _account_equity(
    conn: sqlite3.Connection, trader_id: str, trade_date: str
) -> tuple[int, int, int, int]:
    """算一个账户当日的现金、持仓市值与两类兜底笔数。

    功能：
        现金取 `account.cash_cents`；持仓取价顺序（裁定 R-4）：
        ① 当日（`trade_date = as_of`）`bar` 收盘价；② 该日之前最近一个
        `trade_date < as_of` 且 `close_cents > 0` 的收盘价（停牌/未落库按前收盘计值）；
        ③ 连一条历史收盘价都没有，才退回 `cost_px_cents`。
        第②③类笔数分别返回，供调用方分别记日志——两类兜底是不同信号，不许合成一个数。

    参数：
        conn: 已打开的库连接（事务由调用方管）。
        trader_id: 账户 id（rightlong / leftlong / right）。
        trade_date: 交易日文本，'YYYY-MM-DD'。

    返回：
        (cash_cents, market_value_cents, last_close_rows, cost_fallback_rows)，
        金额一律整数分；last_close_rows 为按最近有效收盘价计值的笔数，
        cost_fallback_rows 为无任何历史收盘价、按成本价计值的笔数。

    异常：
        GateFailure: 账户行缺失（三账户恒存在，缺即库不完整）。

    副作用：只读 `account` / `holding` / `bar`，不写。
    """
    account_row = conn.execute(
        "SELECT cash_cents FROM account WHERE id = ?", (trader_id,)
    ).fetchone()
    if account_row is None:
        raise GateFailure(f"资金曲线快照：账户行缺失 {trader_id}")
    cash_cents = int(account_row["cash_cents"])
    # 只取还有数量的持仓行：qty=0 的历史行不参与市值，也不参与兜底计数
    holdings = conn.execute(
        "SELECT h.qty, h.cost_px_cents, "
        "(SELECT b.close_cents FROM bar b WHERE b.code = h.code "
        "AND b.kind = 'daily' AND b.trade_date = ?) AS close_cents, "
        "(SELECT b.close_cents FROM bar b WHERE b.code = h.code "
        "AND b.kind = 'daily' AND b.trade_date < ? AND b.close_cents > 0 "
        "ORDER BY b.trade_date DESC LIMIT 1) AS last_close_cents "
        "FROM holding h WHERE h.account_id = ? AND h.qty > 0",
        (trade_date, trade_date, trader_id),
    ).fetchall()
    market_value_cents = 0
    last_close_rows = 0
    cost_fallback_rows = 0
    for holding_row in holdings:
        qty = int(holding_row["qty"])
        close_cents = holding_row["close_cents"]
        if close_cents is not None:
            price_cents = int(close_cents)
        elif holding_row["last_close_cents"] is not None:
            # 当日无收盘价（停牌或未落库）：取该日前最近一个有效收盘价计值
            last_close_rows += 1
            price_cents = int(holding_row["last_close_cents"])
        else:
            # 连一条历史收盘价都没有：才退回成本价计市值
            cost_fallback_rows += 1
            price_cents = int(holding_row["cost_px_cents"])
        market_value_cents += qty * price_cents
    return (cash_cents, market_value_cents, last_close_rows, cost_fallback_rows)


def _write_equity_snapshot(db_path: Path, trade_date: str) -> tuple[int, int]:
    """写当日资金曲线快照：三账户各一行，同一交易日重跑按主键覆盖。

    功能：
        三账户对账落库完成后拍一张「当日净值照片」：现金取 `account.cash_cents`，
        持仓市值取 Σ(数量 × 当日 `bar` 收盘价)，总资产 = 现金 + 市值（整数分，
        精确相等，不引入 float）。当日无收盘价的持仓先取该日前最近一个有效收盘价，
        连历史收盘价都没有才按成本价 `cost_px_cents` 兜底；两类笔数分别返回给
        调用方记日志（裁定 R-4/R-5）——两类兜底是不同信号，不许静默、不许合成一个数。

        一个 `BEGIN IMMEDIATE` 事务写三行；`ON CONFLICT(account_id, trade_date)
        DO UPDATE` 保证同一交易日跑两次行数不变、数值等于最后一次的结果。
        写入时补 `created_at` / `updated_at`（UTC TEXT），UPSERT 只更新 `updated_at`，
        `created_at` 保留首次写入时间（裁定 R-3）。

    参数：
        db_path: 库文件路径。
        trade_date: 交易日文本，'YYYY-MM-DD'。

    返回：
        (last_close_rows, cost_fallback_rows)：按最近有效收盘价计值的笔数、
        无任何历史收盘价按成本价计值的笔数（两者都 0 表示全部取到当日收盘价）。

    异常：
        `GateFailure`: 账户行缺失（三账户恒存在，缺即库不完整）。
        `sqlite3.Error`: 表缺失或写入失败，原样抛出，由调用方转成阶段失败。

    副作用：写 `equity_curve` 三行（或覆盖同键三行）。
    """
    conn = db.connect(db_path)
    last_close_rows = 0
    cost_fallback_rows = 0
    now_text = datetime.now(UTC).strftime(config.DATETIME_FORMAT_UTC)
    try:
        with db.transaction(conn):
            for trader_id in TRADER_IDS:
                (
                    cash_cents,
                    market_value_cents,
                    extra_last_close,
                    extra_cost_fallback,
                ) = _account_equity(conn, trader_id, trade_date)
                last_close_rows += extra_last_close
                cost_fallback_rows += extra_cost_fallback
                conn.execute(
                    "INSERT INTO equity_curve "
                    "(account_id, trade_date, cash_cents, market_value_cents, "
                    "total_asset_cents, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(account_id, trade_date) DO UPDATE SET "
                    "cash_cents = excluded.cash_cents, "
                    "market_value_cents = excluded.market_value_cents, "
                    "total_asset_cents = excluded.total_asset_cents, "
                    "updated_at = excluded.updated_at",
                    (
                        trader_id,
                        trade_date,
                        cash_cents,
                        market_value_cents,
                        cash_cents + market_value_cents,
                        now_text,
                        now_text,
                    ),
                )
    finally:
        conn.close()
    return last_close_rows, cost_fallback_rows


def _stage_traders(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
    as_of_text: str,
    as_of_compact: str,
    out_dir: Path,
) -> bool:
    """阶段 6：三位交易员的决策与三份 `trader_<id>_<d>.json`。

    功能：
        逐位转调 `_do_one_trader`（跑决策、落盘、`--commit` 时落库），并把三位
        的落库增量汇总进 `outcome.commit`。契约写「×3 并行」，本实现取串行：
        三者单次约 10 秒级、总耗时在窗口内，且避免并发写进度文件与同库连接的
        竞争（取舍已写进回执）。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（取 `db` 与 `commit`）。
        as_of: 跑批日。
        as_of_text: 跑批日文本。
        as_of_compact: 紧凑形式，用于产物文件名。
        out_dir: 当日产物目录。

    返回：True 表示三家都通过。

    异常：无（各交易员的异常在 `_do_one_trader` 里转成失败阶段）。

    副作用：写三份 JSON 与进度；`--commit` 时写四表与现金，并写当日
            `equity_curve` 三行资金曲线快照（写入时补 created_at/updated_at；
            兜底日志分「按最近有效收盘价计值」与「按成本价计值」两类笔数上报）。
    """
    progress.begin(
        STAGE_TRADERS,
        f"三位交易员决策（{' '.join(TRADER_IDS)}）",
        total=len(TRADER_IDS),
    )
    db_path = Path(args.db) if args.db else config.DB_PATH
    # 契约 §9.0.2：缺省 false 时凡与 commit 相关的分支一个都不进
    commit_enabled = bool(getattr(args, "commit", False))
    totals = _blank_commit_totals()
    if commit_enabled:
        # 先置一份零值：中途失败时 `--json` 也要能如实说「开了、已落 N 行」
        outcome.commit = _commit_snapshot(totals)
    for trader_id in TRADER_IDS:
        ok = _do_one_trader(
            progress,
            outcome,
            db_path,
            trader_id,
            as_of,
            as_of_text,
            as_of_compact,
            out_dir,
            commit_enabled,
            totals,
        )
        if commit_enabled:
            outcome.commit = _commit_snapshot(totals)
        if not ok:
            return False
        # W300：每完成一位交易员，步骤内计数 +1（真实子项数 3）
        progress.set_progress(
            STAGE_TRADERS, TRADER_IDS.index(trader_id) + 1, len(TRADER_IDS)
        )
    if commit_enabled:
        try:
            last_close_rows, cost_fallback_rows = _write_equity_snapshot(
                db_path, as_of_text
            )
        except (GateFailure, sqlite3.Error) as err:
            # 快照写不进去就是账本不完整：按阶段失败上报，不许「跳过继续」
            _mark_failure(
                progress,
                outcome,
                STAGE_TRADERS,
                "gate_failure",
                f"资金曲线快照写入失败：{err}",
                2,
            )
            return False
        if last_close_rows or cost_fallback_rows:
            _log(
                args,
                f"[run] {STAGE_TRADERS}  资金曲线：{last_close_rows} 笔按最近有效收盘价计值，"
                f"{cost_fallback_rows} 笔无任何历史收盘价，按成本价计值",
            )
    message = _traders_message(totals, commit_enabled)
    progress.end(STAGE_TRADERS, "OK", message)
    outcome.messages[STAGE_TRADERS] = message
    _log(args, f"[run] {STAGE_TRADERS}  OK  {message}")
    return True


def _stage_gates(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
    as_of_compact: str,
    out_dir: Path,
) -> bool:
    """阶段 7：全轮校验（八项中的六项，报告两项记 DEFERRED）。

    功能：
        转调 `run_gates(include_report_items=False)`。判据是「无 FAIL」——
        DEFERRED 不挡下游（它只是「本轮还没算」，不是「算错」）。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只取 `db`）。
        as_of: 跑批日。
        as_of_compact: 紧凑形式。
        out_dir: 当日产物目录。

    返回：True 表示无失败项。

    异常：无。

    副作用：只读；重跑一次右交全池扫描；写进度。
    """
    progress.begin(STAGE_GATES, "四式/分档/漏斗/十判据/止损/禁买期")
    # gate=legacy：不调 run_gates，记 OK 并写明跳过原因
    if not check.gate_enabled():
        message = "gate=legacy：跳过全轮校验（run_gates 未调用）"
        progress.end(STAGE_GATES, "OK", message)
        outcome.messages[STAGE_GATES] = message
        _log(args, f"[run] {STAGE_GATES}  OK  {message}")
        return True
    result, error = _call_gates(
        outcome, as_of, as_of_compact, out_dir, args, include_report_items=False
    )
    # W115：门禁结束即落盘，失败路径在写 FAILED.json 之前写
    _write_gates_detail(out_dir, as_of, as_of_compact, result, error, STAGE_GATES)
    if error is not None:
        _mark_failure(progress, outcome, STAGE_GATES, "gate_failure", error, 2)
        return False
    if result is None:
        # 上面已把所有失败收成 error；走到这里说明 `_call_gates` 违反了它自己的约定
        _mark_failure(
            progress,
            outcome,
            STAGE_GATES,
            "gate_failure",
            "门禁结论缺失（内部错误）",
            2,
        )
        return False
    outcome.gates = result
    if result.blocks_downstream:
        _mark_failure(
            progress, outcome, STAGE_GATES, "gate_failure", result.summary_line(), 2
        )
        return False
    message = result.summary_line()
    progress.end(STAGE_GATES, "OK", message)
    outcome.messages[STAGE_GATES] = message
    _log(args, f"[run] {STAGE_GATES}  OK  {message}")
    return True


def _stage_report(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
    as_of_text: str,
    as_of_compact: str,
    out_dir: Path,
) -> bool:
    """阶段 8：报告（等价命令 8 `report`，**不含发信**）。

    功能：
        转调 `cmd_report` 并把 `send_mail` 固定为 False——2026-12-29 21:33 起
        「邮件」阶段已移出 `run` 编排，发信要单独调命令 8（`report --send-mail`）。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只取 `db`）。
        as_of: 跑批日。
        as_of_text: 跑批日文本（仅日志用）。
        as_of_compact: 紧凑形式。
        out_dir: 当日产物目录。

    返回：True 表示报告全过。

    异常：无。

    副作用：写四份产物与两个镜像；写进度。
    """
    progress.begin(STAGE_REPORT, "装模型 → 渲染微信版与简报 → 三项自检")
    report_args = argparse.Namespace(
        as_of=as_of, send_mail=False, db=args.db, json_output=True
    )
    try:
        code, report_stdout = _invoke_stage(commands.cmd_report, report_args)
    except DataMissingError as err:
        _mark_failure(progress, outcome, STAGE_REPORT, "data_missing", str(err), 3)
        return False
    except GateFailure as err:
        _mark_failure(progress, outcome, STAGE_REPORT, "gate_failure", str(err), 2)
        return False
    if code != 0:
        _mark_failure(
            progress,
            outcome,
            STAGE_REPORT,
            "gate_failure",
            f"报告自检未过，退出码 {code}",
            code if code in (1, 2, 3) else 2,
        )
        return False
    # report 键只在 report_run 裁决；这里只消费它输出的 skipped 回执，不重复读开关
    try:
        report_json = json.loads(report_stdout)
    except json.JSONDecodeError:
        report_json = {}
    if (
        isinstance(report_json, dict)
        and report_json.get("skipped") is True
        and report_json.get("skip_reason") == "report=legacy"
    ):
        outcome.report_legacy = True
        message = "report=legacy，跳过报告"
        progress.end(STAGE_REPORT, "OK", message)
        outcome.messages[STAGE_REPORT] = message
        _log(args, f"[run] {STAGE_REPORT}  OK  {message}")
        return True
    names = product_names(as_of_compact)
    message = f"{len(REPORT_PRODUCT_KEYS)} 份产物已落盘，self-check 三项 OK"
    progress.end(STAGE_REPORT, "OK", message)
    outcome.messages[STAGE_REPORT] = message
    _log(args, f"[run] {STAGE_REPORT}  OK  {message}（{names['brief']} 等）")
    return True


def _stage_gates_recheck(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    as_of: date,
    as_of_compact: str,
    out_dir: Path,
) -> bool:
    """阶段 8 之后：把阶段 7 记 DEFERRED 的两项（附件指纹、两处副本）真算完。

    功能：
        契约把这两项列在阶段 7，却要读阶段 8 才生成的简报与微信版。本实现在此处
        补算，不过则整轮判失败、`error.stage` 仍记「全轮校验」（保持契约的阶段归属）。
        补算复用同一个 `run_gates`，不另写一套判据。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数。
        as_of: 跑批日。
        as_of_compact: 紧凑形式。
        out_dir: 当日产物目录。

    返回：True 表示补算后八项全过。

    异常：无。

    副作用：只读产物；重跑一次右交全池扫描（`run_gates` 的第 3 项）；写进度。
    """
    # report=legacy：报告与邮件已停用，补算复检整段跳过（该阶段此前已记 OK，只改说明）
    if outcome.report_legacy:
        message = "report=legacy，跳过报告补算与复检"
        progress.amend(STAGE_GATES, "OK", message)
        outcome.messages[STAGE_GATES] = message
        return True
    # gate=legacy：补算整段跳过，记 OK 并写明跳过原因
    if not check.gate_enabled():
        message = "gate=legacy：跳过报告补算与复检（run_gates 未调用）"
        progress.amend(STAGE_GATES, "OK", message)
        outcome.messages[STAGE_GATES] = message
        return True
    result, error = _call_gates(
        outcome, as_of, as_of_compact, out_dir, args, include_report_items=True
    )
    # W115：复核同样落盘（同日同一文件，以复核结果为准覆盖）
    _write_gates_detail(out_dir, as_of, as_of_compact, result, error, STAGE_GATES)
    if error is not None:
        _mark_failure(progress, outcome, STAGE_GATES, "gate_failure", error, 2)
        return False
    if result is None:
        # 同 `_stage_gates`：走到这里说明 `_call_gates` 违反了它自己的约定
        _mark_failure(
            progress,
            outcome,
            STAGE_GATES,
            "gate_failure",
            "门禁结论缺失（内部错误）",
            2,
        )
        return False
    outcome.gates = result
    if not result.is_ok:
        _mark_failure(
            progress,
            outcome,
            STAGE_GATES,
            "gate_failure",
            f"报告产出后复核未过：{result.summary_line()}",
            2,
        )
        return False
    message = result.summary_line()
    progress.amend(STAGE_GATES, "OK", message)
    outcome.messages[STAGE_GATES] = message
    return True


def _call_gates(
    outcome: _Outcome,
    as_of: date,
    as_of_compact: str,
    out_dir: Path,
    args: argparse.Namespace,
    *,
    include_report_items: bool,
) -> tuple[GateResult | None, str | None]:
    """调 `run_gates`，把「连接/端口」的准备与其失败收成二元组。

    功能：
        阶段 7 与补算两处都要开端口跑漏斗扫描，逻辑完全相同，故抽成一个函数。
        端口在这里开与关，`run_gates` 只接收它。

    参数：
        outcome: 结果载体（取三份载荷与筛选摘要）。
        as_of: 跑批日。
        as_of_compact: 紧凑形式。
        out_dir: 当日产物目录。
        args: 命令行参数（取 `db`）。
        include_report_items: 是否补算报告两项。

    返回：
        `(门禁结论, 失败消息)`；失败时结论为 None、消息非空。

    异常：无。

    副作用：开一个只读端口（内部 SQLite 只读连接）。
    """
    db_path = Path(args.db) if args.db else config.DB_PATH
    detail_path = out_dir / product_names(as_of_compact)["detail_csv"]
    port: HubDataPort | None = None
    try:
        port = HubDataPort(db_path)
        result = run_gates(
            as_of,
            as_of_compact,
            out_dir,
            outcome.trader_payloads,
            outcome.screen_payload,
            detail_path,
            port,
            include_report_items=include_report_items,
        )
    except (DataMissingError, GateFailure) as err:
        return None, str(err)
    finally:
        if port is not None:
            port.close()
    return result, None


def _write_gates_detail(
    out_dir: Path,
    as_of: date,
    as_of_compact: str,
    result: GateResult | None,
    error: str | None,
    stage: str,
) -> Path:
    """把门禁八项结论落盘成 UI 可读取的明细文件（W115）。

    功能：
        门禁阶段结束即写 `gates_<YYYYMMDD>.json`，失败路径在写 `FAILED.json` 之前也写。
        有 `result` 时逐项映射原文；没有（执行异常）时八项记 DEFERRED 并写明原因，
        保证结构固定、UI 不会把它误读成通过。

    参数：
        out_dir: 当日产物目录。
        as_of: 跑批日。
        as_of_compact: 紧凑形式日期，用于文件名。
        result: 门禁结论；执行异常时为 None。
        error: 执行异常的消息；正常时为 None。
        stage: 该项归属阶段名。

    返回：写出的文件路径。

    异常：无（落盘失败由调用方外层统一处理）。

    副作用：写一个 gates json 文件。
    """
    generated_at = datetime.now(UTC).strftime(config.DATETIME_FORMAT_UTC)
    if result is None:
        # 执行异常没有逐项结论：八项记 DEFERRED，message 写明原因，不误报通过或失败
        reason = error or "门禁执行异常，未产出逐项结论"
        items = [
            {
                "key": key,
                "label": name,
                "status": "DEFERRED",
                "message": reason,
                "blocks_downstream": False,
                "stage": stage,
            }
            for name, key in _GATE_ITEM_KEYS.items()
        ]
    else:
        by_name = {item.name: item for item in result.items}
        items = []
        for name, key in _GATE_ITEM_KEYS.items():
            gate_item = by_name.get(name)
            if gate_item is None:
                continue
            items.append(
                {
                    "key": key,
                    "label": name,
                    "status": _GATE_STATUS[gate_item.status],
                    "message": gate_item.detail,
                    "blocks_downstream": gate_item.status == ITEM_FAIL,
                    "stage": stage,
                }
            )
    payload = {
        "as_of": as_of.strftime(config.DATE_FORMAT_DASHED),
        "generated_at": generated_at,
        "items": items,
    }
    target = out_dir / GATES_FILE_TEMPLATE.format(compact=as_of_compact)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return target


def _stage_mail(
    progress: RunProgress, outcome: _Outcome, args: argparse.Namespace
) -> None:
    """邮件阶段（2026-12-29 21:33 起已移出 `run` 编排，本函数保留但不再被调度）。

    功能：
        原来作为 `run` 的第 7 阶段；裁定之后 `run` 只跑八个阶段，`STAGE_MAIL`
        已从 `STAGE_NAMES` 移除。保留本函数与 `report/mail.py` 不删不改，供需要
        发信时单独调命令 8。

        未给 `--send-mail` 时记 `SKIP`（契约：不是失败）。给了就真发，并读回
        `mail.log` 判是否实发——**不读 `run_report` 的返回值**：阶段 8 已是
        `send_mail=False` 跑完的，发信要单独再走一次 `deliver_mail`。

        注意：`STAGE_MAIL` 已不在 `STAGE_NAMES` 内，本函数一旦真被调用，
        `progress.skip(STAGE_MAIL, ...)` 会抛 `ValueError`；`_drive` 已无任何
        调用点（测试也有「全程不调 _stage_mail」的断言），故只是保留下来的死代码。

        传参口径与 `run_report` 一致：`out_dir`、简报 md5、`as_of_text`。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数。

    返回：无（失败通过 `outcome` 体现）。

    异常：无（发信异常由 `deliver_mail` 内部转成状态文本）。

    副作用：`--send-mail` 时连 SMTP 并追加写 `mail.log`；写进度。
    """
    if not args.send_mail:
        message = "未给 --send-mail，跳过发信"
        progress.skip(STAGE_MAIL, message)
        outcome.messages[STAGE_MAIL] = message
        _log(args, f"[run] {STAGE_MAIL}  SKIP（{message}）")
        return

    progress.begin(STAGE_MAIL, "经 SMTP 实发复盘邮件")
    as_of: date = args.as_of
    as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
    as_of_compact = as_of.strftime(config.DATE_FORMAT_COMPACT)
    out_dir = config.OUTPUTS_DIR / as_of_compact
    names = product_names(as_of_compact)
    html_path = out_dir / names["mail_html"]
    brief_path = out_dir / names["brief"]
    try:
        html_text = html_path.read_text(encoding="utf-8")
        payload = deliver_mail(True, html_text, out_dir, md5_of(brief_path), as_of_text)
    except OSError as err:
        _mark_failure(
            progress, outcome, STAGE_MAIL, "gate_failure", f"邮件读不动：{err}", 2
        )
        return
    sent = bool(payload and payload.get("sent"))
    if not sent:
        log_text = str((payload or {}).get("log") or "")
        _mark_failure(
            progress,
            outcome,
            STAGE_MAIL,
            "gate_failure",
            f"要求发信但未实发，详见 {log_text or 'mail.log'}",
            2,
        )
        return
    message = "邮件实发成功，mail.log 已记录"
    progress.end(STAGE_MAIL, "OK", message)
    outcome.messages[STAGE_MAIL] = message
    _log(args, f"[run] {STAGE_MAIL}  OK  {message}")


def _finish_failure(
    progress: RunProgress,
    outcome: _Outcome,
    out_dir: Path,
    elapsed: float,
) -> int:
    """失败收尾：写进度 FAILED + `FAILED.json` + stderr 摘要。

    功能：
        契约 L463 要求任何阶段失败都写 `FAILED.json`。**字段契约缺失**（`data-model.md:23`
        只说「门禁失败时生成」，没说字段），故本实现给出最小可用结构并已在回执登记。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        out_dir: 当日产物目录。
        elapsed: 总耗时（秒）。

    返回：失败阶段的退出码。

    异常：无。

    副作用：写 `FAILED.json` 与进度文件；向 stderr 打印。
    """
    stage = outcome.failed_stage or ""
    progress.finish_failure(
        stage, outcome.failed_code, outcome.failed_message, outcome.failed_exit_code
    )
    failed_path = out_dir / FAILED_FILE_NAME
    failed_body = {
        "as_of": progress.state["as_of"],
        "tz": progress.state["tz"],
        "stage": stage,
        "code": outcome.failed_code,
        "message": outcome.failed_message,
        "exit_code": outcome.failed_exit_code,
        "failed_at": progress.state["finished_at"],
        "stages": [
            {"name": item["name"], "status": item["status"], "message": item["message"]}
            for item in progress.state["stages"]
        ],
    }
    failed_path.write_text(
        json.dumps(failed_body, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"[run] {stage}  FAIL  {outcome.failed_message}", file=sys.stderr)
    print(f"[run] FAILED.json → {_display_path(failed_path)}", file=sys.stderr)
    print(
        f"[run] total elapsed {elapsed}s → 退出码 {outcome.failed_exit_code}",
        file=sys.stderr,
    )
    return outcome.failed_exit_code


def _finish_success(
    progress: RunProgress,
    outcome: _Outcome,
    args: argparse.Namespace,
    flag_path: Path,
    elapsed: float,
) -> int:
    """成功收尾：写进度 SUCCESS + skip flag + stdout 摘要。

    功能：
        走到这里说明全部阶段 `OK`/`SKIP`，按契约直接写 skip flag（2026-12-29
        裁定：邮件阶段移出编排后不再有「实发」附加条件）。**写失败不改退出码**
        （契约 L417），只记 stderr。

    参数：
        progress: 进度对象。
        outcome: 结果载体。
        args: 命令行参数（只用于 `_log`）。
        flag_path: skip flag 目标路径。
        elapsed: 总耗时（秒）。

    返回：0。

    异常：无。

    副作用：写进度文件、skip flag；向标准输出打印。
    """
    progress.finish_success(0)
    try:
        flag_path.parent.mkdir(parents=True, exist_ok=True)
        flag_path.write_text(
            f"{progress.state['as_of']} {progress.state['finished_at']}\n",
            encoding="utf-8",
            newline="\n",
        )
        _log(args, "[run] skip flag written")
    except OSError as err:
        # 契约 L417：写失败不改退出码，只记 stderr
        print(f"[run] skip flag 写失败（不影响退出码）：{err}", file=sys.stderr)
    _log(args, f"[run] total elapsed {elapsed}s")
    return 0


def _acquire_lock(lock_path: Path) -> Any:
    """用 `O_CREAT|O_EXCL` 独占创建锁文件。

    功能：
        契约 L462 要求 `O_CREAT|O_EXCL`，已存在即拒绝。`O_EXCL` 的语义是「文件存在
        就失败」，这对判定「是否已有进程在跑」够用，且跨进程原子（Windows 与 Linux
        都支持）。锁内容写 PID 与时间，供后来者报「谁持有」。

    参数：
        lock_path: 锁文件路径（父目录必须已存在）。

    返回：
        打开的文件句柄；取不到锁时返回 None。

    异常：无（`FileExistsError` 是预期分支，转成 None）。

    副作用：成功时在磁盘上创建锁文件并写入 PID 与时间。
    """
    try:
        handle = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return None
    locked_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    os.write(handle, f"pid={os.getpid()} at={locked_at}\n".encode())
    return os.fdopen(handle, "w", encoding="utf-8")


def _read_lock_owner(lock_path: Path) -> str:
    """读出锁文件里记录的持锁者信息。

    功能：
        取锁失败时向用户报「谁持锁、从什么时候起」，光说「锁被占用」没法排查。

    参数：
        lock_path: 锁文件路径。

    返回：
        锁内容（去尾换行）；读不出来时返回「内容不可读」。

    异常：无（读失败按不可读处理——此时真正的结论已经定了，不该再抛）。

    副作用：只读。
    """
    try:
        return lock_path.read_text(encoding="utf-8").strip() or "内容为空"
    except OSError:
        return "内容不可读"


def _stale_lock_note(lock_path: Path) -> str | None:
    """判断当前锁是不是「陈锁」，是则给出一行提示，否则返回 None。

    功能：
        进程被强杀时 `O_EXCL` 建的锁文件会留下来，之后每次 `run` 都被挡在门外，
        而持锁 PID 早已不存在。契约只写了「已存在则拒绝并报 PID/时间」，没写
        陈锁怎么办；`:517` 给 UI 侧定的口径是「只提示、不删锁」，本函数照它办。

        判定两条，命中任一即陈锁：
        ① **PID 已不存在**（`OpenProcess` 拿不到句柄且错误码是无效参数）；
        ② **该 PID 的进程创建时间晚于锁文件写入时间** —— PID 被系统复用了，
           持锁的其实是另一个进程，用它当「还在跑」会永久挡住当日 `run`。

        **不自动删锁**：两个进程同跑会互相覆盖进度文件，比停下来更坏。

    参数：
        lock_path: 锁文件路径。

    返回：
        陈锁提示文本（含锁路径与手动删除指引）；锁仍有效或信息不足时返回 None。

    异常：无（判定失败一律按「不确定」处理，不误报陈锁）。

    副作用：只读锁文件与系统进程表；不删文件、不发信号。
    """
    owner = _parse_lock_owner(lock_path)
    if owner is None:
        # 内容不成形（pid= / at= 都解析不出）：不敢断言是陈锁，维持原提示
        return None
    pid, locked_at = owner
    if _pid_alive(pid):
        created = _process_create_time(pid)
        if created is None or created <= locked_at:
            # 进程在且创建时间不晚于持锁时间 → 锁真的还有效
            return None
        reason = (
            f"持锁 PID {pid} 对应的进程创建于 {created.isoformat(sep=' ')}，"
            f"晚于锁文件记录的 {locked_at.isoformat(sep=' ')}，说明 PID 已被复用"
        )
    else:
        reason = f"持锁 PID {pid} 已不存在"
    return (
        f"{reason}，属陈锁，可手动删除 {lock_path} 后重跑"
        "（本程序不自动删锁：两个进程同跑会互相覆盖进度文件）"
    )


def _parse_lock_owner(lock_path: Path) -> tuple[int, datetime] | None:
    """从锁文件内容解析出持锁 PID 与持锁时间。

    功能：
        锁文件由 `_acquire_lock` 写成一行 `pid=<PID> at=<YYYY-MM-DDTHH:MM:SS>`。
        这里只认这个形态；任何一项解析不出就整体放弃（返回 None），
        避免拿半个信息去误判陈锁。

    参数：
        lock_path: 锁文件路径。

    返回：
        `(pid, locked_at)`；解析失败返回 None。

    异常：无（读失败、格式不符都按失败处理）。

    副作用：只读锁文件。
    """
    try:
        text = lock_path.read_text(encoding="utf-8")
    except OSError:
        return None
    pid: int | None = None
    locked_at: datetime | None = None
    for token in text.split():
        key, _, value = token.partition("=")
        if key == "pid" and value.isdigit():
            pid = int(value)
        elif key == "at" and value:
            try:
                locked_at = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S")
            except ValueError:
                return None
    if pid is None or locked_at is None:
        return None
    return pid, locked_at


def _pid_alive(pid: int) -> bool:
    """判断某个 PID 当前是否有活体进程。

    功能：
        Windows 上 `os.kill(pid, 0)` 不通用（等价于 `TerminateProcess`，会真杀
        进程），故走 `ctypes` 调 `OpenProcess`。拿到句柄说明进程存在，立刻关闭句柄；
        拿不到时看错误码——`ERROR_INVALID_PARAMETER`（87）表示 PID 不存在，
        其余错误码（如权限不足 5）按「存在但不能操作」处理，不当成死亡。

    参数：
        pid: 待查 PID。

    返回：
        进程存在（含「存在但查不到详情」）为 True；确定不存在为 False。

    异常：无（平台不支持时按「不确定」返回 True，宁可不动锁）。

    副作用：打开并立即关闭一个进程句柄；不发信号、不终止进程。
    """
    if pid <= 0:
        return False
    if os.name != "nt":  # pragma: no cover - 本机恒 Windows，留作可移植兜底
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True

    process_query_limited_information = 0x1000
    error_invalid_parameter = 87
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return ctypes.get_last_error() != error_invalid_parameter


def _process_create_time(pid: int) -> datetime | None:
    """取某个进程的创建时间（本地时区）。

    功能：
        用于识别 PID 复用：锁文件写的是「持锁那一刻」，若同号 PID 的进程创建时间
        比锁文件还晚，说明原持锁进程早就死了、这个号被新进程占用。

        走 `GetProcessTimes`：四个 FILETIME 值都是 100ns 单位、自 1601-01-01 UTC
        起算，这里取第一个（创建时间）转成 UTC 再落本地时区，与 `time.strftime`
        写进锁文件的时间可比。

    参数：
        pid: 待查 PID。

    返回：
        创建时间；拿不到句柄或调用失败时返回 None。

    异常：无。

    副作用：打开并关闭一个进程句柄。
    """
    if os.name != "nt":  # pragma: no cover - 本机恒 Windows
        return None
    process_query_limited_information = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return None
    try:
        # 四个 FILETIME 各是 8 字节：创建 / 退出 / 内核 / 用户
        raw = (ctypes.c_uint64 * 4)()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(raw, 0),
            ctypes.byref(raw, 8),
            ctypes.byref(raw, 16),
            ctypes.byref(raw, 24),
        ):
            return None
        created_ticks = int(raw[0])
    finally:
        kernel32.CloseHandle(handle)
    if created_ticks <= 0:
        return None
    # 1601-01-01 UTC 到 1970-01-01 UTC 相差 11644473600 秒（再乘 1e7 得 100ns 单位）
    epoch_offset_sec = 11644473600
    created_utc = datetime.fromtimestamp(
        created_ticks / 10_000_000 - epoch_offset_sec, tz=UTC
    )
    return created_utc.astimezone().replace(tzinfo=None)


__all__ = ["LOCK_FILE_NAME", "TRADER_IDS", "run_pipeline"]

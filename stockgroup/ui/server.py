"""本机看板 HTTP 服务：只绑回环、只读静态、唯一写入口。

功能：用 Python 标准库 `http.server` 提供四页只读看板与两个只读 `/api` 端点；
      唯一的写入口 POST /api/run 以 `subprocess` 调用
      `python -m stockgroup run <最新交易日> --commit` 真跑流水线并落库，
      并发第二个请求返回 409，
      绝不在 HTTP 处理器里直接写库、直接改表或直接调交易员函数。
参数：create_server(port=0) 的端口；0 表示由系统分配空闲端口。
返回：create_server 返回已绑定但未 serve_forever 的 HTTPServer 实例。
异常：端口被占用时 OSError 由调用方处理；请求解析失败一律转 4xx。
副作用：
    · 监听 127.0.0.1:<port>（绝不绑 0.0.0.0）；
    · 只读磁盘上的设计资产与 data/ 下文件；唯一例外是 POST /api/run 会起一个
      CLI 子进程，由该子进程按契约自己写进度文件与 `.lock`；
    · 每次请求往 stderr 打一行访问日志（可用 quiet=True 关掉）。

依据：`.specify/memory/constitution.md` 第五条 v1.2；
      `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §13.8 / §13.11
      （A 方案：subprocess 调 CLI，禁止线程内直调 runner.run()）；
      `docs/需求/需求_20261208_UI三页重构.md`（B-04/B-05/C-03）。
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from stockgroup import config
from stockgroup.ui import DEFAULT_HOST, DEFAULT_PORT, rollback
from stockgroup.ui.render import render_page, render_run_status
from stockgroup.ui.sources import (
    check_update,
    collect_snapshot,
    read_accounts,
    read_bar_latest_date,
    read_equity_series,
    read_gates,
    read_holdings_detail,
    read_pool_counts,
    read_portfolio_on,
    read_run_progress,
    read_screen,
    read_screen_a,
    read_trader_plans,
    read_trades,
    read_watchlist_summary,
)

# ---------- 静态白名单：只有这里列出的路径可被取到，其余一律 404 ----------

_PROTOTYPE_DIR: Path = config.PROJECT_ROOT / "docs" / "设计" / "prototypes"

# UI 自己的静态目录（page-fixes.css 这类「视图层兼容补丁」放这里，
# 不改 docs/设计/ 下的设计稿文件）
_UI_STATIC_DIR: Path = Path(__file__).resolve().parent / "static"

STATIC_WHITELIST: dict[str, Path] = {
    "/static/tokens.css": config.PROJECT_ROOT / "docs" / "设计" / "tokens.css",
    "/static/prototypes/app.css": _PROTOTYPE_DIR / "app.css",
    "/static/page-fixes.css": _UI_STATIC_DIR / "page-fixes.css",
    "/static/run-panel.js": _UI_STATIC_DIR / "run-panel.js",
    "/static/portfolio-date.js": _UI_STATIC_DIR / "portfolio-date.js",
}

# 静态资源的 MIME 类型：只按白名单后缀给，不从请求推断
_STATIC_CONTENT_TYPES: dict[str, str] = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}

# 页面路由 → 渲染函数所用的路由键（渲染层内部再分派）
PAGE_ROUTES: frozenset[str] = frozenset(
    {"/", "/index", "/trading", "/screen", "/issues"}
)

# /api 只读端点
API_STATUS_PATH: str = "/api/run-status"

# 首页日期筛选：按交易日取当日资产与持仓（只读，W144）
API_PORTFOLIO_PATH: str = "/api/portfolio"

# 首页「更新数据」：先只读判定是否可更新（需求 2026-12-29，W272）
API_UPDATE_CHECK_PATH: str = "/api/update-check"

# 唯一写入口
API_RUN_PATH: str = "/api/run"

# 需求 §一④：终止并回滚（只允许终止「本次界面启动」的那一个子进程）
API_ABORT_PATH: str = "/api/run/abort"

# 终止子进程：先 terminate 给 grace 秒优雅退出，再 kill 兜底
ABORT_GRACE_SECONDS: float = 5.0
ABORT_KILL_WAIT_SECONDS: float = 3.0

# 与 CLI 共用的锁文件名：由 `python -m stockgroup run` 阶段 0 以
# `O_CREAT|O_EXCL` 独占创建（`pipeline/runner.py:LOCK_FILE_NAME`），落在
# `data/outputs/<跑批日>/.lock`。UI **只读它的存在性、绝不创建第二套锁**——
# 两套锁必然出现「UI 认为在跑、CLI 认为没在跑」（契约 §13.11）。
RUN_LOCK_FILE_NAME: str = ".lock"

# 进度文件名：与 `pipeline/progress.py::PROGRESS_FILE_NAME` 同值，只读不写
RUN_PROGRESS_FILE_NAME: str = "run_progress.json"

# 已完成判定：阶段状态全部落在这一集合里（与契约 §9.1 一致）
_COMPLETED_STAGE_STATUSES: frozenset[str] = frozenset({"OK", "SKIP"})

# 本进程内「最近一次启动的 as_of」记录，挂在 server 实例上；
# 该锁只保护这个内存属性的读写，不是第二套锁文件。
_LAUNCH_STATE_LOCK = threading.Lock()

# 起子进程后等它真正拿到锁的时限与轮询间隔。
# 子进程要先 import 一遍包再走到阶段 0，给 5 秒足够；超时即如实报「未取得锁」。
RUN_LOCK_CONFIRM_SECONDS: float = 5.0
RUN_LOCK_POLL_SECONDS: float = 0.05

# 本进程内互斥：只为消除「检查锁 → 起子进程」这段窗口在**同一进程内**的竞态，
# 不是第二套锁文件；并发真相始终以 CLI 的 .lock 为准。
_SPAWN_MUTEX = threading.Lock()

# 库文件的 WAL 旁挂后缀：`sources._open_readonly()` 以 `mode=ro` 读 WAL 库后，
# SQLite 会在库文件旁留下这两个文件（W167 验收 P3-1 实测到 `-shm`/`-wal` 残留）。
_DB_SIDECAR_SUFFIXES: tuple[str, ...] = ("-wal", "-shm")

# 回收旁挂时打开库的等待秒数：取得很短，遇到别的进程正在写库就放弃，
# 不把 HTTP 响应挂在这里，也不与别人抢锁。
_DB_RECLAIM_TIMEOUT_SECONDS: float = 0.3


def _reclaim_db_sidecars() -> list[str]:
    """回收只读打开 WAL 库后残留的 `-wal`/`-shm` 旁挂文件。

    功能：`sources._open_readonly()` 以 `mode=ro` 读库后，SQLite 会在库旁留下
          `-shm`/`-wal`；abort 回滚完成时主库已逐字节还原，但这两个旁挂仍在，
          被验收判为残留（W167 P3-1）。这里用一个 `query_only` 的读写连接
          让 SQLite 自己收尾：唯一连接正常关闭时它会 checkpoint 并删掉空旁挂，
          不手写 unlink、不去删别的进程可能正在写的非空 WAL；`-wal` 非空时
          （有未合并数据或写者正开着库）一律不碰，直接返回空列表；库不是 WAL 模式
          或旁挂本就不存在时立即返回，不做任何事。
    参数：无（库路径取 `config.DB_PATH`）。
    返回：真正消失的旁挂后缀列表（如 `["-wal", "-shm"]`）；没有可回收时为空列表。
    异常：无（打不开或被别的进程占用时记日志并返回空列表，不向调用方抛）。
    副作用：以 `query_only` 连接打开 `config.DB_PATH` 并关闭，可能让 SQLite
          删除库旁的空旁挂文件；不改主库里的业务数据。
    """
    db_path = Path(config.DB_PATH)
    if not db_path.is_file():
        return []
    present = [
        suffix for suffix in _DB_SIDECAR_SUFFIXES if Path(f"{db_path}{suffix}").exists()
    ]
    if not present:
        return []
    wal_path = Path(f"{db_path}-wal")
    try:
        # 非空 -wal 说明有进程往库里写过还没合并的数据（或别的进程正开着它），
        # 这时 checkpoint 会改主库内容、还可能和写者抢锁——一律不碰，只回收空旁挂。
        if wal_path.exists() and wal_path.stat().st_size > 0:
            return []
        conn = sqlite3.connect(str(db_path), timeout=_DB_RECLAIM_TIMEOUT_SECONDS)
        try:
            # 只读查询：绝不经这条连接写业务表，只是让 SQLite 在关闭时收尾
            conn.execute("PRAGMA query_only = ON")
            conn.execute("SELECT count(*) FROM sqlite_schema").fetchall()
        finally:
            conn.close()
    except (OSError, sqlite3.Error) as exc:
        # 别的进程正占着库时，回收失败不影响本次响应，也不动它的文件
        sys.stderr.write(f"回收库旁挂失败（忽略）：{exc!r}\n")
        return []
    return [suffix for suffix in present if not Path(f"{db_path}{suffix}").exists()]


class _OriginRejected(Exception):
    """来源校验未通过，请求被判定为非回环来源。"""


def _run_command_text(as_of: str) -> str:
    """拼出给人看的启动命令文本。

    功能：生成与 CLI 手册逐字一致的那条命令，供响应体 `command` 字段与测试比对。
    参数：
        as_of: 最新交易日，形如 2026-12-18。
    返回：
        形如 `python -m stockgroup run 2026-12-18 --commit` 的字符串。
    异常：无。
    副作用：无（纯函数）。
    """
    return f"python -m stockgroup run {as_of} --commit"


def _run_argv(as_of: str) -> list[str]:
    """拼出实际交给 subprocess 的参数表。

    功能：用当前解释器（`sys.executable`）执行
          `-m stockgroup run <最新交易日> --commit`，
          保证与手动敲同一条命令完全等价，不另写一套启动逻辑。
    参数：
        as_of: 最新交易日。
    返回：
        参数列表，首项为解释器绝对路径，末项恒为 `--commit`。
    异常：无。
    副作用：无（纯函数）。
    """
    return [sys.executable, "-m", "stockgroup", "run", as_of, "--commit"]


def _attach_ui_data(snap: dict[str, Any]) -> dict[str, Any]:
    """把只读读取器的结果挂到快照上，供渲染层取真实数据。

    功能：每次页面请求只读一次库与产物，结果放进 snap["ui_data"]；
          读取器内部已消化异常（各自带 ok/error），此处不抛。
    参数：
        snap: collect_snapshot() 的快照字典（含 as_of）。
    返回：
        同一个快照字典（已补 ui_data 键）。
    异常：无；读取器内部异常已转成各自的 ok=False/error。
    副作用：只读 SQLite 与 data/outputs 下的 JSON，不写盘。
    """
    as_of = str(snap.get("as_of") or "")
    snap["ui_data"] = {
        "holdings": read_holdings_detail(),
        # 首页「持仓情况」按交易员分块：现金与块清单都取自 account 表
        "accounts": read_accounts(),
        # 首页日期筛选（W144）：默认展示「有账的最新交易日」那一份报表，
        # 页面据此画首屏与交易日下拉，切换日期时走 /api/portfolio 局部替换
        "portfolio": _latest_portfolio(),
        "trades": read_trades(as_of),
        "screen": read_screen(as_of),
        # 选股页 07 A 档清单：按当日全量明细 tier_main='A' 展示（W346）
        "screen_a": read_screen_a(as_of),
        "plans": read_trader_plans(as_of),
        "gates": read_gates(as_of),
        "equity": read_equity_series(),
        # 首页「最新行情层交付」要的全池 / 可交易池只数（两表当前可能为空）
        "pools": read_pool_counts(),
        # 交易情况页 08 段观察名单：派生层库 valuation_watchlist 三态现数（§13.14）
        "watchlist": read_watchlist_summary(),
    }
    return snap


def _latest_portfolio() -> dict[str, Any]:
    """取「有账的最新交易日」那一份资产与持仓报表。

    功能：date 缺省时的落点——先用 bar 最新交易日试；它若不在
          `available_dates`（该日既无净值快照也无成交）就退到日期清单末项，
          保证缺省请求总能落到真有账的一天，而不是空壳。
    参数：无（日期与库路径都由读取器决定）。
    返回：
        `read_portfolio_on` 的返回体；库不可读时是它自己的 ok=False/error。
    异常：无（读取器内部消化）。
    副作用：只读打开数据库一到两次。
    """
    latest = read_bar_latest_date()
    candidate = str(latest.get("date") or "")
    payload = read_portfolio_on(candidate)
    dates = [str(item) for item in payload.get("available_dates") or []]
    if dates and candidate not in dates:
        return read_portfolio_on(dates[-1])
    return payload


def _display_path(path: Path) -> str:
    """把绝对路径转成相对项目根的展示用路径。

    功能：页面与响应体里的路径一律用 `data/outputs/...` 这种相对形式，
          不把本机绝对路径写进对外内容。
    参数：
        path: 任意路径。
    返回：
        相对 config.PROJECT_ROOT 的 POSIX 风格路径；不在项目内时返回原样。
    异常：无。
    副作用：无（纯函数）。
    """
    try:
        return path.relative_to(config.PROJECT_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _run_lock_path(as_of: str) -> Path:
    """给出 CLI 那一把锁的路径。

    功能：`data/outputs/<跑批日紧凑串>/.lock`，与 `pipeline/runner.py` 的
          `LOCK_FILE_NAME` 同目录同名——UI 只读它，不自己创建。
    参数：
        as_of: 跑批日，形如 2026-12-13。
    返回：
        锁文件的 Path。
    异常：无。
    副作用：无（纯函数）。
    """
    compact = as_of.replace("-", "")
    return config.OUTPUTS_DIR / compact / RUN_LOCK_FILE_NAME


def _wait_for_lock(lock_path: Path, proc: Any) -> bool:
    """等子进程真正拿到 CLI 的锁。

    功能：轮询锁文件是否出现，直到超时或子进程提前退出。
          只有锁真的出现才算「启动成功」，避免拿 `Popen` 成功冒充流水线在跑。
    参数：
        lock_path: CLI 锁文件路径。
        proc: subprocess.Popen 实例，用于判断子进程是否已提前退出。
    返回：
        True 表示锁已出现（流水线确已在跑）；False 表示超时或子进程已退出。
    异常：无。
    副作用：睡眠等待，最多 RUN_LOCK_CONFIRM_SECONDS 秒。
    """
    deadline = time.monotonic() + RUN_LOCK_CONFIRM_SECONDS
    while time.monotonic() < deadline:
        if lock_path.is_file():
            return True
        if proc.poll() is not None:
            # 子进程已退出：再查一次，防止它取了锁又秒退的极端情形
            return lock_path.is_file()
        time.sleep(RUN_LOCK_POLL_SECONDS)
    return lock_path.is_file()


def _terminate_process(proc: Any) -> int | None:
    """终止一个子进程：先 terminate，grace 秒内不退再 kill。

    功能：给 CLI 一点收尾时间（它可能在写进度文件），超时后强杀，
          保证「终止」这个动作一定会结束、不会把 HTTP 请求挂死。
    参数：
        proc: subprocess.Popen 实例（或测试替身，只需 `terminate/kill/poll`）。
    返回：子进程退出码；两种方式都没退掉时返回 None。
    异常：无（`ProcessLookupError` 视为已退出，按 poll 结果返回）。
    副作用：向子进程发信号，可能强杀。
    """
    try:
        proc.terminate()
    except ProcessLookupError:
        return proc.poll()
    deadline = time.monotonic() + ABORT_GRACE_SECONDS
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            return code
        time.sleep(RUN_LOCK_POLL_SECONDS)
    try:
        proc.kill()
    except ProcessLookupError:
        return proc.poll()
    deadline = time.monotonic() + ABORT_KILL_WAIT_SECONDS
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            return code
        time.sleep(RUN_LOCK_POLL_SECONDS)
    return proc.poll()


def _record_launch_as_of(server: Any, as_of: str) -> None:
    """记住本次按钮启动的 as_of（进程内状态，供 /api/run-status 定位进度文件）。

    功能：把已确认拿到 CLI 锁的日期写到 server 实例属性上；新一次覆盖旧的。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
        as_of: 最新交易日，形如 2026-12-18。
    返回：无。
    异常：无。
    副作用：改 server 实例上的一个属性；只动内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        server.launched_as_of = as_of


def _read_launch_as_of(server: Any) -> str | None:
    """读取本次按钮启动的 as_of；没有启动记录时返回 None。

    功能：供 /api/run-status 判断该读哪个输出目录。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
    返回：as_of 字符串（YYYY-MM-DD）或 None。
    异常：无。
    副作用：只读内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        value = getattr(server, "launched_as_of", None)
    return value if isinstance(value, str) and value else None


def _clear_launch_as_of(server: Any) -> None:
    """清理启动记录（仅当读到该日期进度已是终态 SUCCESS 时调用）。

    功能：避免已完成的旧日期长期覆盖后续的新交易日口径。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
    返回：无。
    异常：无。
    副作用：删 server 实例上的属性；只动内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        if hasattr(server, "launched_as_of"):
            delattr(server, "launched_as_of")


def _record_launch(
    server: Any, as_of: str, proc: Any, snapshot: rollback.Snapshot
) -> None:
    """记录本次启动的子进程句柄与启动前快照，供「终止并回滚」使用。

    功能：把 Popen 句柄与 `rollback.Snapshot` 一起挂到 server 实例上，使
          `/api/run/abort` 能终止**本次界面启动**的那个子进程并还原库与产物；
          同时清掉上一轮的「已终止」标记，避免新一轮被旧状态盖住。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
        as_of: 本次启动的交易日。
        proc: subprocess.Popen 实例。
        snapshot: `rollback.prepare()` 的返回。
    返回：无。
    异常：无。
    副作用：改 server 实例上的属性；只动内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        server.launch_record = {
            "as_of": as_of,
            "compact": as_of.replace("-", ""),
            "proc": proc,
            "snapshot": snapshot,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        server.launched_as_of = as_of
        if hasattr(server, "aborted_run"):
            delattr(server, "aborted_run")


def _read_launch_record(server: Any) -> dict[str, Any] | None:
    """读本次界面启动的记录（含子进程句柄与快照）；没有则返回 None。

    功能：供 `/api/run/abort` 判断「有没有本界面启动的复盘在跑」。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
    返回：记录字典或 None。
    异常：无。
    副作用：只读内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        record = getattr(server, "launch_record", None)
    return record if isinstance(record, dict) else None


def _clear_launch_record(server: Any) -> None:
    """清掉启动记录（子进程已终止或已到终态时调用）。

    功能：避免已结束的子进程句柄与快照长期占着内存、挡住下一次启动。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
    返回：无。
    异常：无。
    副作用：删 server 实例上的属性；只动内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        if hasattr(server, "launch_record"):
            delattr(server, "launch_record")
        if hasattr(server, "launched_as_of"):
            delattr(server, "launched_as_of")


def _record_aborted_run(server: Any, as_of: str) -> None:
    """记下「本次启动被终止并已回滚」，供页面把状态显示成「已终止」。

    功能：回滚会把进度文件随产物目录一起还原/删除，若不留内存标记，
          `/api/run-status` 只能报 NOT_STARTED，页面会退回「未运行」，与事实不符。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
        as_of: 被终止的交易日。
    返回：无。
    异常：无。
    副作用：改 server 实例上的属性；只动内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        server.aborted_run = {
            "as_of": as_of,
            "compact": as_of.replace("-", ""),
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }


def _read_aborted_run(server: Any) -> dict[str, Any] | None:
    """读「已终止」标记；没有则返回 None。

    功能：`_status_snapshot` 据此把该跑批日的状态改写为 ABORTED。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
    返回：标记字典或 None。
    异常：无。
    副作用：只读内存，不写盘。
    """
    with _LAUNCH_STATE_LOCK:
        record = getattr(server, "aborted_run", None)
    return record if isinstance(record, dict) else None


def _discard_run_snapshot(server: Any) -> str | None:
    """丢掉本次启动的启动前快照，返回被删的快照目录名。

    功能：整轮跑成功后，这份快照**永远不会再被用到**（abort 只对在跑的子进程
          有意义），而一份就是整个库的大小。故成功终态一到就删，不等
          `prune(keep=3)` 慢慢轮换——否则连续几个成功日就会白占几 GB。
          失败与「终止并回滚」的快照一律保留，供人工取证/回滚。
    参数：
        server: ThreadingHTTPServer 实例（self.server）。
    返回：被删掉的快照目录名；没有快照可删时返回 None。
    异常：无（`shutil.rmtree` 在 `discard()` 里已 `ignore_errors=True`）。
    副作用：删除 `data/tmp/rollback/<跑批日>_<时间戳>/` 整棵目录。
    """
    record = _read_launch_record(server)
    if record is None:
        return None
    snapshot = record.get("snapshot")
    if not isinstance(snapshot, rollback.Snapshot):
        return None
    name = snapshot.dir_path.name
    rollback.discard(snapshot)
    return name


def _completed_progress_for(as_of: str) -> dict[str, Any] | None:
    """判断某交易日是否「真已完成」：进度文件存在且阶段状态表明整轮完成。

    功能：CLI 遇 skip flag 直接退出码 1，但不看退出码一条不认；
          必须同时满足「进度文件存在」与「overall_status=SUCCESS 且各阶段全 OK/SKIP」，
          两条件同时成立才返回进度字典，否则返回 None（由调用方按真失败回报）。
    参数：
        as_of: 跑批日期，形如 2026-12-18。
    返回：
        进度文件解析后的 dict；不满足条件时为 None。
    异常：无（读取/解析失败一律视为「不满足」）。
    副作用：只读一个 JSON 文件，不写盘。
    """
    compact = as_of.replace("-", "")
    path = config.OUTPUTS_DIR / compact / RUN_PROGRESS_FILE_NAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("as_of") != as_of:
        return None
    if raw.get("overall_status") != "SUCCESS":
        return None
    stages = raw.get("stages")
    if not isinstance(stages, list) or not stages:
        return None
    for stage in stages:
        if not isinstance(stage, dict):
            return None
        if stage.get("status") not in _COMPLETED_STAGE_STATUSES:
            return None
    return raw


def _status_snapshot(server: Any) -> dict[str, Any]:
    """构造 /api/run-status 用的快照：进度目录优先取本次按钮启动的 as_of。

    功能：有启动记录时读该 as_of 对应的 data/outputs/<紧凑日>/run_progress.json；
          无启动记录时回落到库中最新交易日口径，并在响应里写明 date 与 date_source，
          不猜日期。页面自身的 collect_snapshot 口径不受影响。
    参数：
        server: ThreadingHTTPServer 实例（self.server），读其启动记录属性。
    返回：
        在 collect_snapshot 基础上改写 run_date/run_date_compact/progress，
        并追加 date / date_source 字段的快照字典。
    异常：无（读取失败由子函数内部消化）。
    副作用：只读文件与内存，不写盘。
    """
    snap = collect_snapshot()
    launched = _read_launch_as_of(server)
    if launched:
        target_date = launched
        date_source = "launch_record"
    else:
        latest = read_bar_latest_date()
        target_date = str(latest["date"])
        date_source = str(latest.get("source") or "unavailable")
    compact = target_date.replace("-", "")
    snap["run_date"] = target_date
    snap["run_date_compact"] = compact
    snap["progress"] = read_run_progress(compact)
    snap["date"] = target_date
    snap["date_source"] = date_source
    # 本次启动被「终止并回滚」后，进度文件已随产物目录一起被还原/删除，
    # 若不留内存标记就只能报 NOT_STARTED，页面会退回「未运行」，与事实不符。
    aborted = _read_aborted_run(server)
    if (
        aborted is not None
        and aborted.get("compact") == compact
        and snap["progress"]["state"] == "NOT_STARTED"
    ):
        snap["progress"] = {
            "state": "ABORTED",
            "progress": None,
            "lock_held": False,
            "stalled": False,
            "error": None,
            "path": None,
        }
    # 读到终态（SUCCESS/FAILED）后就清掉本次启动记录，避免旧的已启动日期长期
    # 盖住后续新交易日；清掉之后下一次请求自然回落到最新交易日口径。
    # 成功的那一轮顺手把启动前快照删掉：它再也不会被用到，而一份就是整个库。
    # 失败的一轮保留快照（供人工取证/回滚），交给 prune(keep=3) 轮换。
    if launched and snap["progress"]["state"] in ("SUCCESS", "FAILED"):
        if snap["progress"]["state"] == "SUCCESS":
            _discard_run_snapshot(server)
        _clear_launch_record(server)
    return snap


def _is_loopback_origin(origin: str, port: int) -> bool:
    """判断 Origin 是否为本页自身的回环来源。

    功能：只接受 `http://127.0.0.1:<本服务端口>` 与 `http://localhost:<本服务端口>`，
          端口不符也拒绝，防端口混淆；任何外部域名一律拒绝。
    参数：
        origin: 请求头 Origin 的值。
        port: 本服务实际监听端口。
    返回：
        True 表示放行，False 表示应 403。
    异常：无。
    副作用：无（纯函数）。
    """
    if not origin:
        return False
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        origin_port = parts.port
    except ValueError:
        return False
    # 缺省端口（80/443）不是本服务的端口，一律按不符处理
    return origin_port == port


def _dumps(payload: dict[str, Any]) -> str:
    """把响应字典序列化成对外 JSON 文本。

    功能：统一 `ensure_ascii=False`（中文原因要可读）与两空格缩进，
          让 curl 出来的回包直接能看，不出现 \\uXXXX。
    参数：
        payload: 待序列化的字典。
    返回：
        JSON 文本。
    异常：payload 含不可序列化对象时抛 TypeError（不吞）。
    副作用：无。
    """
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _run_failed_payload(
    as_of: str,
    command: str,
    reason: str,
    **extra: Any,
) -> dict[str, Any]:
    """拼「没有启动成功」的回包体。

    功能：`started` / `ok` 恒为 False，任何拒绝分支都不许把 `started` 写成 True；
          原因与日期来源集中在这里，避免多分支写法走样。
    参数：
        as_of: 跑批日。
        command: 实际执行的命令行文本。
        reason: 给用户看的中文原因。
        **extra: 附加字段，如 `lock_file`、`pid`、`exit_code`。
    返回：
        可直接 JSON 序列化的字典。
    异常：无。
    副作用：无。
    """
    payload: dict[str, Any] = {
        "ok": False,
        "started": False,
        "reason": reason,
        "date": as_of,
        "date_source": "bar",
        "command": command,
    }
    payload.update(extra)
    return payload


def _run_started_payload(as_of: str, command: str, pid: int) -> dict[str, Any]:
    """拼「已启动」的回包体。

    功能：只有真等到 CLI `.lock` 才调用它，`started=true` 的唯一出口。
    参数：
        as_of: 跑批日。
        command: 实际执行的命令行文本。
        pid: 子进程号。
    返回：
        可直接 JSON 序列化的字典。
    异常：无。
    副作用：无。
    """
    return {
        "ok": True,
        "started": True,
        "reason": "已启动，进度见 data/outputs/<跑批日>/run_progress.json。",
        "date": as_of,
        "date_source": "bar",
        "command": command,
        "pid": pid,
    }


def _run_completed_payload(as_of: str, command: str) -> dict[str, Any]:
    """拼「该交易日已完成、未重跑」的回包体（HTTP 200）。

    功能：CLI 遇 skip flag 直接退出码 1，但只有同时确认进度文件存在且
          阶段状态全为 OK/SKIP 时才会走到这里，故名正言顺地回 200 + started=false。
    参数：
        as_of: 最新交易日。
        command: 本次实际拼出的命令行文本（不含 --force）。
    返回：
        可直接 JSON 序列化的字典；`completed=True` 供前端区分于被拒。
    异常：无。
    副作用：无。
    """
    return {
        "ok": True,
        "started": False,
        "completed": True,
        "reason": (
            f"该交易日（{as_of}）已完成，未重跑；要重跑请用 run {as_of} --force"
        ),
        "date": as_of,
        "date_source": "bar",
        "command": command,
    }


class _BoardHandler(BaseHTTPRequestHandler):
    """本机看板请求处理器。

    功能：按方法分派；GET 走静态白名单与页面渲染，POST 唯一入口为 /api/run。
    参数：由 HTTPServer 构造（socket、地址、server 实例）。
    返回：无。
    异常：内部异常统一转 500 并打日志，不让进程崩。
    副作用：写响应；只读磁盘。
    """

    # 协议版本固定 HTTP/1.1，便于用 keep-alive 降低轮询开销
    protocol_version = "HTTP/1.1"

    # 由 create_server 注入
    quiet: bool = False

    # ---------- 基础设施 ----------

    def log_message(self, format: str, *args: Any) -> None:
        """按 quiet 开关决定是否打访问日志。

        功能：覆盖父类，默认安静；开发时传 quiet=False 可见逐请求日志。
        参数：
            format: 父类传入的日志格式串。
            *args: 格式串参数。
        返回：无。
        异常：无。
        副作用：往 stderr 写一行。
        """
        if not self.quiet:
            sys.stderr.write(
                f"{self.address_string()} - - [{self.log_date_time_string()}] {format % args}\n"
            )

    def _server_port(self) -> int:
        """取本服务实际监听端口。

        功能：供 Origin 端口比对使用。
        参数：无。
        返回：端口整数。
        异常：无。
        副作用：无。
        """
        sock = self.server.server_address  # type: ignore[attr-defined]
        # server_address 在类型上是 (host, port) | str | Buffer 的联合，
        # 本服务恒为 TCP 二元组；先收窄成 tuple 再取端口，避免直接下标触发 mypy [index]。
        if isinstance(sock, tuple):
            return int(sock[1])
        raise TypeError(f"server_address 不是 TCP 元组：{sock!r}")

    def _common_headers(self) -> dict[str, str]:
        """给所有响应加安全头。

        功能：防 MIME 嗅探、防被外部页面套壳取数、限制 referrer。
        参数：无。
        返回：头名字典。
        异常：无。
        副作用：无（纯函数）。
        """
        return {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            # 只允许同源资源与内联样式（tokens.css/app.css 走同源 /static）。
            # style-src 需允许 inline，因为页面里少量样式属性来自设计资产约定。
            "Content-Security-Policy": (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; script-src 'self'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            ),
            "X-Frame-Options": "DENY",
            "Cache-Control": "no-store",
        }

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        payload: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """发送一段字节响应。

        功能：统一塞入安全头与 Content-Length，避免分块编码歧义。
              发响应前顺带回收库旁只读打开的 `-wal`/`-shm` 残留（W167 P3-1），
              让 abort 200 响应发出时旁挂已经不存在。
        参数：
            status: HTTP 状态码。
            content_type: Content-Type 值。
            payload: 响应体字节。
            extra_headers: 额外响应头。
        返回：无。
        异常：无（发送失败由 http.server 处理）。
        副作用：写 socket；响应前以只读查询方式连接一次 `config.DB_PATH`，
              可能让 SQLite 删掉库旁的空旁挂文件。
        """
        _reclaim_db_sidecars()
        self.send_response(status)
        headers = self._common_headers()
        if extra_headers:
            headers.update(extra_headers)
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(payload))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def _send_text(
        self, status: int, body: str, content_type: str = "text/html; charset=utf-8"
    ) -> None:
        """发送文本响应。

        功能：UTF-8 编码后走 _send_bytes。
        参数：
            status: HTTP 状态码。
            body: 响应文本。
            content_type: Content-Type 值。
        返回：无。
        异常：无。
        副作用：写 socket。
        """
        self._send_bytes(status, content_type, body.encode("utf-8"))

    def _send_json(self, status: int, body: str) -> None:
        """发送 JSON 响应。

        功能：给 /api 用，Content-Type 固定 application/json。
        参数：
            status: HTTP 状态码。
            body: JSON 文本（调用方保证已序列化）。
        返回：无。
        异常：无。
        副作用：写 socket。
        """
        self._send_text(status, body, "application/json; charset=utf-8")

    def _check_origin(self) -> None:
        """校验 /api/* 的来源。

        功能：Origin 存在且不是本服务回环来源时抛 _OriginRejected；
              无 Origin 头（同源导航、curl、本机直连）放行——服务本身已只绑回环，
              真正的跨站威胁来自带 Origin 的外部页面，故只对它设闸。
        参数：无。
        返回：无。
        异常：
            _OriginRejected: 来源非本服务回环地址时抛出。
        副作用：无。
        """
        origin = self.headers.get("Origin")
        if origin is None:
            return
        if not _is_loopback_origin(origin, self._server_port()):
            raise _OriginRejected(origin)

    # ---------- GET ----------

    def do_GET(self) -> None:
        """处理 GET：静态白名单 → 页面路由 → /api 只读端点。

        功能：按路径分派；路径先去掉查询串与百分号编码，再走精确白名单，
              任何不在白名单里的静态路径直接 404，杜绝路径穿越。
        参数：无（从 self.path 取）。
        返回：无。
        异常：内部异常转 500。
        副作用：写响应；只读磁盘。
        """
        parsed = urlsplit(self.path)
        raw_path = parsed.path
        path = unquote(raw_path)
        # 查询串交给 /api 端点自己解释（当前只有 /api/portfolio 用 date 参数）
        query = parse_qs(parsed.query, keep_blank_values=False)

        try:
            if self._try_serve_static(path):
                return
            if self._try_serve_api(path, query):
                return

            # 3) 页面路由
            if path in PAGE_ROUTES:
                snap = _attach_ui_data(collect_snapshot())
                self._send_text(HTTPStatus.OK, render_page(snap, path))
                return

            # 4) 其余一律 404
            self._send_text(
                HTTPStatus.NOT_FOUND,
                '<!doctype html><meta charset="utf-8"><title>404</title>'
                '<p>没有这个页面。<a href="/">回到持仓情况</a></p>',
            )
        except _OriginRejected:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                '{"ok": false, "error": "origin not allowed: only loopback same-port is accepted"}',
            )
        except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
            # 只吞已知的 I/O、解析、键与数据库错误，且必打完整栈——不静默。
            # 其余异常继续向上冒（http.server 会打栈并断开该连接），不假装正常。
            self.log_message("GET %s 处理失败：%r", self.path, exc)
            traceback.print_exc(file=sys.stderr)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                '{"ok": false, "error": "internal error"}',
            )

    def _try_serve_static(self, path: str) -> bool:
        """按白名单发静态文件；未命中返回 False 交回上层继续路由。

        功能：静态路径**精确匹配**，不做任何目录拼接，杜绝路径穿越。
        参数：
            path: 已解码的请求路径。
        返回：
            True 表示已处理并写响应；False 表示不是静态路径。
        异常：无。
        副作用：命中时读盘并写响应。
        """
        if path in STATIC_WHITELIST:
            self._serve_static(path)
            return True
        if path.startswith("/static/"):
            self._send_text(
                HTTPStatus.NOT_FOUND,
                '<!doctype html><meta charset="utf-8"><title>404</title>'
                "<p>静态资源不在白名单内。</p>",
            )
            return True
        return False

    def _try_serve_api(
        self, path: str, query: dict[str, list[str]] | None = None
    ) -> bool:
        """按 /api 只读端点发响应；未命中返回 False。

        功能：/api 下**所有**路径先做回环来源校验，再区分已知端点，
              未知端点一律 404，不给任何写入机会。
        参数：
            path: 已解码的请求路径。
            query: 已解析的查询串（`parse_qs` 结果），供 /api/portfolio 取 date。
        返回：
            True 表示已处理并写响应；False 表示不是 /api 路径。
        异常：
            _OriginRejected: 来源非回环同端口，由 do_GET 转 403。
        副作用：命中时写响应；只读。
        """
        if not path.startswith("/api/"):
            return False
        self._check_origin()
        if path == API_STATUS_PATH:
            self._send_json(
                HTTPStatus.OK, render_run_status(_status_snapshot(self.server))
            )
            return True
        if path == API_PORTFOLIO_PATH:
            self._serve_portfolio(query or {})
            return True
        if path == API_UPDATE_CHECK_PATH:
            self._serve_update_check()
            return True
        self._send_json(
            HTTPStatus.NOT_FOUND,
            '{"ok": false, "error": "unknown api route"}',
        )
        return True

    def _serve_update_check(self) -> None:
        """只读判定「现在该不该更新数据」，不写库、不启子进程、不写文件。

        功能：GET /api/update-check（需求 §三 A-02）：调 sources.check_update()
              取 can_update / latest_trade_date / db_latest_date / now / basis。
              判定成功回 200；判不出来（行情源不可达、读库失败）回 503，
              回包仍带 can_update=false 与一句人话 error，技术详情只写 stderr
              不进响应体，也不冒充「已完成」（A-05）。
        参数：无（无查询参数）。
        返回：无（直接写响应体）。
        异常：_OriginRejected: 已在调用方校验过来源，这里不会再抛。
        副作用：只读打开数据库一次（如有）；访问一次行情源；失败时往 stderr 写一行。
        """
        payload = check_update()
        detail = payload.pop("detail", None)
        if not payload.get("ok"):
            if detail is not None:
                sys.stderr.write(f"update-check 判定失败：{detail}\n")
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, _dumps(payload))
            return
        self._send_json(HTTPStatus.OK, _dumps(payload))

    def _serve_portfolio(self, query: dict[str, list[str]]) -> None:
        """按交易日返回当日现金、持仓市值、总资产与持仓明细（只读）。

        功能：`GET /api/portfolio?date=YYYY-MM-DD`；date 缺省取「有账的最新交易日」
              （先按 bar 最新交易日试，落在可出数日期之外时退到 available_dates 末项）。
              四种失败分开报，不混成一个 200 空壳：
                · 日期形状非法 → 400（不查库，直接把可读原因回去）；
                · 日期合法但不在 available_dates（该日无快照也无成交）→ 400，
                  并列出可选日期，页面据此提示，不显示 0；
                · 读库失败／账户表为空／库缺失 → 500，带后端给的原因；
                · 账户组不出数（缺流水笔数或缺当日收盘价）**不是**失败，
                  由 payload 里各自的 source/reason 如实表达，仍回 200。
        参数：
            query: `parse_qs` 解析后的查询参数；只认 `date` 一个键。
        返回：无（直接写响应体）。
        异常：
            _OriginRejected: 已在调用方校验过来源，这里不会再抛。
        副作用：只读打开数据库一次；写响应。
        """
        raw_values = query.get("date") or []
        raw_date = str(raw_values[0]).strip() if raw_values else ""
        if raw_date:
            try:
                datetime.strptime(raw_date, config.DATE_FORMAT_DASHED)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    json.dumps(
                        {
                            "ok": False,
                            "date": raw_date,
                            "error": f"日期格式非法：{raw_date}，应为 YYYY-MM-DD 的真实日期",
                        },
                        ensure_ascii=False,
                    ),
                )
                return

        payload = read_portfolio_on(raw_date) if raw_date else _latest_portfolio()
        if not payload.get("ok"):
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                json.dumps(
                    {
                        "ok": False,
                        "date": payload.get("date") or raw_date,
                        "error": payload.get("error") or "读取当日资产与持仓失败",
                    },
                    ensure_ascii=False,
                ),
            )
            return
        dates = [str(item) for item in payload.get("available_dates") or []]
        if raw_date and raw_date not in dates:
            hint = "、".join(dates[-5:]) if dates else "无"
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                json.dumps(
                    {
                        "ok": False,
                        "date": raw_date,
                        "error": (
                            f"该交易日没有账可看：{raw_date} 既无净值快照也无成交；"
                            f"可选日期（最近 5 个）：{hint}"
                        ),
                        "available_dates": dates,
                    },
                    ensure_ascii=False,
                ),
            )
            return
        self._send_json(HTTPStatus.OK, json.dumps(payload, ensure_ascii=False))

    def _serve_static(self, path: str) -> None:
        """从白名单取文件并发送。

        功能：只读白名单登记的绝对路径；文件缺失时 404 而不是 500。
        参数：
            path: 已解码的请求路径，必须是 STATIC_WHITELIST 的键。
        返回：无。
        异常：无（读失败转 500）。
        副作用：读一个文件、写 socket。
        """
        target = STATIC_WHITELIST[path]
        if not target.is_file():
            self._send_text(
                HTTPStatus.NOT_FOUND,
                '<!doctype html><meta charset="utf-8"><title>404</title>'
                "<p>静态资源文件不存在。</p>",
            )
            return
        content_type = _STATIC_CONTENT_TYPES.get(
            target.suffix.lower(), "application/octet-stream"
        )
        self._send_bytes(HTTPStatus.OK, content_type, target.read_bytes())

    # ---------- POST：唯一写入口 ----------

    def do_POST(self) -> None:
        """处理 POST：唯一受控写入口 /api/run，以及配套的终止端点 /api/run/abort。

        功能：接受 /api/run 与 /api/run/abort；其余路径 404。以 `subprocess` 起
              `python -m stockgroup run <最新交易日> --commit`，并发控制复用 CLI 自己的
              `data/outputs/<最新交易日>/.lock`：锁已在（或本进程内已有一次正在起）
              → 409，不排队、不并发；真起起来了 → 202 + `started=true`。
              /api/run/abort 只终止**本次界面启动**的那个子进程，并把库与当日产物
              还原到点击启动之前（需求 §一④）。
              请求体里的任何业务参数一律不采纳，日期取库中 bar 最新交易日。
        参数：无（从 self.path 与 self.rfile 取）。
        返回：无。
        异常：内部异常转 500。
        副作用：起一个 CLI 子进程；写库、进度文件与 skip flag 均由该子进程按
                `--commit` 契约完成，HTTP 处理器本身不直接写库、不碰 CLI 的锁文件。
                 终止端点会杀子进程并按快照还原库、当日产物、采集目录与派生层
                 （`data/hub` 与 `data/stockgroup_hub.db`）。
        """
        raw_path = urlsplit(self.path).path
        path = unquote(raw_path)

        # 请求体一律读完丢弃：本端点不接受业务参数，读完才能保持 keep-alive 正常
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(min(length, 1 << 20))

        try:
            self._check_origin()
        except _OriginRejected:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                '{"ok": false, "error": "origin not allowed: only loopback same-port is accepted"}',
            )
            return

        if path == API_ABORT_PATH:
            self._handle_abort_request()
            return

        if path != API_RUN_PATH:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                '{"ok": false, "error": "unknown api route"}',
            )
            return

        self._handle_run_request()

    def _handle_run_request(self) -> None:
        """处理 /api/run：拿窗口期互斥后交给真实启动流程。

        功能：见模块级锁文件说明——并发以 CLI 的 `.lock` 为准。
              as_of 取库中 bar 最新交易日（`read_bar_latest_date`，与页面同一来源）；
              取不到就如实返回失败，不猜日期、不回退服务器当日。
              本方法只负责「进程内窗口期互斥 + 兜底异常」，具体分支见
              `_launch_or_reject`；拆开是为了单函数不超 60 行（代码规范 D-05 硬约束）。
        参数：无。
        返回：无。
        异常：内部异常转 500（已在本方法内消化并打完整栈）。
        副作用：可能起 CLI 子进程、可能终止未取到锁的子进程。
        """
        latest = read_bar_latest_date()
        if latest.get("source") != "bar" or not latest.get("date"):
            detail = str(latest.get("error") or "bar 表无可用交易日")
            self._reply_run_failure(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "",
                "",
                f"取不到最新交易日：{detail}",
                date_source="unavailable",
            )
            return
        as_of = str(latest["date"])
        lock_path = _run_lock_path(as_of)
        command = _run_command_text(as_of)

        # ① 进程内窗口期互斥：不排队，拿不到锁的当面拒
        if not _SPAWN_MUTEX.acquire(blocking=False):
            self._reply_run_failure(
                HTTPStatus.CONFLICT,
                as_of,
                command,
                "已有一个启动请求正在处理，同一时刻只允许一个复盘。",
            )
            return

        try:
            self._launch_or_reject(as_of, lock_path, command)
        except (OSError, ValueError, sqlite3.Error) as exc:
            # 只吞已知的 I/O、解析与数据库错误，且必打完整栈——不静默
            self.log_message("POST %s 处理失败：%r", self.path, exc)
            traceback.print_exc(file=sys.stderr)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                '{"ok": false, "started": false, "error": "internal error"}',
            )
        finally:
            _SPAWN_MUTEX.release()

    def _reply_run_failure(
        self,
        status: int,
        as_of: str,
        command: str,
        reason: str,
        **extra: Any,
    ) -> None:
        """回一个「没有启动成功」的 JSON，如实带原因与可选细节。

        功能：把 409/500 各分支的重复字典拼装收成一处，避免同一字段
              在多分支里写法走样（`started` 恒 False，不许被写成 True）。
        参数：
            status: HTTP 状态码（409、500 或 503）。
            as_of: 最新交易日。
            command: 实际执行的命令行文本。
            reason: 给用户看的中文原因。
            **extra: 附加字段，如 `lock_file`、`pid`、`exit_code`。
        返回：无。
        异常：无。
        副作用：写响应。
        """
        self._send_json(
            status, _dumps(_run_failed_payload(as_of, command, reason, **extra))
        )

    def _handle_abort_request(self) -> None:
        """处理 /api/run/abort：终止本次界面启动的子进程，并回滚库与当日产物。

        功能：需求 §一④「终止并回滚」的服务端实现：
              ① 没有「本界面启动」的记录 → 409，绝不误杀别的进程；
              ② 子进程已自行结束 → 409，且明确说明「未做任何回滚」；
              ③ 子进程还活着 → terminate（grace 秒后 kill），再按启动前快照
                 还原整库、`<跑批日>` 产物目录、采集落盘目录、派生层目录
                 `data/hub` 与派生层库 `data/stockgroup_hub.db`，并把 `.lock` 与
                 当日完成标记**还原成跑前状态**（跑前有就放回，没有才删）；
              ④ 回滚是否成功如实写进响应，成功才报 `rolled_back=true`。
        参数：无（从 self.server 取启动记录）。
        返回：无。
        异常：无（快照还原失败转 500 并如实说明「库未还原」）。
        副作用：杀子进程；覆盖 `config.DB_PATH`；删除/还原产物目录、采集目录、
              派生层目录与派生层库、锁文件。
        """
        record = _read_launch_record(self.server)
        if record is None:
            self._reply_abort_failure(
                HTTPStatus.CONFLICT, "本次界面没有启动中的复盘，无可终止的子进程。"
            )
            return

        as_of = str(record.get("as_of") or "")
        proc = record.get("proc")
        snapshot = record.get("snapshot")
        exit_code = proc.poll() if proc is not None else None
        if proc is None or exit_code is not None:
            _clear_launch_record(self.server)
            self._reply_abort_failure(
                HTTPStatus.CONFLICT,
                f"子进程已自行结束（exit_code={exit_code}），无需终止；本次未做任何回滚。",
                exit_code=exit_code,
            )
            return

        exit_code = _terminate_process(proc)
        try:
            facts = (
                rollback.restore(snapshot)
                if isinstance(snapshot, rollback.Snapshot)
                else {
                    "db_restored": False,
                    "outputs_action": "kept",
                    "collect_action": "kept",
                    "hub_action": "kept",
                    "hub_db_restored": False,
                    "hub_db_sha256": "",
                    "removed_files": [],
                    "restored_files": [],
                    "db_sha256": "",
                }
            )
        except (OSError, sqlite3.Error) as exc:
            # 回滚失败必须如实报「未回滚」，不能杀完进程就宣称已还原
            self.log_message("POST %s 回滚失败：%r", self.path, exc)
            traceback.print_exc(file=sys.stderr)
            _clear_launch_record(self.server)
            _record_aborted_run(self.server, as_of)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                _dumps(
                    {
                        "ok": False,
                        "aborted": True,
                        "rolled_back": False,
                        "as_of": as_of,
                        "exit_code": exit_code,
                        "error": f"子进程已终止，但回滚失败：{exc}",
                    }
                ),
            )
            return

        rollback.prune()
        _clear_launch_record(self.server)
        _record_aborted_run(self.server, as_of)
        self._send_json(
            HTTPStatus.OK,
            _dumps(
                {
                    "ok": True,
                    "aborted": True,
                    "rolled_back": bool(facts.get("db_restored"))
                    or facts.get("outputs_action") in ("restored", "removed")
                    or bool(facts.get("hub_db_restored"))
                    or facts.get("hub_action") in ("restored", "removed"),
                    "as_of": as_of,
                    "exit_code": exit_code,
                    "db_restored": facts.get("db_restored"),
                    "outputs_action": facts.get("outputs_action"),
                    "collect_action": facts.get("collect_action"),
                    "hub_action": facts.get("hub_action"),
                    "hub_db_restored": facts.get("hub_db_restored"),
                    "hub_db_sha256": facts.get("hub_db_sha256"),
                    "removed_files": facts.get("removed_files"),
                    "restored_files": facts.get("restored_files"),
                    "reason": "已终止并回滚到启动前状态",
                }
            ),
        )

    def _reply_abort_failure(self, status: int, reason: str, **extra: Any) -> None:
        """回一个「没有终止成功」的 JSON，如实带原因。

        功能：把 409/500 的字典拼装收成一处，`aborted`/`rolled_back` 恒 False，
              不许被写成 True（未终止就不能报终止）。
        参数：
            status: HTTP 状态码。
            reason: 给用户看的中文原因。
            **extra: 附加字段，如 `exit_code`。
        返回：无。
        异常：无。
        副作用：写响应。
        """
        payload: dict[str, Any] = {
            "ok": False,
            "aborted": False,
            "rolled_back": False,
            "error": reason,
        }
        payload.update(extra)
        self._send_json(status, _dumps(payload))

    def _launch_or_reject(self, as_of: str, lock_path: Path, command: str) -> None:
        """真起子进程并在确认取到 CLI 锁后回 202；任何不确定都如实拒。

        功能：② 锁已在 → 409；③ 拍启动前快照（库 + 当日产物 + 采集目录 + 派生层
              两块）；④ Popen 失败 → 500；
              ⑤ 起不来锁 → 409/500（并把没用上的快照丢掉）；⑥ 拿到锁 → 202，
              同时记下子进程句柄与快照供 /api/run/abort 使用。
              所有判断都以 CLI 的 `.lock` 为准，不拿 `Popen` 返回对象成功冒充
              「流水线在跑」。
        参数：
            as_of: 跑批日。
            lock_path: 本跑批日对应的 CLI 锁文件路径。
            command: 命令行文本（仅用于回包展示）。
        返回：无。
        异常：OSError / ValueError / sqlite3.Error 由调用方兜底。
        副作用：拍一份快照（复制整库、当日产物、采集目录、`data/hub` 与
              `data/stockgroup_hub.db`）并裁到 3 份；起子进程；写响应。
        """
        if lock_path.is_file():
            self._reply_run_failure(
                HTTPStatus.CONFLICT,
                as_of,
                command,
                "当日已有复盘在跑：CLI 锁文件 "
                f"data/outputs/{as_of.replace('-', '')}/{RUN_LOCK_FILE_NAME} 存在，"
                "按契约不排队、不并发。若确认是陈锁，请按手册人工删除后重试。",
                lock_file=_display_path(lock_path),
            )
            return

        # 需求 §一④：只有「点击启动之前」的快照才可能把库与产物真的还原回去，
        # 所以快照必须在起子进程之前拍；拍不出来就不许起子进程（宁可报失败）。
        snapshot = rollback.prepare(as_of, as_of.replace("-", ""))
        rollback.prune()

        try:
            proc = subprocess.Popen(
                _run_argv(as_of),
                cwd=str(config.PROJECT_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            rollback.discard(snapshot)
            self._reply_run_failure(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                as_of,
                command,
                f"子进程启动失败：{exc}",
            )
            return

        if not _wait_for_lock(lock_path, proc):
            # 没拿到锁说明这轮没真跑起来，快照用不上，丢掉免得挤掉可用的旧快照
            rollback.discard(snapshot)
            self._report_launch_not_confirmed(as_of, command, proc)
            return

        # 记住本次按钮启动的 as_of（供 /api/run-status 定位进度文件）与子进程句柄 /
        # 启动前快照（供 /api/run/abort 终止并回滚）；新一次覆盖旧的
        _record_launch(self.server, as_of, proc, snapshot)
        self._send_json(
            HTTPStatus.ACCEPTED,
            _dumps(_run_started_payload(as_of, command, proc.pid)),
        )

    def _report_launch_not_confirmed(self, as_of: str, command: str, proc: Any) -> None:
        """子进程起了但没等到 CLI 锁时，按「活着 / 已退出」分别如实回报。

        功能：宁可报失败也不谎报 `started=true`——这是「不伪造能跑」的落点。
        参数：
            as_of: 跑批日。
            command: 命令行文本。
            proc: Popen 返回对象（或测试替身，只需 `poll()` 与 `pid`）。
        返回：无。
        异常：无。
        副作用：写响应。
        """
        exit_code = proc.poll()
        if exit_code is None:
            self._reply_run_failure(
                HTTPStatus.CONFLICT,
                as_of,
                command,
                f"子进程已起（pid={proc.pid}）但 "
                f"{RUN_LOCK_CONFIRM_SECONDS:g} 秒内未取得 CLI 锁，"
                "无法确认流水线在跑。请查 data/outputs/ 与进程状态。",
                pid=proc.pid,
            )
            return
        if exit_code == 1 and _completed_progress_for(as_of) is not None:
            # 双重确认：退出码 1（skip flag 的约定退码）+ 进度文件为整轮完成，
            # 才判「已完成、未重跑」；否则仍按真失败回报。
            _record_launch_as_of(self.server, as_of)
            self._send_json(
                HTTPStatus.OK,
                _dumps(_run_completed_payload(as_of, command)),
            )
            return
        self._reply_run_failure(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            as_of,
            command,
            f"子进程立即退出（exit_code={exit_code}），未取得锁，"
            "流水线没有跑起来。请直接跑该命令查看报错。",
            exit_code=exit_code,
        )


def create_server(
    port: int = DEFAULT_PORT, *, quiet: bool = True
) -> ThreadingHTTPServer:
    """创建只绑回环的看板服务（尚未 serve_forever）。

    功能：构造 ThreadingHTTPServer 实例并注入 quiet 开关；地址恒为 127.0.0.1。
    参数：
        port: 监听端口；0 表示由系统分配空闲端口（测试用）。
        quiet: True 时不打逐请求访问日志。
    返回：
        已绑定但未开始服务的 ThreadingHTTPServer。
    异常：
        OSError: 端口被占用或无权限绑定时抛出，由调用方提示用户换端口。
    副作用：占用一个本地回环端口。
    """
    _BoardHandler.quiet = quiet
    httpd = ThreadingHTTPServer((DEFAULT_HOST, port), _BoardHandler)
    httpd.daemon_threads = True
    return httpd


def main(port: int = DEFAULT_PORT, *, quiet: bool = False) -> int:
    """启动看板服务并阻塞，供 CLI 子命令调用。

    功能：创建服务后 serve_forever，Ctrl+C 时干净退出。
    参数：
        port: 监听端口。
        quiet: True 时关闭访问日志。
    返回：
        进程退出码，0 表示正常结束。
    异常：端口占用时抛出 OSError，由 CLI 层转成用户可读错误。
    副作用：监听回环端口直到被中断。
    """
    httpd = create_server(port=port, quiet=quiet)
    addr = httpd.server_address
    # server_address 的类型是 (host, port) | str | Buffer 的联合；
    # TCP 服务恒为二元组，这里显式收窄并对 bytes 主机名解码，
    # 既满足 mypy 的 [str-bytes-safe]（f-string 里塞 bytes 会印出 b'...'），
    # 也保证启动行一定是人类可读的 http://127.0.0.1:<port>/。
    host = addr[0]
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    elif not isinstance(host, str):
        host = str(host)
    actual_port = int(addr[1]) if isinstance(addr, tuple) else port
    print(f"stockgroup 看板已启动：http://{host}:{actual_port}/", flush=True)
    print("只绑回环 127.0.0.1，Ctrl+C 结束。", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        httpd.server_close()
    return 0

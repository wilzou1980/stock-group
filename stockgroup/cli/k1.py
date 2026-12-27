"""`k1` 命令实现：关卡 1 数据入库自证的八条判据（K1-1~K1-8）。

功能：
    逐条跑 `docs/运维/替换顺序表_20261208.md` §3.1 的八条判据，输出
    `K1-1 … PASS/WARN/FAIL` 逐行结果与末行 `SUMMARY k1_pass=N fail=N warn=N`。
    退出码：**全 PASS 或 PASS+WARN → 0；任一 FAIL → 2**（§3.1.1 判定口径）。

    为什么单独一个子命令而不是塞进 `check`：`check` 判的是派生层（`data_hub`）
    的十项门禁，`k1` 判的是**入库层**（CSV → SQLite `bar`）的行数、日期、取值
    与性能，两者的数据源、失败处置、跑的频率都不同。合成一条命令会让「今天
    该重跑抓数还是该查口径」这个判断失去依据。

    **不删 `check`**：派工要求保留，且两者互补而非替代。

参数：
    命令行：`python -m stockgroup k1 [--db PATH] [--src PATH] [--json] [--no-ingest]`。

返回：
    `run_k1()` 返回进程退出码；其余函数返回 `K1Result` 或中间值。

异常：
    `DataMissingError`: 库文件不存在、库内无 `bar` 表、源目录不存在。
    其余项目异常由 `main()` 统一翻成退出码。

副作用：
    只读目标库与源目录；K1-5/K1-7 在仓库根 `tmp/` 下建一个临时库跑完即删，
    **绝不在生产库上重灌**。

依据：`docs/运维/替换顺序表_20261208.md` §3.1、§3.1.1、§3.1.2；
      `contracts/cli-contracts.md` 附录 B 退出码。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.cli import k1_checks as checks
from stockgroup.cli import k1_ingest, k1_source
from stockgroup.cli.k1_db import db_size_mb as measure_db_mb
from stockgroup.cli.k1_db import load_db_index, open_readonly, require_bar_table
from stockgroup.cli.schema import _display_path
from stockgroup.errors import DataMissingError

# 八条判据的编号顺序，与 `_run_all()` 产出的顺序逐位对应。
# 单独列出来是为了让渲染层能按编号配对，不必依赖列表下标巧合
CRITERION_LABELS: tuple[str, ...] = (
    "K1-1",
    "K1-2",
    "K1-3",
    "K1-4",
    "K1-5",
    "K1-6",
    "K1-7",
    "K1-8",
)

# 控制台降级用的一对字符：U+2212 是数学减号（GBK 编不出），换成 ASCII 连字符。
# 本机控制台是 GBK，原样打印会在 print() 抛 UnicodeEncodeError（缺陷单
# 缺陷单_20261212_bench编码.md §二 已就这个坑立过单）
_MATH_MINUS = "\u2212"
_ASCII_MINUS = "-"


def _console_safe(text: str) -> str:
    """把一段文本里的 U+2212 换成 ASCII `-`，供控制台输出。

    功能：
        GBK 编不出 U+2212，任何写往 stdout/stderr 的字符串在出口前都得过一遍。
        只换这一个字符：别的字符 GBK 都能编，换多了会改动正常文案。

    参数：
        text: 待输出的文本。

    返回：
        减号已降级的文本。

    异常：无。
    副作用：无（纯函数）。
    """
    return text.replace(_MATH_MINUS, _ASCII_MINUS)


def run_k1(args: argparse.Namespace) -> int:
    """`k1` 的对外入口。

    功能：
        跑完八条判据后按「有 FAIL 即 2」定退出码；`--json` 时标准输出只有一行
        JSON，人读文本一律改走标准错误（与 `bench` 同一约定，见契约附录 D.1）。

    参数：
        args: 含 `db`、`src`、`json_output`、`no_ingest`。

    返回：
        0（无 FAIL）或 2（有 FAIL）。

    异常：
        `DataMissingError`: 库或源目录不存在、库内无 `bar` 表（由入口翻成 3）。

    副作用：
        只读库与源；`--no-ingest` 未给时在 `tmp/` 下建临时库跑两次灌库后删除。
    """
    results = _run_all(args)
    payload = _payload(results)
    lines = _render_lines(results)
    _print_result(args, lines, payload)
    return int(payload["exit_code"])


def _db_path(args: argparse.Namespace) -> Path:
    """取目标库路径。

    功能：
        `--db` 给了就用它，否则用 `config.DB_PATH`。

    参数：
        args: 含 `db`（可能为 None）。

    返回：
        库路径（可能不存在于磁盘）。

    异常：无。
    副作用：无（纯路径解析）。
    """
    raw = getattr(args, "db", None)
    return Path(raw) if raw else config.DB_PATH


def _src_path(args: argparse.Namespace) -> Path:
    """取源目录路径。

    功能：
        `--src` 给了就用它，否则用 `config.trade_data_root()`（ingest=program
        时为本仓 `COLLECT_OUT_DIR`，legacy 时为只读 `TRADE_DATA_DIR`）。源目录
        一律只读。

    参数：
        args: 含 `src`（可能为 None）。

    返回：
        源目录路径。

    异常：无。
    副作用：无（纯路径解析）。
    """
    raw = getattr(args, "src", None)
    return Path(raw) if raw else config.trade_data_root()


def _run_all(args: argparse.Namespace) -> list[checks.K1Result]:
    """逐条跑八项判据，顺序与 `CRITERION_LABELS` 一致。

    功能：
        先扫源（约 25 s）再扫库（约 4 s），两份索引供前四条判据共用。K1-5/K1-7
        要真灌库，放在最后跑：前六条若已 FAIL，那两条仍要跑完才谈得上「八条
        逐条有结论」——判据的价值在于给出完整现状，不是尽早退出。

    参数：
        args: 含 `db`、`src`、`no_ingest`。

    返回：
        八条判据结果。

    异常：
        `DataMissingError`: 库或源目录不存在、库内无 `bar` 表。

    副作用：
        只读库与源；未给 `--no-ingest` 时建临时库灌库后删除。
    """
    src_root = _src_path(args)
    if not src_root.is_dir():
        raise DataMissingError(f"行情源目录不存在：{_display_path(src_root)}")
    db_path = _db_path(args)
    if not db_path.is_file():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )

    index = k1_source.scan_source(src_root)
    if index.files == 0:
        raise DataMissingError(f"源目录里没有任何 K 线 CSV：{_display_path(src_root)}")

    conn = open_readonly(db_path)
    try:
        require_bar_table(conn, db_path)
        db_index = load_db_index(conn, index)
        results = [
            checks.check_per_code(index, db_index.row_counts, db_index.date_ids),
            checks.check_total_rows(index, db_index.total_rows),
            checks.check_unique(conn, db_index.total_rows),
            checks.check_day_coverage(index, db_index.day_ids),
        ]
    finally:
        conn.close()

    probe, reason = _run_probe(args, src_root)
    results.append(checks.check_idempotent(probe, reason))
    # K1-7 的体积现量目标库：判据要判的是投入使用的那个库，
    # 临时库的体积只说明新建一个库要多大
    results.append(checks.check_performance(probe, measure_db_mb(db_path), reason))

    conn = open_readonly(db_path)
    try:
        results.append(checks.check_anchor(conn, index))
        results.append(checks.check_sample_values(conn, src_root, index))
    finally:
        conn.close()
    # 顺序必须是 K1-1..K1-8；上面为了共用连接先跑了 1~4，此处按编号重排
    order = {label: position for position, label in enumerate(CRITERION_LABELS)}
    return sorted(results, key=lambda item: order[item.label])


def _run_probe(
    args: argparse.Namespace, src_root: Path
) -> tuple[k1_ingest.IngestProbe | None, str | None]:
    """跑 K1-5 与 K1-7 共用的灌库实测，返回 `(实测结果, 未测原因)`。

    功能：
        两条判据共用同一次实测（连灌两遍的耗时与行数），故探测只做一次、结果
        由调用方分发给两条判据。不往 `args` 上挂私有属性：两条判据的结果都由
        调用点显式装配，中间状态不外泄到命名空间。

        测不了时如实给原因，调用方据此把两条都记 `WARN`：K1-5/K1-7 的实测会
        在 `tmp/` 下建临时库并连灌两遍源全量，属重操作，不该在没告知的前提下
        静默跳过，也不该拿「没有证据」冒充「证据表明没问题」。

    参数：
        args: 含 `no_ingest`。
        src_root: 源目录（用于判能否实测）。

    返回：
        `(IngestProbe 或 None, 未测原因 或 None)`。

    异常：
        `sqlite3.Error`: 灌库失败时抛出，由入口翻成退出码 2。

    副作用：
        未跳过时建临时库、连灌两遍、量体积，跑完删临时库。
    """
    if getattr(args, "no_ingest", False):
        return None, "给了 --no-ingest，跳过灌库实测"
    if not k1_ingest.source_is_default(src_root):
        return None, (
            "store.ingest_all 只读缺省源目录、不支持按 --src 换源，"
            "对当前 --src 无法实测"
        )
    return k1_ingest.probe_ingest(), None


def _render_lines(results: list[checks.K1Result]) -> list[str]:
    """把八条判据装配成逐行人读文本。

    功能：
        一行一条，格式 `[k1] K1-<n> <name>: <STATE> — <message>`；末行固定
        `SUMMARY k1_pass=N fail=N warn=N`。降级 U+2212 见 `_console_safe`。

    参数：
        results: 八条判据结果。

    返回：
        文本行列表。

    异常：无。
    副作用：无（纯函数）。
    """
    lines = [
        _console_safe(f"[k1] {item.label} {item.name}: {item.state} — {item.message}")
        for item in results
    ]
    summary = _state_summary(results)
    lines.append(
        f"SUMMARY k1_pass={summary['pass']} fail={summary['fail']} warn={summary['warn']}"
    )
    return lines


def _state_summary(results: list[checks.K1Result]) -> dict[str, int]:
    """统计三态各有多少条。

    功能：
        `SUMMARY` 行与 `--json` 的 `summary` 都要这组数，只算一次避免两处各数
        一遍。

    参数：
        results: 八条判据结果。

    返回：
        `{"pass": n, "fail": n, "warn": n, "total": n}`。

    异常：无。
    副作用：无（纯函数）。
    """
    return {
        "pass": sum(1 for item in results if item.state == checks.STATE_PASS),
        "fail": sum(1 for item in results if item.state == checks.STATE_FAIL),
        "warn": sum(1 for item in results if item.state == checks.STATE_WARN),
        "total": len(results),
    }


def _payload(results: list[checks.K1Result]) -> dict[str, Any]:
    """组装 `--json` 载荷与退出码。

    功能：
        字段：`ok` / `exit_code` / `summary` / `checks[]`。`checks[]` 元素固定四键
        `{label, name, state, message, detail}`——`state` 是三态原文，不折算成
        布尔：WARN 与 FAIL 都是「不 pass」，折算成布尔就把两者混成一种了。

    参数：
        results: 八条判据结果。

    返回：
        可直接 `json.dumps` 的字典，含 `exit_code`。

    异常：无。
    副作用：无（纯函数）。
    """
    has_fail = any(item.failed for item in results)
    payload: dict[str, Any] = {
        "ok": not has_fail,
        "exit_code": 2 if has_fail else 0,
        "summary": _state_summary(results),
        "checks": [
            {
                "label": item.label,
                "name": item.name,
                "state": item.state,
                "message": item.message,
                "detail": item.detail,
            }
            for item in results
        ],
    }
    if has_fail:
        failed = [item.label for item in results if item.failed]
        payload["code"] = "gate_failure"
        payload["message"] = "以下判据 FAIL：" + "、".join(failed)
    return payload


def _print_result(
    args: argparse.Namespace, lines: list[str], payload: dict[str, Any]
) -> None:
    """按 `--json` 与否写出结果。

    功能：
        `--json` 时标准输出只有一行 JSON，人读行一律改写标准错误（附录 D.1）；
        否则人读行走标准输出。

    参数：
        args: 含 `json_output`。
        lines: 人读输出行。
        payload: `--json` 载荷。

    返回：无。
    异常：无。
    副作用：向标准输出/标准错误写文本。
    """
    if getattr(args, "json_output", False):
        for line in lines:
            print(_console_safe(line), file=sys.stderr)
        print(_console_safe(json.dumps(payload, ensure_ascii=False)))
        return
    for line in lines:
        print(line)

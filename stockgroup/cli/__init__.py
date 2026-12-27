"""命令行入口：作为包对外只暴露 `main` 与解析器装配件。

功能：
    原 `stockgroup/cli.py` 单文件 701 行超出单文件 600 行上限，按开发经理
    2026-12-06 裁定拆成包，**纯搬移、不改逻辑、不改措辞**：

    - `parser.py`：子命令与选项注册（`build_parser`、`SUBCOMMAND_PURPOSE`、
      `_ArgumentParser`、`_add_common_options`）
    - `schema.py`：日期归一化与库结构校验（`parse_date`、`_display_path`、
      `_expected_table_columns`、`_verify_schema`、`_current_schema_version`）
    - `commands.py`：11 个 `cmd_*` 处理函数
    - 本文件：`main()`（参数解析 → 分发 → 异常翻退出码）与对外导出

    命令行调用方式完全不变：`python -m stockgroup <子命令> ...`；
    `from stockgroup.cli import main` 与 `from stockgroup.cli import parse_date`
    两条现存导入继续可用（`tests/unit/test_cli_dates.py:19` 用的是后者）。

参数：
    见各子命令的 `--help`；全局 `--db <path>` 覆盖库路径、`--json` 请求
    机器可读输出（本批仅解析并透传，尚未有命令使用）。

返回：
    `main()` 返回进程退出码，由 `__main__.py` 交给 `sys.exit()`。

异常：
    `UsageError` → 退出码 1；`MigrationError` / `GateFailure` → 2；
    `DataMissingError` → 3。以上都在 `main()` 内转成退出码，不向外抛。

副作用：
    写 `data/stockgroup.db`（或 `--db` 指定路径）及其 `-wal`/`-shm` 旁文件；
    向标准输出打印一行结果，向标准错误打印错误摘要。

依据：`contracts/cli-contracts.md` 第 0 节 `init`、第 0b 节 `account init`、
      第 8~17 行退出码表；`quickstart.md:30-53`。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from stockgroup.cli.parser import build_parser
from stockgroup.cli.schema import parse_date
from stockgroup.data import db
from stockgroup.errors import DataMissingError, GateFailure, UsageError

__all__ = ["build_parser", "main", "parse_date"]


def _harden_stdio() -> None:
    """让标准输出/标准错误遇到本机编码不了的字符时降级而不是崩溃。

    功能：
        本机 Windows 控制台 `sys.stdout.encoding == 'gbk'`，写不出 U+2212 这类
        字符时 Python 直接抛 `UnicodeEncodeError`，命令崩溃且退出码落到 1。
        这里把两个流改成 `errors="replace"`：编码不了的字符变成替换符，
        命令继续跑完。**不改 encoding**——控制台仍是 GBK，中文正常显示。

        这是缺陷单 `缺陷单_20261212_bench编码.md` §四 R2 的治本条；
        `bench` 自己的 U+2212 另在 `bench._render_lines` 出口降级为 ASCII，
        两者分工：这里防「将来别的字符再崩」，那里保证 GBK/UTF-8 输出同字节。

    参数：无。

    返回：无。

    异常：无。`reconfigure` 在个别被替换过的流（如 pytest 的捕获对象）上
        不支持时抛 `AttributeError`/`ValueError`，此处按「该流已不是文本流」处理、
        静默跳过——不能因为加固失败反而让命令挂掉。

    副作用：改写 `sys.stdout` 与 `sys.stderr` 的错误处理策略。
    """
    for stream in (sys.stdout, sys.stderr):
        # 只处理真正的文本流；被替换掉的捕获对象没有 reconfigure，跳过即可
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):
            # 已关闭或不可重配的流不阻断命令，继续用原策略
            continue


def _emit_failure_json(code: str, message: str, exit_code: int) -> int:
    """按契约附录 D.2 的失败形态打一行四字段 JSON，并返回退出码。

    功能：
        四字段固定为 `ok` / `code` / `message` / `exit_code`，键序也按契约给的
        顺序写，`exit_code` 与进程退出码逐字相等（D.3「同一条信息不许只放在
        一个地方」）。只打一行、不带缩进，便于调用方按行解析。

    参数：
        code: 失败码，取值须在附录 D.2 的封闭集合内
            （`usage_error` / `gate_failure` / `data_missing` / `internal_error` 等）。
        message: 给人看的失败原文，中文照抄，不做英文改写。
        exit_code: 与本次进程退出码相等的整数。

    返回：`exit_code` 原值，便于调用方 `return _emit_failure_json(...)`。

    异常：无。

    副作用：向标准输出写一行。
    """
    payload: dict[str, object] = {
        "ok": False,
        "code": code,
        "message": message,
        "exit_code": exit_code,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return exit_code


def _report_known_failure(
    namespace: object, code: str, prefix: str, err: Exception, exit_code: int
) -> int:
    """把 handler 内抛出的已知业务异常按模式报出并返回退出码。

    功能：
        两条出口，取决于调用方是否要机器可读结果（契约附录 D.3「只要带了
        `--json`，任何退出路径都要输出失败形态 JSON」）：

        - `--json` 模式：标准输出打一行四字段 JSON
          `{"ok": false, "code": ..., "message": ..., "exit_code": ...}`
          （走 `_emit_failure_json`，键序固定，`exit_code` 与进程退出码相等）；
          **标准错误不打任何东西**。
        - 文本模式：标准错误打一行 `<前缀>：<原文>`，标准输出保持 0 字节，
          与补齐前逐字节一致。

        `message` 两种模式同源，都是 `f"{prefix}：{err}"`：文本模式本来就带前缀，
        JSON 模式沿用同一句，人读与机器读对得上（既有 `IntegrityError` 一支
        也是带 `门禁失败：` 前缀，口径一致）。

    参数：
        namespace: 解析结果，用来读 `json_output`（没有该属性时按文本模式）。
        code: 契约附录 D.2 封闭集合里的失败码。
        prefix: 中文前缀，如 `门禁失败`、`数据缺失`。
        err: 原始异常。
        exit_code: 与 `code` 配对的退出码，原样作为返回值。

    返回：`exit_code` 原值。

    异常：无。

    副作用：向标准输出（json）或标准错误（文本）写一行。
    """
    message = f"{prefix}：{err}"
    if getattr(namespace, "json_output", False):
        return _emit_failure_json(code, message, exit_code)
    print(message, file=sys.stderr)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    """程序入口：解析参数、分发子命令、把异常翻成退出码。

    功能：
        把六类异常各自映射到契约里的退出码，任何一条路径都不静默吞掉：
        `UsageError` → 1、`MigrationError` / `GateFailure` → 2、
        `DataMissingError` → 3；`sqlite3.IntegrityError` 也走 2。
        未实现子命令暂时退 1 并打印「尚未实现」，便于在流水线里区分
        「还没写」与「写错」。

        `sqlite3.IntegrityError` 单列一支是有来历的：它不继承 `GateFailure`，
        补齐前 CHECK / FK / NOT NULL 违反会连 traceback 一起打到 stderr 且退 1，
        而契约（`cli-contracts.md:224`）要求退 2。补这一支是把散在 stderr 的
        崩溃收敛成契约定义的「门禁失败」。

        入口先调 `_harden_stdio()`，保证本机 GBK 控制台不会因为某个字符编不出来
        而让整条命令崩掉（缺陷单 `缺陷单_20261212_bench编码.md` §四 R2）。

    参数：
        argv: 命令行参数列表（不含程序名）；None 时取 `sys.argv[1:]`。

    返回：
        进程退出码，取值 0/1/2/3。

    异常：
        无。所有项目异常都在此转成退出码；`sqlite3.IntegrityError` 同样在内部消化。
        **不加 `except Exception` 总兜底**——那会把程序自身的缺陷也变成退出码，
        与契约的四档语义冲突（Q-34 待拍板，未拍板前不做）。

    副作用：
        向标准输出/标准错误写文本；加固两个标准流的编码错误策略。
    """
    _harden_stdio()
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    parsed = _parse_or_exit(parser, arguments)
    if isinstance(parsed, int):
        return parsed

    handler = getattr(parsed, "handler", None)
    if handler is None:
        # 没有子命令（含只给了 `account` 没给子子命令）：打印用法，按用法错误处理
        parser.print_help()
        return 1

    return _dispatch(handler, parsed)


def _parse_or_exit(
    parser: argparse.ArgumentParser, arguments: list[str]
) -> argparse.Namespace | int:
    """解析参数；解析失败时直接给出退出码。

    功能：
        把「解析期」的两种失败收进一处，让 `main()` 只留分发逻辑：

        - `UsageError`：打 `用法错误：…` 到标准错误，退 1；
        - `SystemExit`：`--help` / `--version` 走这条路，argparse 内部已打印，
          按其 `code` 原样退出（`--help` 是 0）。

        **`--json` 预扫**（契约 `cli-contracts.md` 附录 D.3 末条，「这条不许省」）：
        `--json` 是**子命令级**选项，参数错时 argparse 在解析阶段就失败、走不到
        handler，原先这种情形 stdout 恒 `0 B`，调用方拿不到任何机器可读结果。
        故在 `parse_args` 之前先扫一遍 `arguments` 里有没有 `--json`：有则把解析期
        失败也转成四字段 JSON（`code="usage_error"`、退 1），补齐「参数错时也出 JSON」。

        `--help` 取舍：**`--json --help` 照常打帮助、退 0**，不改成 JSON。
        理由是 `SystemExit(0)` 属于「正常结束」而非失败，而 D.3 的
        「`ok: true` ⟺ 退出码 `0`」要求成功形态才是 JSON；把帮助文本换成 JSON
        会让 `--help` 这个最常见的自描述入口失去可读性，且契约未要求。
        证据见回执 V-1 附列（`--json --help` 实测退 0、stdout 为原帮助文本）。

    参数：
        parser: 已装配好的解析器。
        arguments: 去掉程序名后的参数列表。

    返回：
        解析成功给 `Namespace`；失败给整数退出码（调用方用 `isinstance(..., int)`
        判断——`Namespace` 不是 `int` 的子类，两者不会混淆）。

    异常：无。

    副作用：失败时向标准错误写文本（或由 argparse 写帮助）。
    """
    # 预扫：只认精确的 `--json`（store_true 选项，不带取值，故无 `--json=x` 形态）
    json_requested = "--json" in arguments
    try:
        return parser.parse_args(arguments)
    except UsageError as err:
        message = f"用法错误：{err}"
        if json_requested:
            return _emit_failure_json("usage_error", message, 1)
        print(message, file=sys.stderr)
        return 1
    except SystemExit as exc:  # --help 走这条路，argparse 内部已打印用法
        code = int(exc.code or 0)
        # 非 0 才当失败；`--help` 的 0 保持原样，帮助文本不进 JSON
        if json_requested and code != 0:
            return _emit_failure_json("usage_error", "参数解析失败，详见标准错误", code)
        return code


def _dispatch(handler: object, namespace: argparse.Namespace) -> int:
    """调用子命令处理函数；`--json` 时把未预期异常兜成 `internal_error` / 退 4。

    功能：
        分两条路走，差别只在「未预期异常怎么办」：

        - **文本模式**：原样冒泡，`main()` 不加任何总兜底——沿用补齐前的行为，
          程序自身缺陷照样打 traceback 退 1（契约附录 B 末条：文本模式**不新增 `4`**，
          要不要加属 Q-34，用户尚未拍板，故不动）。
        - **`--json` 模式**：兜住任何未预期异常，打一行四字段
          `{"ok": false, "code": "internal_error", "message": "<异常类型: 消息>",
          "exit_code": 4}` 并退 4（附录 D.2 把 `internal_error` 定义为兜底码，
          与 `2`「数据在但不对」区分开，避免调用方把它当可重试的数据错误反复重跑）。

        **为什么 `4` 只出现在 json 分支**：`4` 是新增码，只由 `--json` 的兜底分支
        使用；文本模式加 `4` 会改掉已有的 4 条退出码断言，属新增行为、须先拍板。

        **项目异常优先**：`sqlite3.IntegrityError` 等五类既有映射在
        `_dispatch_known` 里，先于这里的兜底命中，故 `IntegrityError` 仍是 `2`，
        不会被兜成 `4`。

    参数：
        handler: 子命令处理函数（可调用对象）。
        namespace: 解析结果（用 `json_output` 决定走哪条路）。

    返回：进程退出码 0/1/2/3，`--json` 下未预期异常时还有 4。

    异常：无。文本模式下的未预期异常由调用方 `main()` 原样冒泡。

    副作用：失败时向标准输出（json）或标准错误（文本）写一行。
    """
    if getattr(namespace, "json_output", False):
        try:
            return _dispatch_known(handler, namespace)
        except Exception as err:  # noqa: BLE001 - 仅 json 分支兜未知异常，契约 D.3 要求映射为 4
            return _emit_failure_json(
                "internal_error", f"{type(err).__name__}: {err}", 4
            )
    return _dispatch_known(handler, namespace)


def _dispatch_known(handler: object, namespace: argparse.Namespace) -> int:
    """调用子命令处理函数，把已定义的六类异常翻成契约退出码。

    功能：
        六类异常各一支，顺序有意义：`sqlite3.IntegrityError` 必须排在
        `GateFailure` 之后而不是包成它（映射点就在这一层，契约 `cli-contracts.md:224`）。
        这里**不**兜 `Exception`——未预期异常留给 `_dispatch` 在 `--json` 下处理，
        文本模式则原样冒泡。

        `--json` 模式下六类已知异常一律经 `_report_known_failure` 打四字段失败
        JSON（`usage_error`→1 / `migration_error`→2 / `gate_failure`→2 /
        `data_missing`→3 / `not_implemented`→1），标准错误留空；文本模式仍只
        往标准错误打中文原文，标准输出 0 字节（契约附录 D.3、D.8 返工项 R-1）。

    参数：
        handler: 子命令处理函数（可调用对象）。
        namespace: 解析结果。

    返回：进程退出码 0/1/2/3。

    异常：未预期异常原样抛出（由 `_dispatch` 按模式处置）。

    副作用：失败时向标准输出（json）或标准错误（文本）写一行。
    """
    try:
        return int(handler(namespace))  # type: ignore[operator]
    except UsageError as err:
        return _report_known_failure(namespace, "usage_error", "用法错误", err, 1)
    except db.MigrationError as err:
        return _report_known_failure(namespace, "migration_error", "迁移失败", err, 2)
    except GateFailure as err:
        return _report_known_failure(namespace, "gate_failure", "门禁失败", err, 2)
    except sqlite3.IntegrityError as err:
        # CHECK / FK / NOT NULL 违反：数据在但不对，按契约走门禁失败（退 2）
        return _report_known_failure(namespace, "gate_failure", "门禁失败", err, 2)
    except DataMissingError as err:
        return _report_known_failure(namespace, "data_missing", "数据缺失", err, 3)
    except NotImplementedError as err:
        return _report_known_failure(namespace, "not_implemented", "尚未实现", err, 1)

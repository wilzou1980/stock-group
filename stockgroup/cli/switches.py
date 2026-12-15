"""`switches` 子命令：模块开关状态的只读出口（契约 cli-contracts.md 命令 14）。

功能：
    把 `config.switch_report()` 的一次读取结果渲染成契约 §14.2 的九行固定文本，
    或 §14.3 的一行 JSON。只读状态出口，不接受任何写开关的参数，
    不修改 `switches.json`、库文件或任何数据文件。

参数：
    命令行：`python -m stockgroup switches [--json]`。

返回：
    `run_switches()` 返回进程退出码：0 正常、1 参数错误（由解析层处理）、
    2 配置非法（`ContractError`）。

异常：
    无（`ContractError` 在内部转成退出码 2 与对应输出）。

副作用：
    只读项目根 `switches.json`。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §14.1~§14.8；
      `docs/决策/ADR_20261210_模块开关G-03.md` §三、§五。
"""

from __future__ import annotations

import argparse
import json
import sys

from stockgroup import config
from stockgroup.errors import ContractError

# 九行文本第四列的序号与中文名称，顺序与 config.SWITCH_MODULES 一致（契约 §14.2）
SWITCH_LABELS: dict[str, str] = {
    "ingest": "序1 采集入库",
    "collect": "序2 真采集",
    "hub": "序3 派生层",
    "gate": "序4 门禁",
    "screen": "序5 选股",
    "trader": "序6 交易员",
    "ledger": "序7 记账",
    "report": "序8 报告",
    "run": "序9 编排",
}

# 九行文本各列的对齐宽度（展示用，下游 grep 只解析前三列，契约 §14.7）
_SWITCH_COL1_WIDTH: int = 8
_SWITCH_COL2_WIDTH: int = 8
_SWITCH_COL3_WIDTH: int = 10


def render_text(report: dict[str, object]) -> str:
    """把 `switch_report()` 结果渲染成契约 §14.2 的九行文本。

    功能：
        按 `config.SWITCH_MODULES` 的固定顺序输出九行，列 1 模块名、列 2 生效来源、
        列 3 开关性质、列 4 为 `# 序N 中文名` 展示注释；`default_missing` 为真时
        在末尾追加一行说明（契约 §14.5）。

    参数：
        report: `config.switch_report()` 的返回值。

    返回：
        行尾换行的一整段文本（9 行，`default_missing` 时 10 行）。

    异常：
        无。

    副作用：无。
    """
    switches = report["switches"]
    assert isinstance(switches, dict)  # 由 switch_report 保证结构
    lines: list[str] = []
    for module in config.SWITCH_MODULES:
        item = switches[module]
        assert isinstance(item, dict)
        source = str(item["source"])
        kind = str(item["kind"])
        label = SWITCH_LABELS[module]
        lines.append(
            f"{module:<{_SWITCH_COL1_WIDTH}} {source:<{_SWITCH_COL2_WIDTH}} "
            f"{kind:<{_SWITCH_COL3_WIDTH}} # {label}"
        )
    if report.get("default_missing"):
        lines.append("# default 缺省：按 program 兜底（契约 §14.5）")
    return "\n".join(lines) + "\n"


def run_switches(args: argparse.Namespace) -> int:
    """执行 `switches` 子命令：读一次状态并打印文本或 JSON。

    功能：
        文本模式打印九行固定文本并退 0；`--json` 模式打印一行 §14.3 形态 JSON
        并退 0（必须与文本来自同一次 `switch_report()` 读取）。
        配置非法（`ContractError`）时：文本模式原样抛出由上层的门禁失败分支
        打印并退 2；`--json` 模式输出附录 D.2 四字段失败 JSON 并退 2。

    参数：
        args: 解析结果，含 `json_output`。

    返回：
        进程退出码：0 正常、2 配置非法。

    异常：
        无（`ContractError` 已捕获；文本模式也在此转为退出码 2）。

    副作用：向标准输出或标准错误写文本。
    """
    json_requested = bool(getattr(args, "json_output", False))
    try:
        report = config.switch_report()
    except ContractError as err:
        message = f"门禁失败：{err}"
        if json_requested:
            payload: dict[str, object] = {
                "ok": False,
                "code": "gate_failure",
                "message": message,
                "exit_code": 2,
            }
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 2
    if json_requested:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    sys.stdout.write(render_text(report))
    return 0

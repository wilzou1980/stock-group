"""W301 前端行为测试：run-panel.js 的关闭确认、两步进度与回滚提示。

功能：在无浏览器环境下用 node 加载真实的 `stockgroup/ui/static/run-panel.js`，
      以最小 DOM/fetch 桩驱动脚本事件，校验需求单 §三 A-03 / A-04 的行为：
      ① 启动请求未返回（busy/pending）时按 Esc 会弹确认，不静默关弹窗；
      ② 确认终止但服务端回未启动 → 提示「还没有开始更新，无需回滚」并关闭弹窗；
      ③ 已有子进程在跑时确认终止 → 走 /api/run/abort，回滚成功提示「已回滚」；
      ④ 弹窗第二根进度条读 stages[].progress.done/total，旧进度文件缺该字段时
         显示 0 / 1 且不崩；⑤ 关闭确认文案与按钮语义仍一致。
参数：无（场景由夹具脚本 `tests/unit/_js_harness_run_panel.js` 的 argv 选择）。
返回：无（pytest 收集）。
异常：node 不可用、脚本语法错误、任一行为不符即 FAILED，并给出实际 JSON。
副作用：只读 JS 源文件与运行 node 子进程；不写 data/、不连真库、不发起网络。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUN_JS = ROOT / "stockgroup" / "ui" / "static" / "run-panel.js"
HARNESS = Path(__file__).resolve().parent / "_js_harness_run_panel.js"


def _node() -> str:
    """找到可用的 node 可执行文件。

    功能：优先 `shutil.which("node")`，找不到时回退到本机已知安装路径。
    参数：无。
    返回：node 绝对路径字符串。
    异常：node 不存在时 pytest.skip（不把环境缺失算成代码失败）。
    副作用：无。
    """
    found = shutil.which("node")
    if found:
        return found
    known = Path("D:/Program Files/nodejs/node.exe")
    if known.is_file():
        return str(known)
    pytest.skip("本机找不到 node，无法驱动 run-panel.js 行为测试")


def _run(scenario: str) -> dict[str, Any]:
    """跑一个夹具场景并解析 JSON 输出。

    功能：以子进程运行 node 夹具，环境变量传入 run-panel.js 路径。
    参数：
        scenario: 夹具场景名（A/B1/B2/B3/C/D）。
    返回：夹具打印的 JSON 字典。
    异常：node 退出码非 0 或输出不是 JSON 时 AssertionError（带 stderr）。
    副作用：启动一次 node 子进程，仅读取 JS 文件。
    """
    env = dict(os.environ)
    env["RUN_PANEL_JS"] = str(RUN_JS)
    proc = subprocess.run(
        [_node(), str(HARNESS), scenario],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, (
        f"node 夹具场景 {scenario} 退出码 {proc.returncode}：\n{proc.stderr}"
    )
    return json.loads(proc.stdout)


def test_close_while_pending_prompts_and_not_started_reports_no_rollback() -> None:
    """A-04：/api/run 未返回时按 Esc 必弹确认；确认终止且未启动 → 如实提示并收弹窗。"""
    out = _run("A")
    assert out["confirmShownWhileBusy"] is True, (
        "busy/pending 时按 Esc 必须弹出关闭确认条，不允许静默关掉弹窗"
    )
    assert out["afterStay"] == {"confirmHidden": True, "dialogOpen": True}, (
        "点「继续运行」后确认条应收起、弹窗保持打开、更新继续"
    )
    assert out["labelWhilePending"] == "正在终止…", "请求尚未返回时确认终止应进入「正在终止…」"
    notice = out["noticeAfterNotStarted"]
    assert notice["title"] == "还没有开始更新，无需回滚", (
        f"未启动时须如实提示「还没有开始更新，无需回滚」，实际 {notice['title']!r}"
    )
    assert notice["noticeHidden"] is False, "该提示必须可见，不能静默"
    assert notice["closedCount"] == 0, "提示需先展示，不能立刻关弹窗"
    assert out["afterNoticeTimer"]["dialogOpen"] is False, (
        "提示展示后应自动关闭弹窗（定时器触发后 dialog 应关闭）"
    )
    assert out["afterNoticeTimer"]["closedCount"] == 1


def test_abort_confirmed_while_pending_then_started_rolls_back() -> None:
    """A-04：请求未返回时确认终止，若 /api/run 回 started=true → 立刻 abort 并提示已回滚。"""
    out = _run("D")
    assert out["abortCalled"] is True, "服务端确认已启动后必须立刻调用 /api/run/abort"
    assert out["noticeTitle"] == "已回滚", f"应提示「已回滚」，实际 {out['noticeTitle']!r}"
    assert out["stateLabel"] == "已终止"


def test_step_progress_reads_done_total_and_old_file_falls_back_to_0_1() -> None:
    """A-03：第二根进度条读 stages[].progress.done/total；缺字段按 0 / 1 且不崩。"""
    new_shape = _run("B1")
    assert new_shape["name"] == "采集行情", "当前步骤名应取 RUNNING 阶段的中文标签"
    assert new_shape["count"] == "已完成 3 / 10", f"应显示真实计数，实际 {new_shape['count']!r}"
    assert new_shape["pct"] == "30%", f"步骤内百分比应为 30%，实际 {new_shape['pct']!r}"
    assert new_shape["barAttrs"]["aria-valuenow"] == "3"
    assert new_shape["barAttrs"]["aria-valuemax"] == "10"
    assert new_shape["barAttrs"]["aria-valuetext"] == "已完成 3 / 10"
    assert new_shape["fillWidth"] == "30%"
    assert new_shape["overallText"] == "第 2 / 8 阶段", "总体进度仍按阶段数计算"
    assert new_shape["overallPct"] == "25%"

    old_shape = _run("B2")
    assert old_shape["name"] == "选股", "旧进度文件仍能取到当前步骤名"
    assert old_shape["count"] == "已完成 0 / 1", "缺 progress 字段必须按 0 / 1 如实显示"
    assert old_shape["pct"] == "0%"
    assert old_shape["barAttrs"]["aria-valuenow"] == "0"
    assert old_shape["barAttrs"]["aria-valuemax"] == "1"

    not_started = _run("B3")
    assert not_started["count"] == "已完成 0 / 1"
    assert not_started["name"] == "准备快照"
    assert not_started["overallText"] == "第 0 / 8 阶段"
    assert not_started["overallPct"] == "0%"


def test_abort_409_reports_no_rollback_instead_of_pretending_running() -> None:
    """A-04：abort 返回 409「没有启动中的复盘」→ 提示无需回滚并收弹窗，不假装还在跑。"""
    out = _run("C")
    assert out["runningLabel"] == "进行中", "初始应处于运行中状态"
    after = out["after409"]
    assert after["noticeTitle"] == "还没有开始更新，无需回滚", (
        f"409 时须回「还没有开始更新，无需回滚」，实际 {after['noticeTitle']!r}"
    )
    assert after["noticeHidden"] is False, "提示必须可见"
    assert after["stateLabel"] == "未运行", "收到 409 后状态文案应回「未运行」，不得仍显示进行中"
    assert after["errorHidden"] is True, "这不是失败态，不应弹错误区"
    # W168 P3：409 后步骤列表立即清掉「进行中」残留，不等 1600ms 自动关弹窗
    assert "进行中" not in "".join(row["text"] for row in after["rows"]), (
        f"409 后步骤列表不得残留进行中，实际 {after['rows']!r}"
    )
    assert "待开始" in "".join(row["text"] for row in after["rows"]), (
        "409 后步骤列表应回初始待开始态"
    )
    assert after["abortBtnHidden"] is True, "409 后终止按钮应隐藏"
    assert after["progressWrapHidden"] is True, "409 后总进度条应收起"
    assert after["stepProgressWrapHidden"] is True, "409 后步骤进度条应收起"
    assert out["afterTimer"]["dialogOpen"] is False, "提示展示后应关闭弹窗"
    assert out["afterTimer"]["closedCount"] == 1


def test_abort_409_subprocess_already_exited_uses_accurate_copy() -> None:
    """W168 P2：第二种 409（子进程已自行结束，带 exit_code）不得套用「还没有开始更新」。"""
    out = _run("E")
    assert out["runningLabel"] == "进行中", "初始应处于运行中状态"
    after = out["after409"]
    assert after["noticeTitle"] == "子进程已自行结束（退出码 3），本次未做任何回滚", (
        f"应按服务端含义显示退出码与未回滚，实际 {after['noticeTitle']!r}"
    )
    assert "还没有开始更新" not in after["noticeTitle"], (
        "子进程已自行结束不是「未开始」，文案不得混用"
    )
    assert after["stateLabel"] == "未运行", "收到 409 后状态文案应回「未运行」"
    assert after["errorHidden"] is True, "这不是失败态，不应弹错误区"
    assert after["noticeHidden"] is False, "提示必须可见"
    assert "进行中" not in "".join(row["text"] for row in after["rows"]), (
        f"409 后步骤列表不得残留进行中，实际 {after['rows']!r}"
    )
    assert after["abortBtnHidden"] is True, "409 后终止按钮应隐藏"
    assert out["afterTimer"]["dialogOpen"] is False, "提示展示后应关闭弹窗"
    assert out["afterTimer"]["closedCount"] == 1


def test_run_panel_js_syntax_is_valid() -> None:
    """脚本本身必须能被 node --check 解析（提前兜住语法错）。"""
    proc = subprocess.run(
        [_node(), "--check", str(RUN_JS)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, f"run-panel.js 语法错误：\n{proc.stderr}"

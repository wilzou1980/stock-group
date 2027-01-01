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
        check=False,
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
    assert out["labelWhilePending"] == "正在终止…", (
        "请求尚未返回时确认终止应进入「正在终止…」"
    )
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
    assert out["noticeTitle"] == "已回滚", (
        f"应提示「已回滚」，实际 {out['noticeTitle']!r}"
    )
    assert out["stateLabel"] == "已终止"


def test_step_progress_reads_done_total_and_old_file_falls_back_to_0_1() -> None:
    """A-03：第二根进度条读 stages[].progress.done/total；缺字段按 0 / 1 且不崩。"""
    new_shape = _run("B1")
    assert new_shape["name"] == "采集行情", "当前步骤名应取 RUNNING 阶段的中文标签"
    assert new_shape["count"] == "已完成 3 / 10", (
        f"应显示真实计数，实际 {new_shape['count']!r}"
    )
    assert new_shape["pct"] == "30%", f"步骤内百分比应为 30%，实际 {new_shape['pct']!r}"
    assert new_shape["barAttrs"]["aria-valuenow"] == "3"
    assert new_shape["barAttrs"]["aria-valuemax"] == "10"
    assert new_shape["barAttrs"]["aria-valuetext"] == "已完成 3 / 10"
    assert new_shape["fillWidth"] == "30%"
    assert new_shape["overallText"] == "第 2 / 9 阶段", (
        "总体进度仍按阶段数计算（9 阶段：准备快照 + 8 个流水线阶段）"
    )
    assert new_shape["overallPct"] == "22%"

    old_shape = _run("B2")
    assert old_shape["name"] == "选股", "旧进度文件仍能取到当前步骤名"
    assert old_shape["count"] == "已完成 0 / 1", "缺 progress 字段必须按 0 / 1 如实显示"
    assert old_shape["pct"] == "0%"
    assert old_shape["barAttrs"]["aria-valuenow"] == "0"
    assert old_shape["barAttrs"]["aria-valuemax"] == "1"

    not_started = _run("B3")
    assert not_started["count"] == "已完成 0 / 1"
    assert not_started["name"] == "准备快照"
    assert not_started["overallText"] == "第 0 / 9 阶段"
    assert not_started["overallPct"] == "0%"


def test_derived_layer_stage_name_and_progress_are_recognized() -> None:
    """W279 T-21 / W283：9 阶段口径下「派生层生产」RUNNING 时步名与总进度按设计 §七 折算。"""
    out = _run("B4")
    assert out["name"] == "派生层生产", (
        f"RUNNING 阶段是派生层生产，步名应取其 label，实际 {out['name']!r}"
    )
    assert out["overallText"] == "第 3 / 9 阶段", (
        f"准备快照+采集行情已完成+派生层生产进行中=3，实际 {out['overallText']!r}"
    )
    assert out["overallPct"] == "33%", f"3/9=33%，实际 {out['overallPct']!r}"
    assert out["count"] == "已完成 0 / 1", (
        f"旧进度无 progress 字段按 0 / 1 如实显示，实际 {out['count']!r}"
    )


def test_abort_409_reports_no_rollback_instead_of_pretending_running() -> None:
    """A-04：abort 返回 409「没有启动中的复盘」→ 提示无需回滚并收弹窗，不假装还在跑。"""
    out = _run("C")
    assert out["runningLabel"] == "进行中", "初始应处于运行中状态"
    after = out["after409"]
    assert after["noticeTitle"] == "还没有开始更新，无需回滚", (
        f"409 时须回「还没有开始更新，无需回滚」，实际 {after['noticeTitle']!r}"
    )
    assert after["noticeHidden"] is False, "提示必须可见"
    assert after["stateLabel"] == "未运行", (
        "收到 409 后状态文案应回「未运行」，不得仍显示进行中"
    )
    assert after["errorHidden"] is True, "这不是失败态，不应弹错误区"
    # W184：阶段明细行已不再渲染（DOM 里也不建行），409 后 naturally 没有残留
    assert after["rows"] == [], (
        f"W184 口径下弹窗不再渲染阶段明细行，409 后应为空，实际 {after['rows']!r}"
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
    assert after["rows"] == [], (
        f"W184 口径下弹窗不再渲染阶段明细行，409 后应为空，实际 {after['rows']!r}"
    )
    assert after["abortBtnHidden"] is True, "409 后终止按钮应隐藏"
    assert out["afterTimer"]["dialogOpen"] is False, "提示展示后应关闭弹窗"
    assert out["afterTimer"]["closedCount"] == 1


def test_run_panel_js_syntax_is_valid() -> None:
    """脚本本身必须能被 node --check 解析（提前兜住语法错）。"""
    proc = subprocess.run(
        [_node(), "--check", str(RUN_JS)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, f"run-panel.js 语法错误：\n{proc.stderr}"


def test_w184_updated_day_prompts_and_closes_only_on_confirm() -> None:
    """W184：点更新 → 检查态（无进度条/无阶段行）→ 已更新提示 + 确认按钮，点确认才关。"""
    out = _run("F")
    checking = out["checking"]
    assert checking["dialogOpen"] is True, "点击首页按钮后弹窗应立即打开"
    assert checking["checkingHidden"] is False, "首先进入检查态（转圈 + 一句检查提示）"
    assert checking["progressWrapHidden"] is True, "检查态不显示总体进度条"
    assert checking["stepProgressWrapHidden"] is True, "检查态不显示步骤进度条"
    assert checking["runDoneHidden"] is True, "检查态不显示已更新提示"
    assert checking["confirmHidden"] is True, "检查态不显示确认按钮"
    assert checking["launchInDlgHidden"] is True, "检查态不显示底部「开始更新」按钮"
    assert checking["abortBtnHidden"] is True, "检查态不显示终止按钮"
    assert checking["rows"] == [], "检查态不得渲染任何阶段明细行"

    done = out["completed"]
    assert done["dialogOpen"] is True, "已更新态不自动关弹窗"
    assert done["runDoneHidden"] is False, "已更新态须显示一行提示"
    assert done["doneText"] == "已更新到当前最新", (
        f"W319：已更新文案须逐字为「已更新到当前最新」，实际 {done['doneText']!r}"
    )
    assert done["confirmHidden"] is False, "已更新态须显示「确认」按钮"
    assert done["checkingHidden"] is True, "已更新态收起检查态"
    assert done["progressWrapHidden"] is True, "已更新态不得显示进度条"
    assert done["stepProgressWrapHidden"] is True, "已更新态不得显示步骤进度条"
    assert done["rows"] == [], "已更新态不得渲染阶段明细行"
    assert done["launchInDlgHidden"] is True, "已更新态不显示底部「开始更新」"
    assert done["abortBtnHidden"] is True, "已更新态不显示终止按钮"
    assert done["headHidden"] is True, "W319：完成态标题栏整块不可见"
    assert done["footHidden"] is True, "W319：完成态底部按钮整块不可见"
    assert done["noticeHidden"] is True, "W319：完成态不显示 #runNotice"
    assert done["errorHidden"] is True, "W319：完成态不显示 #runError"
    assert done["closeConfirmHidden"] is True, "W319：完成态不显示二次确认块"
    assert done["closedCount"] == 0, "已更新态弹出提示后不得自动关闭"
    assert done["reloadCount"] == 0, "已更新态不得触发整页刷新"

    after = out["afterConfirm"]
    assert after["dialogOpen"] is False, "点「确认」后应关闭弹窗"
    assert after["closedCount"] == 1, "点「确认」应只关闭一次"
    assert after["reloadCount"] == 0, "点确认关闭后不应自动刷新整页（页面数字保持）"

    reopened = out["reopened"]
    assert reopened["dialogOpen"] is True, "W319 A-04：再点「更新数据」应重新打开弹窗"
    assert reopened["headHidden"] is False, "W319 A-04：重开弹窗后标题栏须恢复显示"
    assert reopened["footHidden"] is False, "W319 A-04：重开弹窗后底部按钮须恢复显示"
    assert reopened["runDoneHidden"] is True, "W319 A-04：重开后不残留完成提示"
    assert reopened["confirmHidden"] is True, "W319 A-04：重开后不残留「确认」按钮"
    assert reopened["launchHidden"] is False, "重开后可更新态照旧显示「开始更新」"
    assert reopened["rows"] == [], "重开后仍不渲染阶段明细行"


def test_w184_not_updated_shows_only_progress_bars_without_stage_rows() -> None:
    """W-UpdateUI：检查回可更新 → 亮「开始更新」且尚未 POST；点了才进入运行态。"""
    out = _run("G")
    checking = out["checking"]
    assert checking["checkingHidden"] is False, "点击后先进入检查态"
    assert checking["progressWrapHidden"] is True, "检查态不显示进度条"
    assert checking["launchInDlgHidden"] is True, "检查态不显示底部「开始更新」"
    assert checking["rows"] == [], "检查态无阶段明细行"
    assert checking["runPostCount"] == 0, "检查态不得 POST /api/run"

    available = out["available"]
    assert available["dialogOpen"] is True, "可更新态弹窗保持打开"
    assert available["checkingHidden"] is True, "可更新态收起检查态转圈"
    assert available["launchInDlgHidden"] is False, (
        "can_update=true 时底部「开始更新」按钮必须可见"
    )
    assert available["launchDisabled"] is False, "「开始更新」按钮可点"
    assert available["confirmHidden"] is True, "可更新态不显示「确认」"
    assert available["runDoneHidden"] is True, "可更新态不显示「已完成」提示"
    assert available["abortBtnHidden"] is True, "可更新态不显示终止按钮"
    assert available["progressWrapHidden"] is True, "可更新态不显示总体进度条"
    assert available["stepProgressWrapHidden"] is True, "可更新态不显示步骤进度条"
    assert available["runPostCount"] == 0, (
        "可更新态只是亮按钮，尚未点击前不得 POST /api/run（未启动任何子进程）"
    )

    running = out["running"]
    assert running["dialogOpen"] is True, "运行态弹窗保持打开"
    assert running["checkingHidden"] is True, "运行态收起检查态"
    assert running["progressWrapHidden"] is False, "运行态显示总体进度条"
    assert running["stepProgressWrapHidden"] is False, "运行态显示当前步骤进度条"
    assert running["progressText"] == "第 3 / 9 阶段", (
        f"总体进度按已完成阶段折算：实际 {running['progressText']!r}"
    )
    assert running["overallPct"] == "33%", (
        f"总体百分比应为 33%，实际 {running['overallPct']!r}"
    )
    assert running["stepName"] == "数据门禁", "步骤进度条取 RUNNING 阶段的名称"
    assert running["stepCount"] == "已完成 3 / 10", (
        "步骤内计数取真实 progress.done/total"
    )
    assert running["rows"] == [], "运行态不得在 DOM 里渲染任何阶段明细行"
    assert running["abortBtnHidden"] is False, "运行态保留终止按钮"
    assert running["launchInDlgHidden"] is True, "运行态不显示底部「开始更新」"
    assert running["confirmHidden"] is True, "运行态不显示「确认」按钮"
    assert running["stateLabel"] == "进行中", "运行态状态短字保留「进行中」"
    assert running["runPostCount"] == 1, "点一次「开始更新」才 POST 一次 /api/run"


def test_update_check_available_shows_launch_and_does_not_post_until_clicked() -> None:
    """W-UpdateUI A-04：can_update=true → 「开始更新」可见、未 POST；点了才 POST 一次。"""
    out = _run("U1")
    checked = out["checked"]
    assert checked["dialogOpen"] is True, "弹窗保持打开"
    assert checked["checkingHidden"] is True, "检查完成后收起检查态"
    assert checked["launchHidden"] is False, "可更新时必须显示「开始更新」"
    assert checked["launchDisabled"] is False, "「开始更新」必须可点"
    assert checked["confirmHidden"] is True, "可更新时不显示「确认」"
    assert checked["runDoneHidden"] is True, "可更新时不显示「已完成」提示"
    assert checked["abortHidden"] is True, "可更新时不显示终止按钮"
    assert checked["progressWrapHidden"] is True, "可更新时不显示进度条"
    assert checked["stepProgressWrapHidden"] is True, "可更新时不显示步骤进度条"
    assert checked["errorHidden"] is True, "可更新时不应有失败提示"
    assert checked["rows"] == [], "不渲染阶段明细行"
    assert checked["stateLabel"] == "可更新", (
        f"可更新态短字应为「可更新」，实际 {checked['stateLabel']!r}"
    )
    assert checked["runPostCount"] == 0, (
        "检查态回来时尚未启动任何子进程，不得已经 POST /api/run"
    )

    after_launch = out["afterLaunch"]
    assert after_launch["runPostCount"] == 1, "点一次「开始更新」应 POST /api/run 一次"
    assert after_launch["launchHidden"] is True, "启动后「开始更新」应收起"
    assert after_launch["stateLabel"] == "进行中", "启动后进入运行态"
    assert after_launch["abortHidden"] is False, "运行态保留终止按钮"
    assert after_launch["progressWrapHidden"] is False, "运行态显示总体进度条"
    assert after_launch["stepProgressWrapHidden"] is False, "运行态显示步骤进度条"
    assert out["afterSecondClick"]["runPostCount"] == 1, (
        "运行中再次点击不得重复 POST /api/run"
    )


def test_update_check_not_available_shows_completed_and_confirm_only() -> None:
    """W-UpdateUI A-04 / W319：can_update=false → 「已更新到当前最新」+ 确认，无「开始更新」。"""
    checked = _run("U2")["checked"]
    assert checked["dialogOpen"] is True, "已是最新态不自动关弹窗"
    assert checked["checkingHidden"] is True, "已是最新态收起检查态"
    assert checked["runDoneHidden"] is False, "已是最新态须显示完成提示"
    assert checked["doneText"] == "已更新到当前最新", (
        f"W319：文案须为「已更新到当前最新」，实际 {checked['doneText']!r}"
    )
    assert checked["confirmHidden"] is False, "已是最新态须显示「确认」"
    assert checked["launchHidden"] is True, "已是最新态不得显示「开始更新」"
    assert checked["abortHidden"] is True, "已是最新态不显示终止按钮"
    assert checked["errorHidden"] is True, "已是最新不是失败，不显示错误"
    assert checked["progressWrapHidden"] is True, "已是最新态不显示进度条"
    assert checked["stepProgressWrapHidden"] is True, "已是最新态不显示步骤进度条"
    assert checked["rows"] == [], "不渲染阶段明细行"
    assert checked["stateLabel"] == "已完成", "状态短字为「已完成」"
    assert checked["headHidden"] is True, "W319：完成态标题栏整块不可见"
    assert checked["footHidden"] is True, "W319：完成态底部按钮整块不可见"
    assert checked["noticeHidden"] is True, "W319：完成态不显示 #runNotice"
    assert checked["closeConfirmHidden"] is True, "W319：完成态不显示二次确认块"
    assert checked["closedCount"] == 0, "已是最新态不得自动关闭弹窗"
    assert checked["reloadCount"] == 0, "已是最新态不得整页刷新"
    assert checked["runPostCount"] == 0, "已是最新态不得 POST /api/run"


def test_success_run_uses_minimal_completed_state() -> None:
    """W319：本次跑完 SUCCESS（renderSuccess）同样进极简完成态：一行文案 + 确认，不自动关不刷新。"""
    out = _run("S")
    done = out["completed"]
    assert done["dialogOpen"] is True, "SUCCESS 完成态不自动关弹窗"
    assert done["runDoneHidden"] is False, "SUCCESS 完成态须显示一行提示"
    assert done["doneText"] == "已更新到当前最新", (
        f"W319：SUCCESS 完成态文案须逐字为「已更新到当前最新」，实际 {done['doneText']!r}"
    )
    assert done["confirmHidden"] is False, "SUCCESS 完成态须显示「确认」按钮"
    assert done["checkingHidden"] is True, "SUCCESS 完成态收起检查态"
    assert done["noticeHidden"] is True, (
        "W319：不再显示「已完成 <asOf> 复盘 · 时间」提示块"
    )
    assert done["errorHidden"] is True, "SUCCESS 完成态不显示错误块"
    assert done["progressWrapHidden"] is True, "W319：完成态不显示总体进度条"
    assert done["stepProgressWrapHidden"] is True, "W319：完成态不显示步骤进度条"
    assert done["headHidden"] is True, "W319：完成态标题栏整块不可见"
    assert done["footHidden"] is True, "W319：完成态底部按钮整块不可见"
    assert done["launchHidden"] is True, "完成态不显示「开始更新」"
    assert done["abortHidden"] is True, "完成态不显示「终止并回滚」"
    assert done["closeConfirmHidden"] is True, "完成态不显示二次确认块"
    assert done["rows"] == [], "完成态不渲染阶段明细行"
    assert done["closedCount"] == 0, "完成态弹出后不得自动关闭弹窗"
    assert done["reloadCount"] == 0, "完成态不得自动刷新整页"
    assert done["runPostCount"] == 1, "只 POST 一次 /api/run"

    after = out["afterConfirm"]
    assert after["dialogOpen"] is False, "点「确认」后应关闭弹窗"
    assert after["closedCount"] == 1, "点「确认」应只关闭一次"
    assert after["reloadCount"] == 0, "点确认关闭后不应自动刷新整页"


def test_update_check_failure_shows_one_human_sentence_without_launch() -> None:
    """W-UpdateUI A-05：检查失败（接口报错/网络不通/无结论）只给一句人话，不显示已完成与开始更新。"""
    sentence = "暂时查不到今天的数据该不该更新，请稍后再点一次「更新数据」。"
    for scenario, desc in (
        ("U3", "接口报错 500"),
        ("U4", "网络不可达"),
        ("U5", "回包没有可用结论"),
    ):
        checked = _run(scenario)["checked"]
        assert checked["dialogOpen"] is True, f"{desc}：弹窗应保持打开"
        assert checked["checkingHidden"] is True, f"{desc}：收起检查态转圈"
        assert checked["errorHidden"] is False, f"{desc}：必须显示失败提示"
        assert checked["errorTitle"] == sentence, (
            f"{desc}：失败须是一句人话，实际 {checked['errorTitle']!r}"
        )
        assert checked["errorText"] == "", f"{desc}：不再附带第二句或后端 error 原文"
        for leak in ("Traceback", "boom", "C:", ".py", "/api/", "--"):
            assert leak not in checked["errorTitle"], (
                f"{desc}：失败文案不得暴露技术细节 {leak!r}"
            )
        assert checked["runDoneHidden"] is True, f"{desc}：不得显示「已完成」"
        assert checked["confirmHidden"] is True, f"{desc}：不得显示「确认」"
        assert checked["launchHidden"] is True, f"{desc}：不得显示「开始更新」"
        assert checked["abortHidden"] is True, f"{desc}：不显示终止按钮"
        assert checked["rows"] == [], f"{desc}：不渲染阶段明细行"
        assert checked["stateLabel"] == "检查失败", f"{desc}：状态短字为「检查失败」"
        assert checked["runPostCount"] == 0, f"{desc}：不得自动 POST /api/run"

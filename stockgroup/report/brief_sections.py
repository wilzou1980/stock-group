"""复盘简报 md 第六~十节渲染。

功能：
    `brief.py` 的 `render_brief()` 按十节顺序拼接简报，本文件负责后半五节：
    第六节数据与口径变更、第七节待用户拍板、第八节附件清单、
    第九节 Chief 独立复核记录（程序自检）、第十节收尾记录与跳过标记。

    之所以从 `brief.py` 切出来：十节全放一处实测 700 行，超
    《代码编写规范》Q-23 的 600 行上限；`cli-contracts.md:372` 于 2026-12-12
    授权按「前五节 / 后五节」拆成两个文件，本文件是那次授权的结果，不是实现自选。

    渲染层不许有任何算式（`plan.md:197`）：本文件只做 f-string 与列表拼接，
    一切数字都来自 `ReportModel` 的字段。该有值却没有的字段写 `—` 或「未知」，
    **绝不补一个看起来正常的数**。

参数：无（模块级只有常量与纯函数）。
返回：无（无模块级状态）。
异常：无（六个函数都不校验入参，入参由 `render_brief` 先行把关）。
副作用：无（不读盘、不写盘、不连库）。

依据：`contracts/csv-contracts.md:186-193`（十节标题与结构）、
      `contracts/cli-contracts.md:371-379`（2026-12-12 二次订正授权拆分）。
"""

from __future__ import annotations

from stockgroup.report.model import BRIEF_SECTION_TITLES, CaliberChange, ReportModel

# 十节标题的前缀符：`## ` + 中文序号。单列成常量是因为十处拼接都要它，
# 散着写容易出现某节用了 `###` 而其余用 `##` 的排版不一致。
# 拆分后它被 `brief.py` 与本文各用一半，故随「后五节」落在本文件，
# 由 `brief.py` 反向导入——反过来放会让两个文件互相 import 成环。
SECTION_PREFIX: str = "## "


def _section_data(model: ReportModel) -> str:
    """渲染第六节「数据与口径变更」。

    功能：行情层元信息 + 当日新增口径变更。口径变更逐条列出，空则写「本日无新增」。

    参数：
        model: 报告输入。

    返回：第六节 md 文本。

    异常：无。
    副作用：无。
    """
    meta = model.data_meta
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[5]}",
        "",
        "### 6.1 第一级（行情层）",
        "",
        (
            f"- `last_day` **{meta.last_day if meta.last_day is not None else '未知'}**、"
            f"股票 {meta.stocks if meta.stocks is not None else '未知'} 只、"
            f"fail **{meta.fail if meta.fail is not None else '未知'}**、"
            f"mismatch **{meta.mismatch if meta.mismatch is not None else '未知'}**。"
        ),
        "",
        "### 6.2 第二级（派生层）",
        "",
        f"- 当日 `gaps` **{meta.gaps_count if meta.gaps_count is not None else '未知'}** 条。",
        "",
        "### 6.3 当日新增口径变更",
        "",
        _caliber_lines(model.calibers),
    ]
    return "\n".join(lines)


def _caliber_lines(calibers: tuple[CaliberChange, ...]) -> str:
    """渲染口径变更条目。

    功能：无变更时写一行「本日无新增口径变更」，不留空白小节。

    参数：
        calibers: 当日新增口径变更。

    返回：md 文本。

    异常：无。
    副作用：无。
    """
    if not calibers:
        return "本日无新增口径变更。"
    return "\n".join(
        f"- `{item.item}` = **{item.value}**（生效 {item.effective_date}）"
        f"｜{item.reason}｜影响 {item.affected_count if item.affected_count is not None else '未知'} 只"
        for item in calibers
    )


def _section_pending(model: ReportModel) -> str:
    """渲染第七节「待用户拍板」。

    功能：**只列来自 `caliber` 表的当日新增项**，不自己编没有来源的待拍板条目
        （开发经理 2026-12-12 裁定）。空则写「本日无新增待拍板项」。

    参数：
        model: 报告输入。

    返回：第七节 md 文本。

    异常：无。
    副作用：无。
    """
    if not model.calibers:
        body = "本日无新增待拍板项。"
    else:
        body = "\n".join(
            f"| {index} | {item.item} | {item.value} | 影响 {item.affected_count if item.affected_count is not None else '未知'} 只 "
            f"｜{item.reason} |"
            for index, item in enumerate(model.calibers, start=1)
        )
        body = "| # | 事项 | 取值 | 影响 |\n|---:|---|---|---|\n" + body
    return "\n".join(
        [
            f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[6]}",
            "",
            body,
        ]
    )


def _section_attachments(model: ReportModel) -> str:
    """渲染第八节「附件清单」。

    功能：每份附件带字节数与 md5，供人工核对是否为同一份文件。

    参数：
        model: 报告输入。

    返回：第八节 md 文本。

    异常：无。
    副作用：无。
    """
    rows = []
    for index, item in enumerate(model.attachments, start=1):
        size = f"{item.byte_count:,}" if item.byte_count is not None else "未取到"
        digest = item.md5 if item.md5 is not None else "未取到"
        rows.append(f"| {index} | {item.name} | `{item.path}` | {size} | `{digest}` |")
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[7]}",
        "",
        "| # | 文件 | 位置 | 字节 | md5 |",
        "|---:|---|---|---:|---|",
        *rows,
    ]
    return "\n".join(lines)


def _section_review(model: ReportModel) -> str:
    """渲染第九节「Chief 独立复核记录」（程序自检）。

    功能：标题照 `csv-contracts.md:188` 保留，但**第一行必须声明这是程序自检、
        不是 Chief 人工复核**（开发经理 2026-12-12 裁定）。三项自检逐条写实测值。

    参数：
        model: 报告输入。

    返回：第九节 md 文本。

    异常：无。
    副作用：无。
    """
    keys = (
        ("team_balance", "团队资产等式"),
        ("funnel", "右交漏斗闭合"),
        ("copies_md5", "两副本 md5 一致"),
    )
    body = []
    for key, label in keys:
        value = model.self_check.get(key, "未计算")
        body.append(f"- **{label}**（`{key}`）：{value}")
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[8]}",
        "",
        "> **以下为程序自检，非 Chief 人工复核。**",
        "",
        *body,
    ]
    return "\n".join(lines)


def _section_closing(model: ReportModel) -> str:
    """渲染第十节「收尾记录与跳过标记」。

    功能：如实写跳过标记与邮件状态。**未发就写未发**，不许假装发过
        （开发经理 2026-12-12 裁定第 6 条）。

    参数：
        model: 报告输入。

    返回：第十节 md 文本。

    异常：无。
    副作用：无。
    """
    skip = model.skip_flag if model.skip_flag is not None else "无跳过"
    mail = model.mail_note if model.mail_note else "本日未尝试发送邮件"
    lines = [
        f"{SECTION_PREFIX}{BRIEF_SECTION_TITLES[9]}",
        "",
        f"- 跳过标记：**{skip}**",
        f"- 邮件：{mail}",
        f"- 生成时刻：{model.generated_at}",
    ]
    return "\n".join(lines)

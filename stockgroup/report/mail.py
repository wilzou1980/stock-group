"""邮件 html 的生成，以及发信留痕（`mail.log`）。

功能：
    `brief_to_html()` 把已经渲染好的简报 md 转成 HTML。转换器是**本文件内自写的最小
    实现**，不引第三方库——`plan.md` 定的运行时零依赖是硬约束，为一份邮件引入
    markdown 库会把整条流水线的部署形态改掉。

    只支持简报 md 实际用到的那几种语法（`csv-contracts.md:188` 的十节标题、
    `##`/`###` 标题、表格、段落、`**粗体**`、`` `行内代码` ``、`> 引用`、`- ` 列表）。
    超出这几种的语法不解析、原样保留——**宁可显示成字面量，也不要猜**：
    猜错的渲染比不渲染更难发现。

    `write_mail_log()` 追加一行留痕，字段固定四列：
    `时间 / 简报 md5 / html 字节数 / 状态`（`cli-contracts.md:343`）。
    **状态只有两种取值**：`SENT` 与 `FAILED:<原因>`。没发信时不写留痕——
    写了 `FAILED` 会让人以为试过；而是由调用方在产物里写「未尝试发信」。

参数：无（模块级只有常量与纯函数）。
返回：无（无模块级状态）。
异常：
    `ValueError`: html 字节数为负、md5 不是 32 位十六进制、或状态为空时抛出——
        这三种都是调用方算错了，写进日志的错数比不写更坏。
副作用：
    `write_mail_log()` 追加写 `mail.log`（`O_APPEND`），其它函数不碰盘。

依据：`contracts/csv-contracts.md:190`（邮件 html 由简报 md 转换）、
      `contracts/cli-contracts.md:343`（`--send-mail` 与 mail.log 四列）、
      `contracts/cli-contracts.md:1431`（`--json` 的 `mail` 对象）。
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

# HTML 文档头。`lang="zh-CN"` 与 `charset=utf-8` 都必须显式写——邮件客户端
# 不写 charset 时会按 GBK 猜，中文全成乱码
HTML_HEAD: str = (
    '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
    "<title>{title}</title>\n</head>\n<body>\n"
)

# HTML 文档尾
HTML_TAIL: str = "</body>\n</html>\n"

# 正文容器的开标签：给整份邮件一个统一的内边距与字号，
# 与既有邮件（`mail_preview_20261202.html`）的观感一致
BODY_OPEN: str = '<div style="padding:0 4px;font-size:14px;line-height:1.75">\n'

# 正文容器的闭标签
BODY_CLOSE: str = "\n</div>\n"

# 表格单元格样式：单线灰框 + 顶对齐，与既有邮件样例逐字一致
CELL_STYLE: str = 'style="border:1px solid #d8d8d8;vertical-align:top"'

# 表头单元格样式
HEAD_STYLE: str = (
    'style="border:1px solid #d8d8d8;vertical-align:top;background:#f5f5f5"'
)

# markdown 表格的分隔行（`|---|---:|` 这一类），用于把它从数据行里挑出去
TABLE_SEP: re.Pattern[str] = re.compile(r"^\|[\s:\-|]+\|$")

# 粗体：`**文字**`
BOLD: re.Pattern[str] = re.compile(r"\*\*(.+?)\*\*")

# 行内代码：`` `文字` ``
CODE: re.Pattern[str] = re.compile(r"`([^`]+)`")


@dataclass(frozen=True, slots=True)
class MailRecord:
    """`mail.log` 的一行。

    功能：四个字段就是日志的四个列，顺序即写入顺序。`status` 只允许
        `SENT` 或 `FAILED:<原因>`，由 `write_mail_log()` 校验。

    参数：
        sent_at: 发信时刻文本（`YYYY-MM-DD HH:MM:SS`）。
        brief_md5: 简报 md 的 md5（32 位十六进制小写）。
        html_bytes: html 字节数。
        status: `SENT` 或 `FAILED:<原因>`。

    返回：无（数据载体）。
    异常：无。
    副作用：无。
    """

    sent_at: str  # 发信时刻文本
    brief_md5: str  # 简报 md5
    html_bytes: int  # html 字节数
    status: str  # SENT / FAILED:<原因>


def brief_to_html(brief_md: str, title: str) -> str:
    """把简报 md 全文转成邮件 html。

    功能：逐行扫描，按行首形态分流：

        - `## ` / `### ` → `<h2>` / `<h3>`
        - `| ` 开头且下一行是分隔行 → 整段收成 `<table>`
        - `> ` → `<blockquote>`
        - `- ` → `<li>`（连续行收进 `<ul>`）
        - 空行 → 段落边界
        - 其它 → 段落文本

        行内再处理 `**粗体**` 与 `` `代码` ``，其余字符一律 `html.escape`——
        **先转义再套标签**，否则证券简称里出现 `<` 会把整段 HTML 结构吃掉。

    参数：
        brief_md: 简报 md 全文。
        title: 邮件标题（写进 `<title>`）。

    返回：完整 html 文本，以换行结尾。

    异常：无（任何输入都有一份输出；解析不了的行原样进 `<p>`）。

    副作用：无。
    """
    lines = brief_md.split("\n")
    out: list[str] = [HTML_HEAD.replace("{title}", html.escape(title)), BODY_OPEN]
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        if not stripped:
            index += 1
            continue

        if stripped.startswith("### "):
            out.append(f"<h3>{_inline(stripped[4:])}</h3>\n")
            index += 1
            continue

        if stripped.startswith("## "):
            out.append(f"<h2>{_inline(stripped[3:])}</h2>\n")
            index += 1
            continue

        if stripped.startswith("| ") and _next_is_table_sep(lines, index):
            index = _emit_table(lines, index, out)
            continue

        if stripped.startswith("> "):
            block: list[str] = []
            while index < len(lines) and lines[index].strip().startswith("> "):
                block.append(_inline(lines[index].strip()[2:]))
                index += 1
            out.append("<blockquote>" + "<br>".join(block) + "</blockquote>\n")
            continue

        if stripped.startswith("- "):
            items: list[str] = []
            while index < len(lines) and lines[index].strip().startswith("- "):
                items.append(f"<li>{_inline(lines[index].strip()[2:])}</li>")
                index += 1
            out.append("<ul>" + "".join(items) + "</ul>\n")
            continue

        out.append(f"<p>{_inline(stripped)}</p>\n")
        index += 1

    out.append(BODY_CLOSE)
    out.append(HTML_TAIL)
    return "".join(out)


def write_mail_log(log_path: Path, record: MailRecord) -> None:
    """把一条发信记录追加到 `mail.log`。

    功能：校验四个字段后按 `时间 | 简报md5 | html字节数 | 状态` 追加一行。
        **追加而不是覆盖**：一天可能重发（`--force`），覆盖会让「发过几次」查不出来。

    参数：
        log_path: `mail.log` 路径；父目录不存在时抛 `FileNotFoundError`。
        record: 一条发信记录。

    返回：无。

    异常：
        `ValueError`: md5 不是 32 位十六进制小写、html 字节数为负、
            或 `status` 既不是 `SENT` 也不以 `FAILED:` 开头。

    副作用：追加写 `log_path`（utf-8、`\n` 换行）。
    """
    if len(record.brief_md5) != 32 or not all(
        c in "0123456789abcdef" for c in record.brief_md5
    ):
        raise ValueError(f"简报 md5 不是 32 位十六进制小写：{record.brief_md5!r}")
    if record.html_bytes < 0:
        raise ValueError(f"html 字节数不能为负：{record.html_bytes}")
    if record.status != "SENT" and not record.status.startswith("FAILED:"):
        raise ValueError(f"状态只能是 SENT 或 FAILED:<原因>，收到 {record.status!r}")

    line = f"{record.sent_at} | {record.brief_md5} | {record.html_bytes} | {record.status}\n"
    with log_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line)


def _inline(text: str) -> str:
    """处理一行文本里的行内语法（粗体、行内代码），其余字符转义。

    功能：**先 `html.escape` 再套标签**。顺序反了的话，正文里一个自带的 `<`
        会把后面整段 html 结构吃掉；先转义就只剩 `&lt;`，结构安全。

    参数：
        text: 一行原始 md 文本。

    返回：安全的行内 html 片段。

    异常：无。
    副作用：无。
    """
    safe = html.escape(text)
    safe = BOLD.sub(r"<b>\1</b>", safe)
    return CODE.sub(r"<code>\1</code>", safe)


def _next_is_table_sep(lines: list[str], index: int) -> bool:
    """判断第 `index` 行之后紧邻的一行是不是表格分隔行。

    功能：markdown 表格的第二行必须是 `|---|` 形态，本函数只做这一件事。
        不判这一行就会把普通含 `|` 的段落误当表格。

    参数：
        lines: 全文按行切好的列表。
        index: 当前行下标。

    返回：`True` 表示下一行是分隔行。

    异常：无。
    副作用：无。
    """
    return index + 1 < len(lines) and bool(TABLE_SEP.match(lines[index + 1].strip()))


def _emit_table(lines: list[str], index: int, out: list[str]) -> int:
    """把从第 `index` 行开始的一张表收成 `<table>`，返回表格之后的行下标。

    功能：第一行作表头，第二行是分隔行（跳过），其后连续 `|` 行作数据行。
        列数按表头切出来的格数定，某行列数不足时补空串——**不因一行缺格就整表不出**。

    参数：
        lines: 全文按行切好的列表。
        index: 表格首行下标。
        out: 输出片段列表（原地追加）。

    返回：表格之后的行下标。

    异常：无。
    副作用：无。
    """
    header_cells = _split_row(lines[index].strip())
    out.append("<table>\n<tr>")
    for cell in header_cells:
        out.append(f"<th {HEAD_STYLE}>{_inline(cell)}</th>")
    out.append("</tr>\n")

    index += 2  # 跳过表头行与分隔行
    while index < len(lines) and lines[index].strip().startswith("|"):
        cells = _split_row(lines[index].strip())
        out.append("<tr>")
        for column in range(len(header_cells)):
            value = cells[column] if column < len(cells) else ""
            out.append(f"<td {CELL_STYLE}>{_inline(value)}</td>")
        out.append("</tr>\n")
        index += 1

    out.append("</table>\n")
    return index


def _split_row(row: str) -> list[str]:
    """把一行 `| a | b |` 切成单元格文本列表。

    功能：去掉首尾的竖线与两侧空白。**不处理 `\\|` 转义**——简报 md 里没有这种写法，
        真有的话会被切错成两格，届时以表头列数为准补空，不会让整表消失。

    参数：
        row: 一行以 `|` 开头结尾的表格行。

    返回：单元格文本列表（已 strip）。

    异常：无。
    副作用：无。
    """
    inner = row.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in inner.split("|")]


# 本模块对外导出的名字
__all__ = ["MailRecord", "brief_to_html", "write_mail_log"]

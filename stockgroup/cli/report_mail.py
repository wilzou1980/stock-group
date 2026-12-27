"""`report` 子命令的发信部分：SMTP 投递与 `mail.log` 落账。

功能：
    把「要不要发、发得成不发得成、发了记什么账」这三件事从 `report_run.py` 里拆出来，
    一是守住 `plan.md` Q-23 的单文件 600 行上限，二是让发信这套带外部副作用
    （网络、凭据、追加写日志）的逻辑单独成篇，好审也好测。

    本模块只做三件事：
    ㈠ 从环境变量读 SMTP 配置（仓库里不存任何凭据）；
    ㈡ 真发一封单收件人的 html 邮件，成败都转成状态文本而不抛给调用方；
    ㈢ 无论成败都往 `mail.log` 追加一行，状态只允许 `SENT` 或 `FAILED:<原因>`
    （`MailRecord` 的构造器会校验这个形态）。

参数：无。
返回：`deliver_mail(send_mail, ...)` 返回投递结果字典，未要求发信时返回 `None`。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 8 的
      `--send-mail` 段与 `mail.log` 四列口径；`docs/决策/拍板记录_20261205_需求待确认项.md`
      作废「人工验证发信」环节但保留「如实记录」要求。
"""

from __future__ import annotations

import os
import smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from stockgroup.cli.schema import _display_path
from stockgroup.report.mail import MailRecord, write_mail_log

# mail.log 的固定文件名（当日产物目录下）
MAIL_LOG_NAME: str = "mail.log"

# SMTP 配置的四个环境变量名。**仓库里不存任何值**：config.py 也没有 mail 常量，
# 这不是遗漏，是刻意不让程序带内置收件人与口令（规范：日志不记凭据）
ENV_SMTP_HOST: str = "STOCKGROUP_SMTP_HOST"
ENV_SMTP_PORT: str = "STOCKGROUP_SMTP_PORT"
ENV_SMTP_USER: str = "STOCKGROUP_SMTP_USER"
ENV_SMTP_PASSWORD: str = "STOCKGROUP_SMTP_PASSWORD"
ENV_MAIL_TO: str = "STOCKGROUP_MAIL_TO"


def deliver_mail(
    send_mail: bool,
    html_text: str,
    out_dir: Path,
    brief_md5: str,
    as_of_text: str,
) -> dict[str, Any] | None:
    """按 `--send-mail` 实发邮件并落 `mail.log`。

    功能：未要求发信时返回 `None`（`--json` 里 `mail` 字段就是 `null`，
        `cli-contracts.md` 明确要求这个语义，不是空对象）。要求了就真发：
        SMTP 配置只从环境变量取，缺任何一项就记「未发送」并写明缺哪几项，
        **绝不写「已发送」**；发送异常也转成 `FAILED:<原因>`。
        无论成败都往 `mail.log` 追加一行（时间 / 简报 md5 / html 字节数 / 状态）。

    参数：
        send_mail: 是否要求发信。
        html_text: 邮件正文（由最终版简报转换而来）。
        out_dir: 当日产物目录，`mail.log` 落在这里。
        brief_md5: 最终版简报 md5，落账用。
        as_of_text: 交易日 `'YYYY-MM-DD'`，用于邮件标题。

    返回：`{"sent": bool, "log": 路径, "brief_md5": md5}`；未要求发信时为 None。

    异常：无（配置缺失与发送异常都在本函数内部转成状态文本）。

    副作用：可能建立 SMTP 连接（外网）；总是追加写 `mail.log`。
    """
    if not send_mail:
        return None
    log_path = out_dir / MAIL_LOG_NAME
    html_bytes = len(html_text.encode("utf-8"))
    host = read_env(ENV_SMTP_HOST)
    user = read_env(ENV_SMTP_USER)
    password = read_env(ENV_SMTP_PASSWORD)
    recipient = read_env(ENV_MAIL_TO)
    missing = [
        name
        for name, value in (
            (ENV_SMTP_HOST, host),
            (ENV_SMTP_USER, user),
            (ENV_SMTP_PASSWORD, password),
            (ENV_MAIL_TO, recipient),
        )
        if not value
    ]
    if missing:
        status = f"FAILED:缺环境变量 {','.join(missing)}"
    else:
        try:
            send_html_mail(
                host,
                read_env(ENV_SMTP_PORT) or "465",
                user,
                password,
                recipient,
                html_text,
                as_of_text,
            )
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            # ValueError 单列出来是因为端口写成非数字时 int() 会抛它，
            # 那种失败不是网络问题，但同样只能记失败
            status = f"FAILED:{type(exc).__name__}: {exc}"
        else:
            status = "SENT"
    write_mail_log(
        log_path,
        MailRecord(
            sent_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            brief_md5=brief_md5,
            html_bytes=html_bytes,
            status=status,
        ),
    )
    return {
        "sent": status == "SENT",
        "log": _display_path(log_path),
        "brief_md5": brief_md5,
    }


def send_html_mail(
    host: str,
    port_text: str,
    user: str,
    password: str,
    recipient: str,
    html_text: str,
    as_of_text: str,
) -> None:
    """真正发出一封单收件人的 html 邮件（SMTP over SSL）。

    功能：纯文本兜底正文 + html 主正文，UTF-8。端口缺省 465（SSL）。
        任何异常都向上抛，由 `deliver_mail` 转成 `FAILED:` 状态写进日志。

    参数：
        host: SMTP 服务器。
        port_text: 端口文本（由环境变量来，可能写成非数字）。
        user: 发件账号。
        password: 口令，**只在本函数内使用，不进任何日志或输出**。
        recipient: 收件人。
        html_text: html 正文。
        as_of_text: 交易日，用于标题。

    返回：无。

    异常：
        `OSError` / `smtplib.SMTPException`: 网络或协议失败。
        `ValueError`: 端口不是数字。

    副作用：建立网络连接。
    """
    message = EmailMessage()
    message["Subject"] = f"股票投资组 · 盘后复盘简报 · {as_of_text}"
    message["From"] = user
    message["To"] = recipient
    message.set_content("本邮件为 HTML 正文，请用支持 HTML 的客户端查看。")
    message.add_alternative(html_text, subtype="html")
    port = int(port_text)
    with smtplib.SMTP_SSL(host, port, timeout=30) as client:
        client.login(user, password)
        client.send_message(message)


def read_env(name: str) -> str:
    """读一个环境变量，空串视为未配置。

    功能：判断能不能发信时用。读到的值**不进任何日志、不打进标准输出**——
        其中口令那一项尤其如此，规范禁止记凭据。

    参数：
        name: 环境变量名。

    返回：去掉首尾空白的值，或空串。

    异常：无。

    副作用：无。
    """
    return (os.environ.get(name) or "").strip()


__all__ = [
    "ENV_MAIL_TO",
    "ENV_SMTP_HOST",
    "ENV_SMTP_PASSWORD",
    "ENV_SMTP_PORT",
    "ENV_SMTP_USER",
    "MAIL_LOG_NAME",
    "deliver_mail",
    "read_env",
    "send_html_mail",
]

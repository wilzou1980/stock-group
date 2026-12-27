"""`report` 子命令的实现：取数、装配、落盘编排。

功能：
    把 `commands.py` 里 `cmd_report` 的职责搬到这里，只为守住 `plan.md` Q-23
    的「Python 单文件 ≤ 600 行」上限（`coding-standard-compliance.md:123`，
    开发经理 2026-12-05 裁定）——`commands.py` 已 1159 行，再往里写两百多行必超限。

    本模块按顺序做六件事：
    ㈠ 核库与产物前置件（库文件、`screen_<d>.json`、`全量明细_<d>.csv`）；
    ㈡ 三个账户各跑一次 `trader_run.build_payload`，另补各自前一交易日总资产；
    ㈢ 装配 `ReportModel`（结构 / 装配 / 文本全在 `stockgroup/report/` 里）；
    ㈣ 先出微信 txt 与其 `_最新` 镜像，用两份实际 md5 得 `copies_md5` 自检值；
    ㈤ 用真自检值重装模型，出简报 md + `_最新` 镜像 + 邮件 html；
    ㈥ 打印契约的自证行，按三项自检与发信结果给退出码。

    **本模块不重算任何业务数字**：四份产物要的数全部来自
    `trader_run.build_payload` / `report.model_build`，这里只做取数装配与落盘自证
    （`plan.md:197`）。
    `全量明细_<d>.csv` **不重写**——内容归 `screen`，`report` 只 stat + md5 自证
    （`cli-contracts.md` 命令 8；这也是 `plan.md:212` 禁 `report/` 导入 `csv` 的由来）。

    **微信版两处副本的落点在 `data/outputs/<d>/` 内**（开发经理 2026-12-12 裁定）：
    当日份 + 同目录 `_最新` 镜像，两份实际 md5 相等即 `copies_md5=OK`。
    需求原文那两处在 `D:\\AI文档\\BOT` 下，属 P-01 只读红线，本模块**一个字节都不写**；
    成品搬运是人工或 Chief 的活，不在本命令职责内。

参数：无（由 `run_report(namespace)` 收一个 `argparse.Namespace`）。
返回：`run_report` 返回进程退出码（`0` 全过 / `2` 自检或发信未过）。
异常：
    `DataMissingError`: 库文件、筛选摘要、全量明细任一不在（数据没到，退出码 3）。
    `GateFailure`: 缺必需的表、账户行缺失、四等式不平、微信版出现禁写内容（退出码 2）。
副作用：
    建 `data/outputs/<YYYYMMDD>/`；写该目录下四个文件与两个 `_最新` 镜像；
    给了 `--send-mail` 时另写 `mail.log`（或如实记失败）；向标准输出打印五行。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 8、
      `docs/决策/拍板记录_20261205_需求待确认项.md` §一 Q-07、§三。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from stockgroup import config
from stockgroup.cli.report_io import (
    MIRROR_BRIEF,
    MIRROR_WECHAT,
    check_copies_md5,
    file_stats,
    generated_at,
    load_json_object,
    outputs_payload,
    product_names,
    proof_line,
    write_text,
)
from stockgroup.cli.report_mail import deliver_mail
from stockgroup.cli.schema import _display_path
from stockgroup.cli.trader_run import (
    build_payload,
    cash_as_of,
    load_account,
    load_trade_rows,
    market_value_cents,
    prev_trading_day,
    replay_holdings,
    require_tables,
)
from stockgroup.data import db
from stockgroup.data.port_impl import HubDataPort
from stockgroup.errors import DataMissingError, GateFailure
from stockgroup.report.brief import render_brief
from stockgroup.report.mail import brief_to_html
from stockgroup.report.model import (
    AccountSummary,
    Attachment,
    CaliberChange,
    DataMeta,
    ReportModel,
)
from stockgroup.report.model_build import (
    build_account,
    build_funnel,
    build_screen,
    build_team,
    check_funnel,
    check_team_balance,
    self_check_text,
)
from stockgroup.report.wechat import find_forbidden, render_wechat
from stockgroup.traders.right import scan_shape_pool

# 星期几的中文写法：索引与 `date.weekday()` 对齐（0 = 周一）
WEEKDAY_NAMES: tuple[str, ...] = (
    "周一",
    "周二",
    "周三",
    "周四",
    "周五",
    "周六",
    "周日",
)

# 附件短名 → 只读区 Bot 目录名。两套名字不能混用，故集中一张对照表
DIRECTORY_NAMES: dict[str, str] = {
    "右长复盘稿": "右侧长期持有交易员",
    "左长复盘稿": "左侧长期持有交易员",
    "右交复盘稿": "右侧交易员",
}

# 简报第十节的邮件行写「计划」不写「已发送」：简报是发信之前的定稿件，
# 真实结果由 mail.log 与退出码承载，正文里不许提前宣布成功
MAIL_NOTE_PLANNED: str = "待发送（正文为本简报 html，结果见 mail.log 与标准输出）"


def run_report(args: argparse.Namespace) -> int:
    """`report` 子命令的入口。

    功能：取数 → 装配 → 落盘 → 自证 → 发信（仅 `--send-mail`）→ 打印 → 退出码。
        三项自检各自**真算**：`team_balance` 比三账户与团队的资产等式、
        `funnel` 判右交漏斗逐级相减归零、`copies_md5` 比微信版两份实际 md5。
        任一项不过就写清原因并把退出码置 2。

    参数：
        args: 含 `as_of`（已归一化的 `date`）、`send_mail`（bool）、`db`（可为 None）、
            `json_output`（bool）。

    返回：进程退出码，`0` 全过；三项自检任一不过、或要求发信而未实发为 `2`。

    异常：
        `DataMissingError`: 库文件不在、筛选摘要或全量明细不在。
        `GateFailure`: 缺必需的表、账户行缺失、四等式不平、微信版出现禁写内容。

    副作用：写 `data/outputs/<YYYYMMDD>/` 下四个文件与两个镜像（给了 `--send-mail`
        时另写 `mail.log`）；向标准输出打印五行（`--json` 时改打印一行 JSON）。
    """
    # report=legacy：程序报告整体停用，不读任何输入、不写任何产物
    if config.source_of("report") == "legacy":
        if args.json_output:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "exit_code": 0,
                        "legacy": True,
                        "skipped": True,
                        "skip_reason": "report=legacy",
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print("[report] report=legacy：跳过程序报告（不产出文件）")
        return 0

    db_path = Path(args.db) if args.db else config.DB_PATH
    if not db_path.exists():
        raise DataMissingError(
            f"数据库文件不存在：{_display_path(db_path)}，请先执行 init"
        )

    as_of: date = args.as_of
    as_of_text = as_of.strftime(config.DATE_FORMAT_DASHED)
    as_of_compact = as_of.strftime(config.DATE_FORMAT_COMPACT)
    out_dir = config.OUTPUTS_DIR / as_of_compact
    names = product_names(as_of_compact)

    # 明细 CSV 是 `screen` 的产物、本命令不重写，所以它必须先在；缺了就是上游没跑
    detail_path = out_dir / names["detail_csv"]
    if not detail_path.is_file():
        raise DataMissingError(
            f"缺全量明细：{_display_path(detail_path)}，请先执行 screen {as_of_text}"
        )
    screen_path = out_dir / names["screen_json"]
    screen_payload = load_json_object(screen_path, "筛选摘要")

    conn = db.connect(db_path)
    port: HubDataPort | None = None
    try:
        require_tables(conn, db_path)
        # 行情库与账户库是同一个文件，共用一条连接可避免两处口径漂移
        port = HubDataPort(db_path)
        accounts, funnel_stat = _collect_accounts(conn, port, as_of, as_of_text)
        calibers = _daily_calibers(conn, as_of_text)
    finally:
        if port is not None:
            port.close()
        conn.close()

    team = build_team(accounts)
    screen = build_screen(screen_payload)
    funnel = build_funnel(funnel_stat)
    data_meta = _data_meta(as_of_compact)
    attachments = _attachments(screen_path, detail_path, as_of_compact)

    model_plain = ReportModel(
        as_of=as_of_text,
        as_of_compact=as_of_compact,
        weekday_text=WEEKDAY_NAMES[as_of.weekday()],
        accounts=accounts,
        team=team,
        screen=screen,
        funnel=funnel,
        calibers=calibers,
        data_meta=data_meta,
        generated_at=generated_at(),
        detail_csv_path=_display_path(detail_path),
        attachments=attachments,
        # 先占位，等微信版两副本 md5 算完再用真值重装——这是唯一需要「后置」的一项
        self_check={
            "team_balance": "未计算",
            "funnel": "未计算",
            "copies_md5": "未计算",
        },
        skip_flag=None,
        mail_note=MAIL_NOTE_PLANNED if args.send_mail else "",
    )

    wechat_text = render_wechat(model_plain)
    forbidden = find_forbidden(wechat_text)
    if forbidden:
        # 微信版的白名单是硬约束（Q-07 代码化）：出现禁写词就不许交付，不留半成品
        raise GateFailure(f"微信版出现禁写内容 {forbidden}，拒绝交付")

    wechat_path = out_dir / names["wechat"]
    wechat_mirror = out_dir / MIRROR_WECHAT
    write_text(wechat_path, wechat_text)
    write_text(wechat_mirror, wechat_text)
    copies_md5 = check_copies_md5(wechat_path, wechat_mirror)

    self_check = {
        "team_balance": self_check_text(check_team_balance(accounts, team)),
        "funnel": self_check_text(check_funnel(funnel)),
        "copies_md5": copies_md5,
    }
    model = replace(model_plain, self_check=self_check)

    brief_text = render_brief(model)
    brief_path = out_dir / names["brief"]
    brief_mirror = out_dir / MIRROR_BRIEF
    write_text(brief_path, brief_text)
    write_text(brief_mirror, brief_text)

    html_text = brief_to_html(brief_text, f"股票投资组 · 盘后复盘简报 · {as_of_text}")
    html_path = out_dir / names["mail_html"]
    write_text(html_path, html_text)

    stats = {
        "brief": file_stats(brief_path),
        "wechat": file_stats(wechat_path),
        "html": file_stats(html_path),
        # 明细只 stat 不重写：内容归 `screen`，重算就是第二份实现
        "detail": file_stats(detail_path),
    }
    mail_payload = deliver_mail(
        args.send_mail, html_text, out_dir, stats["brief"][2], as_of_text
    )

    lines = [
        proof_line("复盘简报", names["brief"], stats["brief"]),
        proof_line("微信待推送", names["wechat"], stats["wechat"]),
        proof_line("邮件", names["mail_html"], stats["html"]),
        proof_line("全量明细", names["detail_csv"], stats["detail"]),
        (
            "[report] self-check: "
            f"team-balance={self_check['team_balance']} "
            f"funnel={self_check['funnel']} "
            f"copies-md5={self_check['copies_md5']}"
        ),
    ]
    all_ok = all(value == "OK" for value in self_check.values())
    sent = mail_payload is not None and bool(mail_payload.get("sent"))
    # 要求发信却没实发也是门禁失败（阶段 7 判据是「实发成功」）
    exit_code = 0 if all_ok and (not args.send_mail or sent) else 2

    if args.json_output:
        payload: dict[str, Any] = {
            "as_of": as_of_text,
            "outputs": outputs_payload(names, out_dir, stats),
            "self_check": self_check,
            "mail": mail_payload,
            "skip_flag": None,
            "ok": exit_code == 0,
            "exit_code": exit_code,
        }
        if exit_code != 0:
            payload["code"] = "gate_failure"
            payload["message"] = _failure_message(self_check, args.send_mail, sent)
        for line in lines:
            print(line, file=sys.stderr)
        print(json.dumps(payload, ensure_ascii=False))
        return exit_code

    for line in lines:
        print(line)
    if exit_code != 0:
        print(f"  BAD  {_failure_message(self_check, args.send_mail, sent)}")
    return exit_code


def _collect_accounts(
    conn: Any,
    port: HubDataPort,
    as_of: date,
    as_of_text: str,
) -> tuple[tuple[AccountSummary, ...], dict[str, int]]:
    """跑三个账户的决策载荷，并取右交漏斗统计。

    功能：按 `config.ACCOUNT_IDS` 的固定顺序（右长 / 左长 / 右交）逐个
        `build_payload`，另补该账户**前一交易日总资产**——`build_payload` 的返回结构里
        没有这个字段，而报告要它算当日收益率的分母（FR-142）。
        补值是**同一套口径**的重算：现金按同一份流水重放、市值按同一份收盘价取，
        所以不会与载荷里的当日数字产生两套口径。

        另一个产出是右交漏斗统计：`scan_shape_pool()` 的 `stat` 在
        `scan_candidates()` 内部被丢掉，报告要它做闭合自检，故在此独立调一次。
        **代价是右交全池扫描跑两遍**；若要省掉，得让 `trader_run.build_payload`
        把 `stat` 一并返回——那属改他人已交付文件的接口，须由开发经理排期。

    参数：
        conn: 账户库连接（与行情库同文件）。
        port: 行情端口。
        as_of: 交易日。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：(三账户摘要元组, 右交漏斗统计字典)。账户顺序恒 `rightlong`/`leftlong`/`right`。

    异常：
        `GateFailure`: 账户行缺失或四等式不平（由 `build_payload` 抛出）。
        `DataMissingError`: 某账户在 `account` 表里没有行。

    副作用：读库与只读区 CSV；不写任何表。
    """
    accounts: list[AccountSummary] = []
    prev_day = prev_trading_day(conn, as_of_text)
    for trader_id in config.ACCOUNT_IDS:
        account = load_account(conn, trader_id)
        payload = build_payload(conn, port, account, as_of, as_of_text)
        prev_total = _prev_total_asset(conn, port, account, prev_day)
        accounts.append(build_account(payload, prev_total))
    # 漏斗要的是「参与形态扫描的集合」逐级相减，与候选只数不是同一个量
    _, funnel_stat = scan_shape_pool(as_of, port)
    return tuple(accounts), funnel_stat


def _prev_total_asset(
    conn: Any,
    port: HubDataPort,
    account: Any,
    prev_day: str | None,
) -> int | None:
    """算一个账户前一交易日的总资产。

    功能：`prev_day` 为 None（库里没有更早的行情，即首日）时返回 None，
        与 `AccountSummary.prev_total_cents` 的语义一致——报告由此知道当日收益率无分母，
        写 0 而不是拿当日总资产凑一个假分母。

    参数：
        conn: 账户库连接。
        port: 行情端口。
        account: 账户（含本金）。
        prev_day: 前一交易日 `'YYYY-MM-DD'`，可为 None。

    返回：前一交易日总资产（分）；首日为 None。

    异常：无（个股缺数据在 `market_value_cents` 内部按 0 处理）。

    副作用：读库与只读区 CSV。
    """
    if prev_day is None:
        return None
    rows = load_trade_rows(conn, account.account_id, prev_day)
    cash = cash_as_of(rows, account.principal_cents, prev_day)
    return cash + market_value_cents(port, replay_holdings(rows, prev_day), prev_day)


def _daily_calibers(conn: Any, as_of_text: str) -> tuple[CaliberChange, ...]:
    """读当日新增的口径变更。

    功能：只取 `effective_date == 当日` 的行——简报第七节是「**当日新增**待拍板项」，
        历史沿革写进去就变成了长篇历史，读者反而找不到今天该拍的是什么。
        空元组表示本日无新增，渲染层写「本日无新增待拍板项」。

    参数：
        conn: 账户库连接。
        as_of_text: 交易日 `'YYYY-MM-DD'`。

    返回：口径变更元组，按 `id` 升序（同日多行时保持落库先后）。

    异常：无（`caliber` 属可选辅助表，缺失时按无新增处理）。

    副作用：只读。
    """
    try:
        rows = conn.execute(
            "SELECT effective_date, item, value, reason, affected_count "
            "FROM caliber WHERE effective_date = ? ORDER BY id",
            (as_of_text,),
        ).fetchall()
    except Exception:  # noqa: BLE001 - 可选表缺失不该让整份报告不出
        # `caliber` 属迁移 004 建的辅助表；库还没跑到那一步时把这一节当作无新增，
        # 而不是让报告整体失败——报告的主账是三账户与筛选摘要，不依赖口径表
        return ()
    return tuple(
        CaliberChange(
            effective_date=str(row[0]),
            item=str(row[1]),
            value=str(row[2]),
            reason=str(row[3]),
            affected_count=None if row[4] is None else int(row[4]),
        )
        for row in rows
    )


def _data_meta(as_of_compact: str) -> DataMeta:
    """读行情层 `meta.json` 与派生层当日 `gaps` 条数。

    功能：两个来源都**只读**且可能不在（首次跑、数据侧没交付），缺一项就记 None，
        渲染层写「未知」——**不拿 0 冒充「没有缺口」**，那会把没数据伪装成没问题。

    参数：
        as_of_compact: 交易日 `YYYYMMDD`。

    返回：数据层元信息。

    异常：无（缺文件与解析失败都归 None）。

    副作用：读两个只读区文件。
    """
    last_day: str | None = None
    stocks: int | None = None
    fail: int | None = None
    mismatch: int | None = None
    meta_path = config.trade_data_root() / "meta.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = None
        if isinstance(meta, dict):
            last_day = (
                meta.get("last_day") if isinstance(meta.get("last_day"), str) else None
            )
            stocks = meta.get("stocks") if isinstance(meta.get("stocks"), int) else None
            fail = meta.get("fail") if isinstance(meta.get("fail"), int) else None
            validate = meta.get("validate")
            if isinstance(validate, dict) and isinstance(validate.get("mismatch"), int):
                mismatch = int(validate["mismatch"])

    gaps_count: int | None = None
    # 派生层根按 hub 开关裁决：program 读自产 data/hub，legacy 读 BOT 只读区
    gaps_path = config.hub_root() / f"gaps_{as_of_compact}.json"
    if gaps_path.is_file():
        try:
            gaps = json.loads(gaps_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            gaps = None
        if isinstance(gaps, dict) and isinstance(gaps.get("count"), int):
            gaps_count = int(gaps["count"])
    return DataMeta(
        last_day=last_day,
        stocks=stocks,
        fail=fail,
        mismatch=mismatch,
        gaps_count=gaps_count,
    )


def _attachments(
    screen_path: Path,
    detail_path: Path,
    as_of_compact: str,
) -> tuple[Attachment, ...]:
    """组装简报第八节的附件清单（每项实取字节数与 md5）。

    功能：FR-141 要求逐项给字节数 + md5、**必须实取不许估**，
        所以这里对每个文件真读一遍算指纹。清单只收**本命令之前就已存在**的件：
        全量明细、筛选摘要，以及（仅 trader=legacy 时）当日已有的三位交易员复盘稿
        （在只读区，有则收、无则略；trader=program 不读只读区）。
        简报自身与微信版不收——它们的 md5 在第八节写完之前还没定，
        写进去只能写个估数，那正是 FR-141 禁止的。

    参数：
        screen_path: `screen_<d>.json` 路径。
        detail_path: `全量明细_<d>.csv` 路径。
        as_of_compact: 交易日 `YYYYMMDD`，用于拼交易员复盘稿的既有文件名。

    返回：附件元组，至少两项（两个前置件必然存在，否则前面已经报错退出）。

    异常：无（读不动就记 None，渲染层写「未取到」）。

    副作用：只读若干文件。
    """
    items: list[Attachment] = []
    for name, path in (("全量明细", detail_path), ("筛选摘要", screen_path)):
        byte_count, _, digest = file_stats(path)
        items.append(
            Attachment(
                name=name,
                path=_display_path(path),
                byte_count=byte_count,
                md5=digest,
            )
        )
    # 三位交易员的复盘稿由人工/各交易员产出，存在就给指纹；不存在不是缺陷。
    # 只有 trader=legacy 才去只读区找这三份稿；trader=program 下由本程序产出交易员
    # 载荷，不再读 BOT（W7：全 program 运行期不碰 BOT）
    if config.source_of("trader") == "legacy":
        for name, file_name in (
            ("右长复盘稿", f"右侧长期持有_复盘与挂单_{as_of_compact}.md"),
            ("左长复盘稿", f"左侧长期持有_复盘_{as_of_compact}.md"),
            ("右交复盘稿", f"右侧交易员_复盘与挂单_{as_of_compact}.md"),
        ):
            directory = DIRECTORY_NAMES.get(name)
            if not directory:
                continue
            candidate = config.BOT_READONLY_ROOT / directory / "output" / file_name
            if not candidate.is_file():
                continue
            byte_count, _, digest = file_stats(candidate)
            items.append(
                Attachment(
                    name=name,
                    path=str(candidate),
                    byte_count=byte_count,
                    md5=digest,
                )
            )
    return tuple(items)


def _failure_message(self_check: dict[str, str], send_mail: bool, sent: bool) -> str:
    """拼门禁失败的说明（含逐项失败原因）。

    功能：退出码 2 时必须让人一眼看出是哪一项没过；发信未过单独点名，
        因为它不是自检项而是阶段判据。

    参数：
        self_check: 三项自检结果。
        send_mail: 是否要求发信。
        sent: 是否实发成功。

    返回：中文说明。

    异常：无。

    副作用：无。
    """
    bad = [f"{key}={value}" for key, value in self_check.items() if value != "OK"]
    parts = []
    if bad:
        parts.append(f"自检未过：{'；'.join(bad)}")
    if send_mail and not sent:
        parts.append("要求发信但未实发（详见 mail.log）")
    return "；".join(parts) if parts else "门禁未过"


__all__ = ["DIRECTORY_NAMES", "WEEKDAY_NAMES", "run_report"]

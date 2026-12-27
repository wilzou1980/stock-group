"""命令行解析器组装：子命令注册、选项注册、参数错误的出口。

功能：
    把「怎么解析参数」与「参数解析完干什么」分开。本模块只做两件事：
    ①定义子命令名到中文用途的对照表，供 `--help` 与「尚未实现」提示使用；
    ②`build_parser()` 按契约顺序注册 11 个子命令，并用 `set_defaults(handler=...)`
    把每个子命令绑定到 `commands.py` 的处理函数。

    三条贯穿全模块的约定（原 `cli.py` 模块 docstring 的约定原样保留）：

    1. **日期一律在 argparse 的 `type=` 上校验**。放在 handler 里校验的话，
       尚未实现的子命令会先抛 `NotImplementedError`，非法日期就永远测不出来。
    2. **退出码只有 0/1/2/3**（`cli-contracts.md:10-17`）：0 成功、1 用法错误、
       2 数据在但不对、3 数据没到。`2` 与 `3` 必须可区分，混用会让流水线
       判断不出该重跑抓数还是该报警。
    3. **判据型数字不许写死**：`init` 输出的 `tables=N` 由
       `data.db.count_user_tables()` 从 `sqlite_master` 数出来，
       `schema_version=N` 由登记表 `max(version)` 给出。

参数：
    见各子命令的 `--help`；全局 `--db <path>` 覆盖库路径、`--json` 请求
    机器可读输出（本批仅解析并透传，尚未有命令使用）。

返回：无（本模块只提供函数，不执行）。

异常：
    `UsageError`: 任何参数错误（含非法日期、非法交易员标识）都转成这个异常，
    由 `main()` 统一翻成退出码 1。

副作用：无（只构造解析器对象）。

依据：`contracts/cli-contracts.md` 第 0~9 节；`quickstart.md:30-53`。
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import NoReturn

from stockgroup import config
from stockgroup.cli.schema import parse_date
from stockgroup.errors import UsageError

# 子命令名到中文用途的对照，只用于 `--help` 与「尚未实现」的提示文案
SUBCOMMAND_PURPOSE: dict[str, str] = {
    "init": "建库建表（新库第一步）",
    "account": "账户相关操作（当前只有 init 建三账户）",
    "ingest": "把 CSV 灌入 SQLite",
    "collect": "抓行情层数据：日K+快照，落盘并直接灌库",
    "ingest-hub": "批量灌入派生层历史数据",
    "check": "跑十项数据门禁",
    "trader": "单个交易员跑一次决策",
    "settle-buys": "把买入成交计划落库（写 trade/holding/ratchet/stopcount 与现金）",
    "screen": "股票筛选与十判据分档",
    "report": "生成四份产物",
    "run": "一条命令跑完整个流水线",
    "caliber-diff": "比对两个交易日的口径",
    "bench": "性能基准与数据水位",
    "k1": "跑关卡 1 的八条数据入库判据（K1-1~K1-8）",
    "ui": "起本机看板服务（只绑回环 127.0.0.1）",
    "switches": "查看模块开关状态（只读状态出口）",
    "settle-orders": "执行上一交易日挂单计划（判成交、可选落库与写 carry）",
    "build-hub": "自产派生层数据（build-hub 命令）",
    "migrate-history": "历史数据全量迁移（K线/派生层/产物/账本一次性搬入）",
}


class _ArgumentParser(argparse.ArgumentParser):
    """把 argparse 的 `SystemExit(2)` 统一改成项目的用法错误。

    功能：
        argparse 默认在参数非法时直接 `sys.exit(2)`，但本项目里 `2` 的含义是
        「数据在但不对」，用法错误必须是 `1`。覆盖 `error()` 抛 `UsageError`，
        由 `main()` 统一翻成退出码 1，避免两种语义撞在同一个数字上。

    参数：
        同 `argparse.ArgumentParser`。

    返回：无。
    异常：
        `UsageError`：任何参数错误都转成这个异常。
    副作用：无。
    """

    def error(self, message: str) -> NoReturn:
        """把 argparse 的错误消息转成 `UsageError`。

        功能：覆盖父类实现，阻止 argparse 直接退出进程。
        参数：
            message: argparse 生成的英文错误描述。
        返回：无（标注 `NoReturn`，本函数必定抛异常）。
        异常：
            `UsageError`：始终抛出，消息前面补本程序的用法提示。
        副作用：无。
        """
        raise UsageError(f"{message}（用法见 python -m stockgroup --help）")


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    """给子命令挂上全局可用选项 `--db` 与 `--json`。

    功能：
        `cli-contracts.md:4` 要求所有命令都能用 `--db` 覆盖库路径、用 `--json`
        要机器可读输出。用 add_argument 逐个挂而不是 parents，是为了让
        `--help` 里看到的是「必填/可选」对照而不是继承来的分组标题。

    参数：
        parser: 目标子命令解析器。

    返回：无。
    异常：无。
    副作用：向解析器注册两个选项。
    """
    parser.add_argument(
        "--db", metavar="PATH", default=None, help="库文件路径，缺省 data/stockgroup.db"
    )
    parser.add_argument(
        "--json", dest="json_output", action="store_true", help="输出机器可读 JSON"
    )


def _parse_compact_date(text: str) -> date:
    """把 `build-hub` 的日期参数限定为 8 位紧凑写法。

    功能：
        `build-hub` 契约要求 `<YYYYMMDD>` 为 8 位数字且是合法 `date`；
        `parse_date` 同时接受带横线写法，这里先用正则卡死 8 位形状，再交给
        `parse_date` 复用日历合法性校验，非 8 位写法一律退 1。

    参数：
        text: 命令行给出的原始字符串。

    返回：
        解析出的 `datetime.date`。

    异常：
        `UsageError`: 不是 8 位数字，或日历上不存在（如 2 月 30 日）。

    副作用：无（纯函数）。
    """
    raw = str(text).strip()
    if len(raw) != 8 or not raw.isdigit():
        raise UsageError(f"build-hub 的日期只接受 8 位 YYYYMMDD：{text!r}")
    return parse_date(raw)


def build_parser() -> argparse.ArgumentParser:
    """组装完整命令行解析器。

    功能：
        按契约顺序注册全部顶层子命令，每个子命令用
        `set_defaults(handler=...)` 绑定处理函数，由 `main()` 调用。

        处理函数在函数体内延迟导入：`commands.py` 反过来要用本模块的
        `SUBCOMMAND_PURPOSE`，模块级互相导入会形成循环依赖。

    参数：无。
    返回：
        配好子命令的 `_ArgumentParser` 实例。
    异常：无。
    副作用：无（只构造对象）。
    """
    # 延迟导入，避免 parser ↔ commands 的模块级循环依赖
    from stockgroup.cli import commands

    parser = _ArgumentParser(
        prog="python -m stockgroup",
        description="股票投资组流水线：灌数、门禁、三交易员、筛选、报告",
        add_help=True,
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<子命令>")

    init_parser = subparsers.add_parser("init", help=SUBCOMMAND_PURPOSE["init"])
    _add_common_options(init_parser)
    init_parser.set_defaults(handler=commands.cmd_init)

    account_parser = subparsers.add_parser(
        "account", help=SUBCOMMAND_PURPOSE["account"]
    )
    account_sub = account_parser.add_subparsers(
        dest="account_command", metavar="<子命令>"
    )
    account_init = account_sub.add_parser("init", help="建三个账户，本金各 20 万")
    # 日期用 type=parse_date：非法日期在解析阶段就以退出码 1 结束
    account_init.add_argument(
        "as_of", metavar="<YYYY-MM-DD>", type=parse_date, help="建账日期"
    )
    _add_common_options(account_init)
    account_init.set_defaults(handler=commands.cmd_account_init)

    ingest_parser = subparsers.add_parser("ingest", help=SUBCOMMAND_PURPOSE["ingest"])
    ingest_parser.add_argument(
        "as_of", metavar="<YYYY-MM-DD>", nargs="?", type=parse_date, default=None
    )
    ingest_parser.add_argument("--full", action="store_true", help="只灌当日全量")
    ingest_parser.add_argument(
        "--all",
        dest="all_dates",
        action="store_true",
        help="历史全量迁移（与日期互斥）",
    )
    _add_common_options(ingest_parser)
    ingest_parser.set_defaults(handler=commands.cmd_ingest)

    collect_parser = subparsers.add_parser(
        "collect", help=SUBCOMMAND_PURPOSE["collect"]
    )
    # 日期用 type=parse_date：非法日期在解析阶段就以退出码 1 结束
    collect_parser.add_argument(
        "as_of", metavar="<YYYY-MM-DD>", type=parse_date, help="采集到哪一天"
    )
    collect_parser.add_argument(
        "--workers",
        type=int,
        default=16,
        metavar="N",
        help="并发数，2~32，缺省 16（超 32 会被腾讯限流）",
    )
    collect_parser.add_argument(
        "--out",
        metavar="DIR",
        default=None,
        help="落盘目录，缺省 data/collect/（P-01 未拍板前的默认值）",
    )
    _add_common_options(collect_parser)
    collect_parser.set_defaults(handler=commands.cmd_collect)

    hub_parser = subparsers.add_parser(
        "ingest-hub", help=SUBCOMMAND_PURPOSE["ingest-hub"]
    )
    hub_parser.add_argument(
        "--from", dest="date_from", type=parse_date, required=True, metavar="<YYYYMMDD>"
    )
    hub_parser.add_argument(
        "--to", dest="date_to", type=parse_date, required=True, metavar="<YYYYMMDD>"
    )
    # 契约 §命令 11「双库前提」：派生层数据落 data/stockgroup_hub.db（config.HUB_DB_PATH），
    # 与行情层库分开存。单独挂而不并进 _add_common_options：其余命令的 --db 一律指行情层库，
    # 只有本命令历史上拿 --db 当灌库目标，故那条兼容语义只留在本命令（见 cmd_ingest_hub）
    hub_parser.add_argument(
        "--hub-db",
        dest="hub_db",
        metavar="PATH",
        default=None,
        help="派生层库路径，缺省 data/stockgroup_hub.db；未给时退回 --db 指定的库",
    )
    _add_common_options(hub_parser)
    hub_parser.set_defaults(handler=commands.cmd_ingest_hub)

    check_parser = subparsers.add_parser("check", help=SUBCOMMAND_PURPOSE["check"])
    check_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    _add_common_options(check_parser)
    check_parser.set_defaults(handler=commands.cmd_check)

    trader_parser = subparsers.add_parser("trader", help=SUBCOMMAND_PURPOSE["trader"])
    trader_parser.add_argument(
        "trader_id", metavar="<trader_id>", choices=list(config.ACCOUNT_IDS)
    )
    trader_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    # 契约 `ledger-write-contracts.md` §八：缺省 false，不加时行为与只读复盘完全一致，
    # 一行都不写；防误靠「缺省 false」+「只落已定价卖出决策」两条，不做交互二次确认
    trader_parser.add_argument(
        "--commit",
        dest="commit",
        action="store_true",
        default=False,
        help="把当日已定价的卖出决策落库（写 trade/holding/ratchet/stopcount 与现金）；默认 false 防误操作",
    )
    _add_common_options(trader_parser)
    trader_parser.set_defaults(handler=commands.cmd_trader)

    # 契约 `ledger-write-contracts.md` §2.3.1（P-4 正文）：买入落库走独立子命令，
    # 不塞进 `trader --commit`——买入计划的输入是 `--plan` 文件，读文件在 CLI 层做，
    # 落库段（`account/settle_buys.py`）只收 `list[dict]`，分层铁律不破
    settle_buys_parser = subparsers.add_parser(
        "settle-buys", help=SUBCOMMAND_PURPOSE["settle-buys"]
    )
    settle_buys_parser.add_argument(
        "trader_id", metavar="<trader_id>", choices=list(config.ACCOUNT_IDS)
    )
    settle_buys_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    settle_buys_parser.add_argument(
        "--plan",
        dest="plan",
        metavar="PATH",
        required=True,
        default=None,
        help="买入计划 JSON 文件（顶层是数组，元素为 plan_buy 的原样返回）",
    )
    # 与 `trader --commit` 同语义：缺省 false，不加只打印「打算写什么」，一行都不写
    settle_buys_parser.add_argument(
        "--commit",
        dest="commit",
        action="store_true",
        default=False,
        help="把买入计划落库（写 trade/holding/ratchet/stopcount 与现金）；默认 false 防误操作",
    )
    _add_common_options(settle_buys_parser)
    settle_buys_parser.set_defaults(handler=commands.cmd_settle_buys)

    screen_parser = subparsers.add_parser("screen", help=SUBCOMMAND_PURPOSE["screen"])
    screen_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    # 契约 §九：默认写 data/outputs/<d>/，--detail-csv 额外落一份到指定路径
    screen_parser.add_argument(
        "--detail-csv",
        dest="detail_csv",
        metavar="PATH",
        default=None,
        help="额外把逐只明细写到该路径（默认已写 data/outputs/<日期>/ 下的全量明细）",
    )
    _add_common_options(screen_parser)
    screen_parser.set_defaults(handler=commands.cmd_screen)

    report_parser = subparsers.add_parser("report", help=SUBCOMMAND_PURPOSE["report"])
    report_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    report_parser.add_argument(
        "--send-mail", dest="send_mail", action="store_true", help="实发邮件"
    )
    _add_common_options(report_parser)
    report_parser.set_defaults(handler=commands.cmd_report)

    run_parser = subparsers.add_parser("run", help=SUBCOMMAND_PURPOSE["run"])
    run_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    run_parser.add_argument(
        "--send-mail", dest="send_mail", action="store_true", help="实发邮件"
    )
    run_parser.add_argument(
        "--force", action="store_true", help="跳过当日已完成标记，不跳门禁"
    )
    # 契约 `cli-contracts.md` §9.0.2：缺省 false，不加时整轮行为与只读复盘逐字节一致，
    # 一行都不写；加时才把交易员阶段产出的已定价卖出决策落库（转调 `trader_run._commit_sells`）
    run_parser.add_argument(
        "--commit",
        dest="commit",
        action="store_true",
        default=False,
        help="把当日已定价的卖出决策落库（写 trade/holding/ratchet/stopcount 与现金）；默认 false 防误操作",
    )
    _add_common_options(run_parser)
    run_parser.set_defaults(handler=commands.cmd_run)

    diff_parser = subparsers.add_parser(
        "caliber-diff", help=SUBCOMMAND_PURPOSE["caliber-diff"]
    )
    diff_parser.add_argument("date_left", metavar="<YYYY-MM-DD>", type=parse_date)
    diff_parser.add_argument("date_right", metavar="<YYYY-MM-DD>", type=parse_date)
    _add_common_options(diff_parser)
    diff_parser.set_defaults(handler=commands.cmd_caliber_diff)

    bench_parser = subparsers.add_parser("bench", help=SUBCOMMAND_PURPOSE["bench"])
    # 契约 §命令 11 前提 3：灌库耗时默认 SKIP，只有显式给本开关才在临时库真测
    bench_parser.add_argument(
        "--with-ingest",
        dest="with_ingest",
        action="store_true",
        help="在临时库上真测全量灌库耗时（绝不在生产库上重灌）",
    )
    # 契约 §命令 11「双库前提」：B-1b 与 B-8 查派生层库，缺省取 config.HUB_DB_PATH。
    # 单独挂而不并进 _add_common_options：其他命令当前不判派生层库，共用会让
    # --help 里冒出对它们无意义的选项
    bench_parser.add_argument(
        "--hub-db",
        dest="hub_db",
        metavar="PATH",
        default=None,
        help="派生层库路径，缺省 data/stockgroup_hub.db（B-1b 与 B-8 查它）",
    )
    _add_common_options(bench_parser)
    bench_parser.set_defaults(handler=commands.cmd_bench)

    k1_parser = subparsers.add_parser("k1", help=SUBCOMMAND_PURPOSE["k1"])
    # 源目录单独挂而不并进 _add_common_options：其余命令的行情层根目录经
    # config.trade_data_root() 裁决，只有 K1 需要按替换顺序表 §3.1.2 显式拿
    # 两个变异库的源做反例自检
    k1_parser.add_argument(
        "--src",
        dest="src",
        metavar="PATH",
        default=None,
        help="行情源目录，缺省取行情层根目录（program=data/collect，legacy=config.TRADE_DATA_DIR）（只读，不会写入）",
    )
    # 契约 §3.1.1 要求 K1-5/K1-7 真灌库；实测会在 tmp/ 下建临时库连灌两遍全量，
    # 本开关供「只核前六条」的场合跳过它
    k1_parser.add_argument(
        "--no-ingest",
        dest="no_ingest",
        action="store_true",
        default=False,
        help="跳过 K1-5/K1-7 的灌库实测（这两条改记 WARN 并写明未测原因）",
    )
    _add_common_options(k1_parser)
    k1_parser.set_defaults(handler=commands.cmd_k1)

    # 契约命令 13（§13.1）：只暴露 --port 与 --quiet 两个参数，
    # 不许加 --host/--bind/--allow-remote（只绑回环 127.0.0.1 是宪章第五条硬约束）
    from stockgroup.ui import DEFAULT_PORT

    ui_parser = subparsers.add_parser("ui", help=SUBCOMMAND_PURPOSE["ui"])
    ui_parser.add_argument(
        "--port",
        dest="port",
        type=int,
        default=DEFAULT_PORT,
        help=f"监听端口，默认 {DEFAULT_PORT}；0 表示由系统分配空闲端口",
    )
    ui_parser.add_argument(
        "--quiet",
        dest="quiet",
        action="store_true",
        default=False,
        help="关闭逐请求访问日志",
    )
    ui_parser.set_defaults(handler=commands.cmd_ui)

    # 契约命令 14（§14.1）：只接受 --json 一个参数，不挂 --db，
    # 也不接受 --set/--write/--module/--force 等写开关参数
    switches_parser = subparsers.add_parser(
        "switches", help=SUBCOMMAND_PURPOSE["switches"]
    )
    switches_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="输出机器可读 JSON（契约 §14.3）",
    )
    switches_parser.set_defaults(handler=commands.cmd_switches)

    # 契约命令 15（§15.1）：只接受 trader_id / 执行日 / --db / --json / --commit 五个位置
    # 与选项，不许加 --force/--allow-duplicate/--max-days/--price 之类开关
    settle_orders_parser = subparsers.add_parser(
        "settle-orders", help=SUBCOMMAND_PURPOSE["settle-orders"]
    )
    settle_orders_parser.add_argument(
        "trader_id", metavar="<trader_id>", choices=list(config.ACCOUNT_IDS)
    )
    # 执行日（判成交那一天），不是挂单日；两种书写格式由 parse_date 归一化
    settle_orders_parser.add_argument("as_of", metavar="<YYYY-MM-DD>", type=parse_date)
    settle_orders_parser.add_argument(
        "--commit",
        dest="commit",
        action="store_true",
        default=False,
        help="把当日已成交挂单落库并写 carry 文件；缺省 false 只判不写",
    )
    _add_common_options(settle_orders_parser)
    settle_orders_parser.set_defaults(handler=commands.cmd_settle_orders)

    # 派生层自产（设计 §1.2）：日期只收 8 位紧凑写法；其余选项按契约逐项注册
    build_hub_parser = subparsers.add_parser(
        "build-hub", help=SUBCOMMAND_PURPOSE["build-hub"]
    )
    build_hub_parser.add_argument(
        "as_of",
        metavar="<YYYYMMDD>",
        type=_parse_compact_date,
        help="目标交易日（8 位数字）",
    )
    build_hub_parser.add_argument(
        "--out",
        metavar="DIR",
        default=None,
        help="输出根，缺省 data/hub（config.DATA_HUB_BUILT_DIR）",
    )
    build_hub_parser.add_argument(
        "--src",
        metavar="DIR",
        default=None,
        help="行情层输入根，缺省 data/collect（config.COLLECT_OUT_DIR）",
    )
    build_hub_parser.add_argument(
        "--only", metavar="a,b", default=None, help="只跑这些数据集键（逗号分隔）"
    )
    build_hub_parser.add_argument(
        "--skip", metavar="a,b", default=None, help="跳过这些数据集键（逗号分隔）"
    )
    build_hub_parser.add_argument(
        "--workers", type=int, default=16, metavar="N", help="并发数，缺省 16，必须为正"
    )
    _add_common_options(build_hub_parser)
    build_hub_parser.set_defaults(handler=commands.cmd_build_hub)

    # 历史数据全量迁移：四段可单跑，源目录必填（本仓库不内置外部只读区路径）
    from stockgroup.data.migrate_history import HUB_FROM, HUB_TO, SECTIONS

    migrate_parser = subparsers.add_parser(
        "migrate-history", help=SUBCOMMAND_PURPOSE["migrate-history"]
    )
    migrate_parser.add_argument(
        "--trade-src",
        metavar="DIR",
        required=True,
        help="K 线源根（含 daily/etf/index 三子目录）",
    )
    migrate_parser.add_argument(
        "--hub-src", metavar="DIR", required=True, help="派生层源根（data_hub）"
    )
    migrate_parser.add_argument(
        "--group-src",
        metavar="DIR",
        required=True,
        help="股票投资组根目录（复盘/简报/筛选产物）",
    )
    migrate_parser.add_argument(
        "--from",
        dest="date_from",
        metavar="<YYYY-MM-DD>",
        type=parse_date,
        default=HUB_FROM,
        help=f"派生层灌库起始日，缺省 {HUB_FROM.isoformat()}",
    )
    migrate_parser.add_argument(
        "--to",
        dest="date_to",
        metavar="<YYYY-MM-DD>",
        type=parse_date,
        default=HUB_TO,
        help=f"截止日（派生层/账本），缺省 {HUB_TO.isoformat()}",
    )
    migrate_parser.add_argument(
        "--section",
        dest="sections",
        action="append",
        choices=list(SECTIONS),
        default=None,
        help="只跑指定分段，可重复；缺省全跑",
    )
    migrate_parser.add_argument(
        "--dry-run", dest="dry_run", action="store_true", help="只统计不写库不落盘"
    )
    migrate_parser.add_argument(
        "--hub-db",
        metavar="PATH",
        default=None,
        help="派生层库路径，缺省 data/stockgroup_hub.db",
    )
    _add_common_options(migrate_parser)
    migrate_parser.set_defaults(handler=commands.cmd_migrate_history)

    return parser

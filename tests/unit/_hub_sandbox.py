"""派生层沙箱：造一份可控的最小派生层与最小行情库，供筛选/门禁用例共用。

功能：
    `screen` 的回归用例需要「某一天有完整当日份」的派生层。真实 `data/hub`
    只有 `build-hub` 真跑过的那几天，`screen 2026-12-03` 这类历史日永远没有
    当日份；`hub` 开关切到 program 后，指向只读镜像的旧用例就会随「本机建过
    哪几天」红绿漂移。本模块用 12 只票造一份最小但完整的派生层，并把每只票
    的期望档位写成显式表，用例只断言「代码算出来的 == 表里写的」。

参数：见 `build_sandbox`。
返回：见 `build_sandbox`。
异常：造数失败即抛 `OSError` / `sqlite3.Error`。
副作用：在 `data/tmp/hub_sandbox/<uuid12>/` 下建 CSV 与 sqlite 库，`with`
    退出时整体删除。为什么不落系统临时区：沙箱 ACL 会让
    `tmp_path` 写入报 `PermissionError`（见 `tests/unit/test_ingest_store.py`）。
"""

from __future__ import annotations

import contextlib
import shutil
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from stockgroup.data import contracts, db, port_impl
from stockgroup.data.port_impl import HubDataPort
from stockgroup.screener.types import M1_FULL, M1_LITE, M1_NONE

# 本文件所在仓库根：tests/unit/_hub_sandbox.py → 上三级
PROJECT_ROOT = Path(__file__).resolve().parents[2]
# 夹具根目录；必须在 data/tmp 下，系统临时区会被沙箱 ACL 拒
CASE_ROOT = PROJECT_ROOT / "data" / "tmp" / "hub_sandbox"
# 两天截止日：同一套池与日 K，只让资金流在这两天不同，用来证明「按日取当日份」
DAY_A = "2026-12-03"
DAY_B = "2026-12-04"
# 日 K 根数：要比 52 周窗口 250 多，保证两天都能取满 250 根
BAR_DAYS = 260
# 每根日 K 的成交量（手），各形态共用
BAR_VOL = 10000
# 日 K 行的创建/更新时刻（UTC），固定值便于断言与复现
BAR_STAMP = "2026-12-26 00:00:00"


@dataclass(frozen=True)
class Stock:
    """一只沙箱票的完整输入：池行、收盘快照、财务、两日资金流与日 K 形态。"""

    # 6 位代码
    code: str
    # 股票名称
    name: str
    # 市场：sz / sh
    market: str
    # 板块：深主板 / 沪主板 / 创业板
    board: str
    # ST 标记：'1' 为 ST，不可交易
    st: str = "0"
    # 退市整理标记：'0' 为正常
    delist_phase: str = "0"
    # 收盘价（元）
    last: str = "10.00"
    # 昨收（元）
    prev_close: str = "9.90"
    # 开盘价（元）
    open: str = "9.95"
    # 最高价（元）
    high: str = "10.05"
    # 最低价（元）
    low: str = "9.85"
    # 成交量（手）
    vol: str = "100000"
    # 成交额（元）
    amount: str = "1000000.00"
    # 换手率（%）
    turnover_rate: str = "3.00"
    # 量比
    vol_ratio: str = "1.20"
    # 振幅（%）
    amplitude: str = "4.00"
    # 流通市值（元）
    float_mv: str = "1000000000.00"
    # 总市值（元）
    total_mv: str = "2000000000.00"
    # 市净率
    pb: str = "1.50"
    # 是否停牌：'1' 为停牌
    is_suspended: str = "0"
    # F1：扣非净利润（元，正数为达标）
    np_kcf_ytd: str = "1000.00"
    # F2 左半：单季扣非净利润（元，并入 derived_latest）
    deduct_q: str = "500.00"
    # F2 右半：单季扣非同比（小数，并入 derived_latest）
    deduct_qoq: str = "0.20"
    # F3：加权 ROE（%）
    roe_w: str = "12.00"
    # F4 左半：现金流/净利润（小数）
    cf_to_np: str = "0.80"
    # F4 右半：该比值状态文案，'正常' 才算可判
    cf_to_np_status: str = "正常"
    # 日 K 形态：up 递增 / down 递减 / dip 先升后回落
    shape: str = "up"
    # 12-03 的资金流列值；None 表示当日根本没有这一行
    flow_a: dict[str, str] | None = None
    # 12-04 的资金流列值；None 表示当日根本没有这一行
    flow_b: dict[str, str] | None = None


@dataclass(frozen=True)
class Expectation:
    """一只票在某一天的期望结果，逐项与 `StockJudgement` 对应。"""

    # 主口径档位
    tier_main: str
    # 对照口径档位
    tier_east: str
    # M1 取源模式：full / lite / none
    mode: str
    # mode 为 none 时的成因：suspended / no_source / None
    none_cause: str | None = None
    # 涨跌停：up / down / None
    limit: str | None = None


@dataclass(frozen=True)
class Sandbox:
    """造好的沙箱句柄。"""

    # 本次夹具根目录
    root: Path
    # 派生层根（当日份 CSV 都在它下面）
    hub: Path
    # 行情库路径（只有 bar 表有数据）
    db_path: Path

    def port(self) -> HubDataPort:
        """造一个只读本沙箱的派生层端口。"""
        return HubDataPort(self.db_path, hub_dir=self.hub)


def _flow_row(code: str, day: str, values: dict[str, str] | None) -> dict[str, str]:
    """把一只票当日的资金流列值补成完整 21 列。"""
    row = {name: "" for name in contracts.MONEYFLOW_COLUMNS}
    row.update({"code": code, "name": "", "flow_last_date": day})
    if values:
        row.update(values)
    return row


def _flow_a_positive() -> dict[str, str]:
    """主口径 full 模式的资金流：东财三项全正 + Wind 20 日净额。"""
    return {
        "main_net": "100.00",
        "main_net_5d": "200.00",
        "main_net_20d": "300.00",
        "wind_main_net_20d": "400.00",
    }


def _flow_no_wind() -> dict[str, str]:
    """没有 Wind 20 日净额的资金流：wind 列空 → 按新口径为 none/no_source。

    功能：lite 口径已于 2026-12-31 取消，此夹具留作「Wind 缺失且无停牌」样本，
        其余四列填成正数，验证 M1 不可判时整只落 D（Wind 有值日不设阈值）。
    """
    return {
        "main_net": "100.00",
        "main_net_5d": "200.00",
        "main_net_20d": "300.00",
        "wind_main_net_20d": "",
    }


# 12 只票：10 只可交易（进可交易池）+ 1 只 ST + 1 只退市整理（不进池）。
# 期望表与它们是同一份来源，改了输入必须同步改 EXPECTED，否则用例会红。
STOCKS: tuple[Stock, ...] = (
    # 12-03 full；12-04 无 Wind 20 日净额 → none/no_source（M1 不可判）→ D
    Stock(
        code="000001",
        name="沙箱甲",
        market="sz",
        board="深主板",
        last="11.59",
        prev_close="11.57",
        open="11.58",
        high="11.64",
        low="11.54",
        flow_a=_flow_a_positive(),
        flow_b=_flow_no_wind(),
    ),
    # 12-03 有资金流且 P 只过 P3 → B；12-04 整行没有 → none/no_source 且 D
    Stock(
        code="000002",
        name="沙箱乙",
        market="sz",
        board="深主板",
        last="9.58",
        prev_close="9.60",
        open="9.59",
        high="9.63",
        low="9.53",
        shape="dip",
        flow_a=_flow_a_positive(),
        flow_b=None,
    ),
    # 东财 20 日正、当日主力净额为负 → M1 不过、M 过 2 项；P 全不过 → C
    Stock(
        code="000003",
        name="沙箱丙",
        market="sz",
        board="深主板",
        last="8.12",
        prev_close="8.14",
        open="8.13",
        high="8.17",
        low="8.07",
        shape="down",
        flow_a={
            "main_net": "-100.00",
            "main_net_5d": "200.00",
            "main_net_20d": "300.00",
            "wind_main_net_20d": "",
        },
        flow_b={
            "main_net": "-100.00",
            "main_net_5d": "200.00",
            "main_net_20d": "300.00",
            "wind_main_net_20d": "",
        },
    ),
    # F2 单季扣非为负 → F 不全过 → D（其余全过也不改档）
    Stock(
        code="000004",
        name="沙箱丁",
        market="sz",
        board="深主板",
        last="11.59",
        prev_close="11.57",
        open="11.58",
        high="11.64",
        low="11.54",
        deduct_q="-500.00",
        flow_a=_flow_a_positive(),
        flow_b=_flow_a_positive(),
    ),
    # 创业板：主口径 M1 用 Wind（正）→ A；对照口径东财 20 日为负 → B
    Stock(
        code="300001",
        name="沙箱戊",
        market="sz",
        board="创业板",
        last="11.59",
        prev_close="11.57",
        open="11.58",
        high="11.64",
        low="11.54",
        flow_a={
            "main_net": "100.00",
            "main_net_5d": "200.00",
            "main_net_20d": "-300.00",
            "wind_main_net_20d": "400.00",
        },
        flow_b={
            "main_net": "100.00",
            "main_net_5d": "200.00",
            "main_net_20d": "-300.00",
            "wind_main_net_20d": "400.00",
        },
    ),
    # 当日主力净额列为空 → M1 不可判（None）→ D，且 missing 记 main_net
    Stock(
        code="000006",
        name="沙箱己",
        market="sz",
        board="深主板",
        last="11.59",
        prev_close="11.57",
        open="11.58",
        high="11.64",
        low="11.54",
        flow_a={
            "main_net": "",
            "main_net_5d": "200.00",
            "main_net_20d": "300.00",
            "wind_main_net_20d": "",
        },
        flow_b={
            "main_net": "",
            "main_net_5d": "200.00",
            "main_net_20d": "300.00",
            "wind_main_net_20d": "",
        },
    ),
    # 停牌：none/suspended，M1 None → D；快照四价全等且不触涨跌停
    Stock(
        code="000007",
        name="沙箱庚",
        market="sz",
        board="深主板",
        last="10.00",
        prev_close="10.00",
        open="10.00",
        high="10.00",
        low="10.00",
        is_suspended="1",
        flow_a=None,
        flow_b=None,
    ),
    # 资金流行存在但各列全空 → none/no_source，M1 None → D
    Stock(
        code="000008",
        name="沙箱辛",
        market="sz",
        board="深主板",
        last="11.59",
        prev_close="11.57",
        open="11.58",
        high="11.64",
        low="11.54",
        flow_a={},
        flow_b={},
    ),
    # 沪主板涨停：昨收 10.00 → 涨停价 11.00，last == high == 11.00
    # M 全过但 P 全不过（down 形态）→ C
    Stock(
        code="600001",
        name="沙箱壬",
        market="sh",
        board="沪主板",
        last="11.00",
        prev_close="10.00",
        open="10.90",
        high="11.00",
        low="10.80",
        shape="down",
        flow_a=_flow_a_positive(),
        flow_b=_flow_a_positive(),
    ),
    # 创业板跌停：昨收 10.00 → 跌停价 8.00，last == low == 8.00
    # 量比 0.5、换手 0.5% → M 只过 M1 一项 → D
    Stock(
        code="300002",
        name="沙箱癸",
        market="sz",
        board="创业板",
        last="8.00",
        prev_close="10.00",
        open="8.10",
        high="8.30",
        low="8.00",
        vol_ratio="0.50",
        turnover_rate="0.50",
        shape="down",
        flow_a=_flow_a_positive(),
        flow_b=_flow_a_positive(),
    ),
    # ST：池里保留 st=1，可交易池过滤掉
    Stock(
        code="000011",
        name="沙箱ST",
        market="sz",
        board="深主板",
        st="1",
        flow_a=_flow_a_positive(),
        flow_b=_flow_a_positive(),
    ),
    # 退市整理：delist_phase=1，可交易池过滤掉
    Stock(
        code="000012",
        name="沙箱退",
        market="sz",
        board="深主板",
        delist_phase="1",
        flow_a=_flow_a_positive(),
        flow_b=_flow_a_positive(),
    ),
)

# 逐票期望：先写每只票，再由图推聚合数，避免手写聚合与逐票不一致
EXPECTED: dict[str, dict[str, Expectation]] = {
    DAY_A: {
        "000001": Expectation("A", "A", M1_FULL),
        "000002": Expectation("B", "B", M1_FULL),
        # Wind 20 日净额列为空 → none/no_source：主口径 M1 不可判 → D；
        # 对照口径（东财 20 日正）仍为 C
        "000003": Expectation("D", "C", M1_NONE, none_cause="no_source"),
        # 000004 的 mode 仍是 full（资金流齐全），只是 F 不全 → D
        "000004": Expectation("D", "D", M1_FULL),
        "300001": Expectation("A", "B", M1_FULL),
        "000006": Expectation("D", "D", M1_NONE, none_cause="no_source"),
        "000007": Expectation("D", "D", M1_NONE, none_cause="suspended"),
        "000008": Expectation("D", "D", M1_NONE, none_cause="no_source"),
        "600001": Expectation("C", "C", M1_FULL, limit="up"),
        "300002": Expectation("D", "D", M1_FULL, limit="down"),
    },
    DAY_B: {
        # 当日 Wind 20 日净额空 → none/no_source：主口径落 D（对照口径仍 A）
        "000001": Expectation("D", "A", M1_NONE, none_cause="no_source"),
        "000002": Expectation("D", "D", M1_NONE, none_cause="no_source"),
        # 对照口径东财 20 日正 → C；主口径 M1 不可判 → D
        "000003": Expectation("D", "C", M1_NONE, none_cause="no_source"),
        "000004": Expectation("D", "D", M1_FULL),
        "300001": Expectation("A", "B", M1_FULL),
        "000006": Expectation("D", "D", M1_NONE, none_cause="no_source"),
        "000007": Expectation("D", "D", M1_NONE, none_cause="suspended"),
        "000008": Expectation("D", "D", M1_NONE, none_cause="no_source"),
        "600001": Expectation("C", "C", M1_FULL, limit="up"),
        "300002": Expectation("D", "D", M1_FULL, limit="down"),
    },
}


def expected_summary(day: str) -> dict[str, int]:
    """由图推某天的聚合期望：两套四档、m1_mode 三支与两条 none 成因、涨跌停数。"""
    rows = EXPECTED[day]
    summary: dict[str, Any] = {
        "pool": len(rows),
        "main_a": 0,
        "main_b": 0,
        "main_c": 0,
        "main_d": 0,
        "east_a": 0,
        "east_b": 0,
        "east_c": 0,
        "east_d": 0,
        "mode_full": 0,
        "mode_lite": 0,
        "mode_none": 0,
        "none_suspended": 0,
        "none_no_source": 0,
        "limit_up": 0,
        "limit_down": 0,
    }
    for exp in rows.values():
        summary[f"main_{exp.tier_main.lower()}"] += 1
        summary[f"east_{exp.tier_east.lower()}"] += 1
        if exp.mode == M1_FULL:
            summary["mode_full"] += 1
        elif exp.mode == M1_LITE:
            raise AssertionError(
                f"{M1_LITE} 口径 2026-12-31 已取消，期望表不得再写该模式"
            )
        elif exp.mode == M1_NONE:
            summary["mode_none"] += 1
            if exp.none_cause == "suspended":
                summary["none_suspended"] += 1
            elif exp.none_cause == "no_source":
                summary["none_no_source"] += 1
        else:
            raise AssertionError(f"未知 m1_mode={exp.mode!r}")
        if exp.limit == "up":
            summary["limit_up"] += 1
        elif exp.limit == "down":
            summary["limit_down"] += 1
    return summary


def _shape_closes(shape: str) -> list[int]:
    """按形态生成 260 根日 K 的收盘价（分），递增/递减/先升后回落。"""
    closes: list[int] = []
    for index in range(BAR_DAYS):
        if shape == "up":
            closes.append(900 + index)
        elif shape == "down":
            closes.append(1200 - (index * 3) // 2)
        elif shape == "dip":
            if index < 240:
                closes.append(800 + (index * 3) // 2)
            else:
                closes.append(1158 - (index - 239) * 10)
        else:
            raise ValueError(f"未知日 K 形态：{shape}")
    return closes


def _trading_days() -> list[str]:
    """从 DAY_B 往前取 260 个工作日（跳过周六周日），升序返回。"""
    days: list[str] = []
    cursor = date.fromisoformat(DAY_B)
    while len(days) < BAR_DAYS:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    days.reverse()
    return days


def _write_csv(
    path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]
) -> None:
    """按契约列序写一份 UTF-8/LF CSV，缺列补空串。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [",".join(columns)]
    for row in rows:
        lines.append(",".join(str(row.get(name, "")) for name in columns))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _snapshot_row(stock: Stock) -> dict[str, str]:
    """把 Stock 的快照字段收成一行 16 列。"""
    return {
        "code": stock.code,
        "name": stock.name,
        "last": stock.last,
        "prev_close": stock.prev_close,
        "open": stock.open,
        "high": stock.high,
        "low": stock.low,
        "vol": stock.vol,
        "amount": stock.amount,
        "turnover_rate": stock.turnover_rate,
        "vol_ratio": stock.vol_ratio,
        "amplitude": stock.amplitude,
        "float_mv": stock.float_mv,
        "total_mv": stock.total_mv,
        "pb": stock.pb,
        "is_suspended": stock.is_suspended,
    }


def _indicators_row(stock: Stock) -> dict[str, str]:
    """把 Stock 的财务字段收成一行 33 列，未用列留 0。"""
    row = {name: "0" for name in contracts.INDICATORS_COLUMNS}
    row.update(
        {
            "code": stock.code,
            "name": stock.name,
            "report_date": "2026-09-30",
            "report_name": "三季报",
            "np_kcf_ytd": stock.np_kcf_ytd,
            "roe_w": stock.roe_w,
            "cf_to_np": stock.cf_to_np,
            "cf_to_np_status": stock.cf_to_np_status,
        }
    )
    return row


def _derived_row(stock: Stock) -> dict[str, str]:
    """把 Stock 的单季字段收成一行 16 列，未用列留 0。"""
    row = {name: "0" for name in port_impl.DERIVED_COLUMNS}
    row.update(
        {
            "code": stock.code,
            "name": stock.name,
            "period": "2026Q3",
            "deduct_q": stock.deduct_q,
            "deduct_qoq": stock.deduct_qoq,
        }
    )
    return row


def _write_bars(root: Path) -> Path:
    """建最小行情库并灌 10 只可交易票的日 K，返回库路径。"""
    db_path = root / "bars.db"
    days = _trading_days()
    conn = db.connect(str(db_path))
    try:
        db.apply_migrations(conn)
        rows: list[tuple[str, str, str, int, int, int, int, int, str, str]] = []
        for stock in STOCKS:
            if stock.st != "0" or stock.delist_phase != "0":
                continue
            closes = _shape_closes(stock.shape)
            for day, close in zip(days, closes):
                rows.append(
                    (
                        stock.code,
                        "daily",
                        day,
                        close - 2,
                        close + 3,
                        close - 3,
                        close,
                        BAR_VOL,
                        BAR_STAMP,
                        BAR_STAMP,
                    )
                )
        with db.transaction(conn):
            conn.executemany(
                "INSERT INTO bar (code, kind, trade_date, open_cents, high_cents,"
                " low_cents, close_cents, vol, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
    finally:
        conn.close()
    return db_path


def _write_hub(hub: Path) -> None:
    """写两日派生层：池、快照、资金流、一份财务与一份派生指标。"""
    pool_rows = [
        {
            "code": stock.code,
            "name": stock.name,
            "market": stock.market,
            "board": stock.board,
            "st": stock.st,
            "delist_phase": stock.delist_phase,
        }
        for stock in STOCKS
    ]
    for day in (DAY_A, DAY_B):
        compact = day.replace("-", "")
        _write_csv(
            hub / port_impl.POOL_SUBDIR / f"{port_impl.POOL_PREFIX}{compact}.csv",
            contracts.UNIVERSE_DAILY_COLUMNS,
            pool_rows,
        )
        _write_csv(
            hub
            / port_impl.SNAPSHOT_SUBDIR
            / f"{port_impl.SNAPSHOT_PREFIX}{compact}.csv",
            contracts.SNAPSHOT_COLUMNS,
            [_snapshot_row(stock) for stock in STOCKS],
        )
        flow_rows = []
        for stock in STOCKS:
            values = stock.flow_a if day == DAY_A else stock.flow_b
            if values is None:
                continue
            flow_rows.append(_flow_row(stock.code, day, values))
        _write_csv(
            hub
            / port_impl.MONEYFLOW_SUBDIR
            / f"{port_impl.MONEYFLOW_PREFIX}{compact}.csv",
            contracts.MONEYFLOW_COLUMNS,
            flow_rows,
        )
    _write_csv(
        hub / port_impl.INDICATORS_SUBDIR / "indicators_20261201.csv",
        contracts.INDICATORS_COLUMNS,
        [_indicators_row(stock) for stock in STOCKS],
    )
    _write_csv(
        hub / port_impl.DERIVED_SUBDIR / port_impl.DERIVED_LATEST_FILE,
        port_impl.DERIVED_COLUMNS,
        [_derived_row(stock) for stock in STOCKS],
    )


@contextlib.contextmanager
def build_sandbox() -> Iterator[Sandbox]:
    """造一套沙箱派生层与行情库，退出时删除。

    功能：
        每次调用用独立 uuid 目录，避免并发用例互相覆盖；`bar` 表灌 10 只
        可交易票各 260 根日 K，派生层写两天（DAY_A / DAY_B）当日份。

    参数：无。
    返回：`Sandbox`（hub 根、库路径、`port()`）。
    异常：造数失败即抛 `OSError` / `sqlite3.Error`。
    副作用：`data/tmp/hub_sandbox/<uuid12>/` 下建文件，退出即删。
    """
    root = CASE_ROOT / uuid.uuid4().hex[:12]
    hub = root / "hub"
    try:
        db_path = _write_bars(root)
        _write_hub(hub)
        yield Sandbox(root=root, hub=hub, db_path=db_path)
    finally:
        shutil.rmtree(root, ignore_errors=True)

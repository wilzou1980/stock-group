"""止损三条结构线的取价规则（从 `base.py` 拆出，避免单文件超 600 行）。

功能：
    甲判定要求「止损价 / 颈线 / 吊灯线」三条线**各自独立计数**，因此每条线都要拿到
    属于自己的线价。三条线各有来源：止损价与颈线都落在 `holding` 表（颈线自
    2026-12-07 起有 `neckline_cents` 承接字段，见迁移 `005_给持仓加颈线价.sql`），
    吊灯线来自 `ratchet` 表。本模块只负责"取价"，不负责计数——计数仍在
    `TraderBase._pending_stop_line`，因为契约要求三条线的计数在同一处收口。

参数：无。
返回：无。
异常：无（取不到线价一律返回 0，表示该线不参与计数，不猜）。
副作用：`chandelier_line_cents` 只读一次数据库（纯 SELECT，不开写事务）。

依据：`specs/001-stockgroup-pipeline/contracts/trader-contracts.md` §2.5（第 186~200 行）、
     `data-model.md` §2.4（ratchet 表）、§2.5（stopcount 表）、§2.6（holding 表）。
"""

from __future__ import annotations

from typing import Any

from stockgroup.account.models import (
    LINE_CHANDELIER,
    LINE_NECKLINE,
    LINE_STOP_PRICE,
    LINE_TYPES,
    Holding,
)
from stockgroup.account.ratchet import effective_stop_cents


def neckline_cents(holding: Holding) -> int:
    """取该持仓的形态颈线价（分）。

    功能：
        甲判定的第二条线要独立计数，就必须拿到颈线自己的价格，不能借用止损价。
        颈线价在选股阶段由插件算进 `Candidate.structure_cents`（`right.py` 的
        `structure_cents=neckline_cents`），2026-12-07 起 `holding` 表有
        `neckline_cents` 列承接（见迁移 `005_给持仓加颈线价.sql`），这里直接读字段。

        注意：持仓的**买入**侧写库仍未实现（2026-12-12 只有卖出侧落库，
        `account/settle.py::settle_sells`），所以"买入时把 `Candidate.structure_cents`
        写进 `holding.neckline_cents`"这一步还没有落地（买入口径见
        `contracts/ledger-write-contracts.md` §十一 P-4，须另立一单定义建仓触发）；
        本函数只保证「一旦库里有这个值，取价链路能读到它」。

    参数：
        holding: 在手持仓。

    返回：
        颈线价（分）。0 表示该持仓无形态（迁移的列默认值），调用方
        `_pending_stop_line` 会据此跳过该线，不计入甲判定。

    异常：无。

    副作用：无（不读库、不写库）。
    """
    return holding.neckline_cents


def chandelier_line_cents(holding: Holding, conn: Any) -> int:
    """取该持仓的吊灯线（分），只在高于含费成本价时才算有效防线。

    功能：
        吊灯线由 `account/ratchet.py` 维护在 `ratchet` 表（`data-model.md` §2.4），
        这里只读一行：查到即按「> 含费成本」判 `live`（`data-model.md:228` 的原文口径），
        不 live 返回 0 表示该线不参与 `max()`；查不到（未挂连接、未建棘轮行）也返回 0，
        按「不设该线」处理，绝不猜一个值。

    参数：
        holding: 在手持仓，提供账户、代码与含费成本价。
        conn: 只读数据库连接；调用方未注入时为 None。

    返回：吊灯线（分）；无效或查不到返回 0。

    异常：无（连接缺失时按未设线处理，不中断止损判定）。

    副作用：只读数据库（先查 `sqlite_master` 确认 ratchet 表存在，再纯 SELECT 取一行，不开写事务）。
    """
    if conn is None:
        return 0
    # 先确认 ratchet 表存在：只读端口可能来自只建了 trade/bar 的最小库，
    # 直接查表会抛 no such table；查不到表按「不设该线」处理，不中断止损判定
    exists_row = conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'ratchet'"
    ).fetchone()
    if exists_row is None or int(exists_row[0]) == 0:
        return 0
    row = conn.execute(
        "SELECT chandelier_cents FROM ratchet WHERE code = ? AND account_id = ?",
        (holding.code, holding.account_id),
    ).fetchone()
    if row is None:
        return 0
    line_cents = int(row[0])
    # live 判定：吊灯线必须高于含费成本价才算有效防线，否则不参与
    if line_cents <= holding.cost_px_cents:
        return 0
    return line_cents


def effective_stop_line(
    holding: Holding,
    conn: Any,
    stop_price_cents: int | None = None,
    neckline_cents: int | None = None,
    chandelier_cents: int | None = None,
) -> tuple[int, str]:
    """取该持仓的有效止损线与线名（供条件监控 `monitors` 使用）。

    功能：
        有效止损线 = `ratchet.effective_stop_cents`（止损价 / 颈线 / 吊灯三者取大，
        吊灯只在高于含费成本价时参与）；线名按 `LINE_TYPES` 顺序（止损价 → 颈线 →
        吊灯）取第一条「有效且值 == 有效线」者，不在调用方复算第二套 max。

    参数：
        holding: 在手持仓，提供账户、代码、成本价与默认线价。
        conn: 只读数据库连接；吊灯线查 `ratchet` 表，None 按不设吊灯处理。
        stop_price_cents: 止损价（分）；None 时取 `holding.stop_price_cents`。
        neckline_cents: 颈线价（分）；None 时取 `holding.neckline_cents`。
        chandelier_cents: 吊灯线（分）；None 时现查 `chandelier_line_cents`。

    返回：
        `(line_cents, line_type)`：有效线（分）与线名；三线全 0（全无效）时返回
        `(0, "")`，调用方据此不出监控行。

    异常：无（缺线按 0 处理，不猜价）。

    副作用：只读数据库（吊灯线查一次 `ratchet` 表）。
    """
    # 三个线价缺省时取持仓上的现值；吊灯线的 live 门槛在 chandelier_line_cents 里
    stop_value = (
        holding.stop_price_cents if stop_price_cents is None else stop_price_cents
    )
    neck_value = holding.neckline_cents if neckline_cents is None else neckline_cents
    chandelier_value = (
        chandelier_line_cents(holding, conn)
        if chandelier_cents is None
        else chandelier_cents
    )
    line_cents = effective_stop_cents(
        stop_value, neck_value, chandelier_value, holding.cost_px_cents
    )
    if line_cents <= 0:
        return 0, ""
    # 吊灯线只在高于含费成本价时算有效防线，线名判定沿用同一门槛
    live_chandelier = (
        chandelier_value
        if chandelier_value > 0 and chandelier_value > holding.cost_px_cents
        else 0
    )
    # 线名按 LINE_TYPES 顺序取第一条「有效且值等于有效线」的线
    limits = {
        LINE_STOP_PRICE: max(0, stop_value),
        LINE_NECKLINE: max(0, neck_value),
        LINE_CHANDELIER: max(0, live_chandelier),
    }
    for line_name in LINE_TYPES:
        limit = limits[line_name]
        if limit > 0 and limit == line_cents:
            return line_cents, line_name
    # 有效线必须来自三线之一；走到这里说明线价异常，按无有效线处理
    return 0, ""

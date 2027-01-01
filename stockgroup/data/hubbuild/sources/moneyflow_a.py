"""`moneyflow` 数据集：腾讯当日/5 日 + Wind 六列（Wind 缺失期六列口径对齐）。

功能：
    - `main_net / main_net_5d / d1_tx / d5_tx` **一律腾讯**排行（`zljlr`、
      `zllr_d5 - zllc_d5`，单位万元）；腾讯没这只（长期停牌不在排行榜）就留空，
      不用旧值顶，并逐只登记缺口；
    - `wind_*` 六列：Wind `近20/60日主力净流入额`（元 → 万元，2 位）、`占比`
      （原值，不乘 100）、`天数`；四值为 0 且天数为 0 的整行视为占位 0 → 六列留空；
    - `main_net_20d / main_net_20d_pct / days_20d / main_net_60d / main_net_60d_pct /
      days_60d`（东财 20/60 日六列）：**固定只走 Wind 的 20/60 日口径（`wind_*`），
      本模块不调东财 fflow、不取同花顺成交额、不回放缓存**；缺失期六列整列留空
      （不填 0、不用前一日值、不跨源填充）并登记一条 `ALL(全池只数)` 缺口；
    - `flow_last_date`：取行情索引 `last_day`，没有时退目标日；
    - 状态位：空 → `missing`；0 且当日停牌 → `real`；0 且未停牌 →
      `zero_unverified`；其余 `real`。

    依据：2026-12-31 用户口径（`docs/需求/需求_20261231_Wind缺失期口径对齐.md`
    A-06、`docs/决策/裁定_20261231_分档与监控口径对齐.md` #1；`csv-contracts.md`
    §3.5、`cli-contracts.md` §18.8）：20/60 日固定只走 Wind，东财 `fflow` 兜底与
    缓存回放整条退役，缺列时登记缺口而不伪造。

参数：无（模块只定义函数）。
返回：无。
异常：`DataMissingError`（`universe.csv` 缺失）。
副作用：发起 HTTPS 请求（腾讯排行、Wind MCP）；读 Wind 凭据文件（只读）；读快照与
      行情索引；不写任何文件。
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from stockgroup.data import contracts, csvio
from stockgroup.data.hubbuild.sources import universe_a
from stockgroup.data.hubbuild.sources.net_a import get_json
from stockgroup.data.hubbuild.sources.numtext import decimal_text, int_text, to_decimal

if TYPE_CHECKING:
    from pathlib import Path

# 本模块产出的列契约（21 列）
MONEYFLOW_OUT_COLUMNS: tuple[str, ...] = contracts.MONEYFLOW_COLUMNS

# 本数据集来源说明（写进 meta.source）
MONEYFLOW_SOURCE: str = (
    "main_net/main_net_5d/d1_tx/d5_tx=腾讯排行；20/60 日东财六列不取数（20/60 日固定"
    "只走 Wind，见 wind_ 六列），整列留空并登记 gaps；wind_ 六列=Wind MCP"
)

# 本数据集口径注记（写进 meta.note）
MONEYFLOW_NOTE: str = (
    "单位万元；main_net 四列同源腾讯；wind_ 六列 20/60 日固定只走 Wind；"
    "东财 20/60 日六列整列留空（不填 0、不用前一日值、不跨源填充、不读缓存、不调东财）；"
    "0 值按停牌与否区分 real/zero_unverified"
)

# 腾讯排行榜：200 只/页，翻到空页或到 total 为止
TX_RANK_URL: str = (
    "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
    "?board_code=aStock&sort_type=price&direct=down&offset=%d&count=200"
)

# 腾讯排行榜必须带 Referer
TX_HEADERS: dict[str, str] = {"Referer": "https://gu.qq.com/"}

# Wind 六列取数口径（顺序即返回列序，末列由接口自动追加 Wind 代码）
WIND_IDX: str = (
    "中文简称,近20日主力净流入额,近20日主力净流入占比,近20日主力净流入天数,"
    "近60日主力净流入额,近60日主力净流入占比,近60日主力净流入天数"
)

# Wind 六列在 CSV 里的列名（与 WIND_IDX 去掉「中文简称」后一一对应）
WIND_COLUMNS: tuple[str, ...] = (
    "wind_main_net_20d",
    "wind_main_net_20d_pct",
    "wind_days_20d",
    "wind_main_net_60d",
    "wind_main_net_60d_pct",
    "wind_days_60d",
)

# Wind 单批只数（BOT 同款 50）
WIND_BATCH: int = 50

# Wind 单批尝试次数
WIND_ATTEMPTS: int = 2

# 万元换算（Wind 给元）
WAN: Decimal = Decimal(10000)

# 净额 2 位（Wind 值换算后保留位数）
NET_DECIMALS: int = 2

# 收盘快照与行情索引的子目录/前缀
SNAPSHOT_SUBDIR: str = "收盘快照"
SNAPSHOT_PREFIX: str = "snapshot"
INDEX_SUBDIR: str = "行情索引"
INDEX_PREFIX: str = "price_index"

# moneyflow 在派生层输出根下的子目录与文件名前缀（文件定位用）
MONEYFLOW_SUBDIR: str = "资金流"
MONEYFLOW_PREFIX: str = "moneyflow"

# 东财 20/60 日六列：Wind 缺失期整列留空，不填 0、不用前一日值、不跨源填充
REPLAY_SIX_COLUMNS: tuple[str, ...] = (
    "main_net_20d",
    "main_net_20d_pct",
    "days_20d",
    "main_net_60d",
    "main_net_60d_pct",
    "days_60d",
)


def fetch_tx_rank() -> dict[str, dict[str, str]]:
    """翻页取腾讯排行榜全池，返回代码→原始条目。

    功能：`offset` 步进 200，直到空页或到达 `total`；条目 `code` 形如
        `sh600519`，取末 6 位为键。最多翻 60 页（12,000 只）防死循环。

    参数：无。

    返回：
        `{code: 条目的键值字典}`；接口不可用时为空字典。

    异常：无（异常折算成空字典，由调用方登记缺口）。

    副作用：发起若干次 HTTPS 请求。
    """
    got: dict[str, dict[str, str]] = {}
    offset = 0
    total = 0
    for _page in range(60):
        try:
            payload = get_json(TX_RANK_URL % offset, TX_HEADERS, timeout=20)
        except (OSError, ValueError, TypeError):
            break
        data = payload.get("data") or {}
        if not total:
            total = int(data.get("total") or 0)
        items = data.get("rank_list") or []
        for item in items:
            code = str(item.get("code") or "")[-6:]
            if code:
                got[code] = item
        offset += 200
        if not items or (total and offset >= total):
            break
    return got


def _parse_wind_text(text: str) -> dict[str, Any]:
    """解析 Wind 工具返回的文本，非 JSON 时把正文前 80 字带进异常。

    功能：Wind 额度耗尽时返回的是中文提示而不是 JSON，`json.loads` 原来只抛出
        `Expecting value: line 1 column 1`，正文丢了；这里把正文前 80 字拼进
        `ValueError`，缺口里才能看到「本月套餐工具调用额度已用完」这句真话。

    参数：
        text: 工具返回文本。

    返回：
        解析后的字典。

    异常：
        `ValueError`: 正文不是 JSON。
        `TypeError`: JSON 顶层不是对象。

    副作用：无。
    """
    try:
        payload = json.loads(text)
    except ValueError as err:
        raise ValueError(f"非 JSON 响应：{text[:80]}") from err
    if not isinstance(payload, dict):
        raise TypeError(f"非 JSON 响应：{text[:80]}")
    return payload


def _wind_failure_text(
    total_batches: int,
    failed_batches: int,
    errors: list[tuple[str, str]],
    bodies: list[str],
) -> str:
    """把逐批失败聚合成一条缺口文案（异常分布 + 首例原文 + 正文前 80 字）。

    功能：93 个批次全失败时不能写 93 条缺口；按异常类型计数（只列前 3 类），
        每类只留首例原文，其余只计数，保证文案在 char 上限内仍然可诊断。

    参数：
        total_batches: 本日批次数。
        failed_batches: 失败批次数。
        errors: 每次尝试的 `(异常类型名, 原文[:120])`，按发生顺序。
        bodies: 非 JSON 响应正文（`非 JSON 响应：` 之后的部分），可空。

    返回：
        一条缺口文案。

    异常：无。

    副作用：无。
    """
    distribution = Counter(name for name, _msg in errors)
    dist_text = "、".join(
        f"{name}×{count}" for name, count in distribution.most_common(3)
    )
    first_type, first_msg = errors[0] if errors else ("未知异常", "")
    scope = (
        "整源全失败"
        if failed_batches >= total_batches
        else f"{failed_batches}/{total_batches} 批失败"
    )
    message = (
        f"Wind 六列：{total_batches} 批中 {failed_batches} 批失败（{scope}），"
        f"异常分布 {dist_text}；首例原文：{first_type}: {first_msg}"
    )
    if bodies:
        message += f"；响应正文前 80 字：{bodies[0]}"
    return message


def fetch_wind_flow(codes: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Wind 六列：50 只/批，单批两次机会。

    功能：失败的批次不再逐批写一条，而是把本日全部失败按异常类型聚合**一条**
        文案（类型计数 + 首例原文 + 非 JSON 正文前 80 字），交给缺口落盘；
        额度耗尽这类「整源全失败」也能一眼看出是什么异常、原文长什么样。

    参数：
        codes: 6 位代码。

    返回：
        `({wind代码: [中文简称, e20, p20, d20, e60, p60, d60]}, 失败说明)`；
        失败说明至多一条聚合文案（凭据不可用时为凭据说明）。

    异常：无（凭据不可用或整批失败折算成说明）。

    副作用：发起若干次 HTTPS 请求；读取 Wind 凭据文件（只读）。
    """
    from stockgroup.data import wind as wind_mod

    try:
        url, token = wind_mod._load_credentials()
        client = wind_mod._McpClient(url, token)
    except (RuntimeError, OSError):
        return {}, ["credentials/handshake 失败，Wind 六列整列留空"]
    got: dict[str, list[str]] = {}
    wind_codes = [wind_mod._wind_code(code) for code in codes]
    total_batches = (len(wind_codes) + WIND_BATCH - 1) // WIND_BATCH
    failed_batches = 0
    errors: list[tuple[str, str]] = []
    bodies: list[str] = []
    for start in range(0, len(wind_codes), WIND_BATCH):
        chunk = wind_codes[start : start + WIND_BATCH]
        rows: list[list[object]] | None = None
        for _attempt in range(WIND_ATTEMPTS):
            try:
                text = client.call_tool(
                    "get_stock_price_indicators",
                    {"windcode": ",".join(chunk), "indexes": WIND_IDX},
                )
                payload = _parse_wind_text(text)
                if payload.get("error"):
                    errors.append(
                        (
                            "MCPError",
                            json.dumps(payload["error"], ensure_ascii=False)[:120],
                        )
                    )
                    continue
                rows = list((payload.get("data") or {}).get("rows") or [])
                break
            except (RuntimeError, TypeError, ValueError, OSError) as err:
                errors.append((type(err).__name__, str(err)[:120]))
                if isinstance(err, ValueError) and "非 JSON 响应：" in str(err):
                    bodies.append(str(err).split("非 JSON 响应：", 1)[1])
                continue
        if not rows:
            failed_batches += 1
            continue
        for row in rows:
            if not row:
                continue
            got[str(row[-1])] = ["" if v is None else str(v) for v in row[:7]]
    failures = (
        [_wind_failure_text(total_batches, failed_batches, errors, bodies)]
        if failed_batches
        else []
    )
    return got, failures


def wind_six(values: list[str] | None) -> tuple[dict[str, str], str]:
    """把 Wind 七元组转成六个落盘文本，并区分「空」与「占位 0」。

    功能：净额元 → 万元（2 位）、占比用原值、天数取整；四值全空判空行；净额与
        天数全为 0 判占位 0（Wind 对无数据代码回 0，不能当成真实 0 落盘）。

    参数：
        values: `[中文简称, e20, p20, d20, e60, p60, d60]` 或 None。

    返回：
        `(六列文本字典, 标记)`，标记为 `ok` / `blank` / `placeholder_zero`。

    异常：无。

    副作用：无。
    """
    blank = {name: "" for name in WIND_COLUMNS}
    if not values:
        return blank, "blank"
    net20, pct20, day20 = values[1], values[2], values[3]
    net60, pct60, day60 = values[4], values[5], values[6]
    numbers = [to_decimal(v) for v in (net20, pct20, day20, net60, pct60, day60)]
    if all(value is None for value in numbers):
        return blank, "blank"
    zero = Decimal(0)
    if (
        (numbers[0] or zero) == zero
        and (numbers[3] or zero) == zero
        and (numbers[2] or zero) == zero
        and (numbers[5] or zero) == zero
    ):
        return blank, "placeholder_zero"
    net20_value = to_decimal(net20)
    net60_value = to_decimal(net60)
    return (
        {
            "wind_main_net_20d": decimal_text(net20_value / WAN, NET_DECIMALS)
            if net20_value is not None
            else "",
            "wind_main_net_20d_pct": decimal_text(pct20, 6),
            "wind_days_20d": int_text(day20),
            "wind_main_net_60d": decimal_text(net60_value / WAN, NET_DECIMALS)
            if net60_value is not None
            else "",
            "wind_main_net_60d_pct": decimal_text(pct60, 6),
            "wind_days_60d": int_text(day60),
        },
        "ok",
    )


def status_of(value: str, suspended: str) -> str:
    """按值空否与停牌标记给状态位。

    功能：空 → `missing`；`0` 且停牌 → `real`；`0` 且未停牌 → `zero_unverified`；
        其余 → `real`。注意 0 是有效值，不能用真假判空。

    参数：
        value: 落盘文本（可能为空串）。
        suspended: 快照 `is_suspended`，`"1"` 表示停牌。

    返回：
        `MONEYFLOW_STATUS_VALUES` 之一。

    异常：无。

    副作用：无。
    """
    number = to_decimal(value)
    if number is None:
        return "missing"
    if number == 0:
        return "real" if suspended == "1" else "zero_unverified"
    return "real"


def _load_suspension(hub_root: Path | None, day: date) -> dict[str, str]:
    """读当日收盘快照的停牌标记，返回代码→is_suspended。

    参数：
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日。

    返回：
        `{code: "0"/"1"}`；快照不存在时为空字典（状态位退化为无停牌信息）。

    异常：无（列契约不符也只当缺失，不阻断资金流）。

    副作用：只读一次 CSV。
    """
    if hub_root is None:
        return {}
    path = (
        hub_root / SNAPSHOT_SUBDIR / f"{SNAPSHOT_PREFIX}_{day.strftime('%Y%m%d')}.csv"
    )
    if not path.is_file():
        return {}
    try:
        # 读取侧两种形态都接受（2027-01-04 前 16 列、起 18 列），未知列仍 ContractError
        rows = csvio.read_csv_any(path, contracts.SNAPSHOT_COLUMN_VARIANTS)
    except Exception:  # noqa: BLE001 - 快照损坏不该拖垮资金流
        return {}
    return {row["code"]: row.get("is_suspended", "") for row in rows}


def _load_last_days(hub_root: Path | None, day: date) -> dict[str, str]:
    """读行情索引的 last_day，返回代码→最后交易日。

    参数：
        hub_root: 派生层输出根（可能为 None）。
        day: 目标交易日。

    返回：
        `{code: YYYY-MM-DD}`；索引不存在时为空字典。

    异常：无。

    副作用：只读一次 CSV。
    """
    if hub_root is None:
        return {}
    path = hub_root / INDEX_SUBDIR / f"{INDEX_PREFIX}_{day.strftime('%Y%m%d')}.csv"
    if not path.is_file():
        return {}
    rows = csvio.read_csv(path, contracts.PRICE_INDEX_COLUMNS)
    return {row["code"]: (row.get("last_day") or "").strip() for row in rows}


def _tencent_pair(rank_row: dict[str, str]) -> tuple[str, str]:
    """从腾讯排行条目取当日与 5 日主力净额文本。

    参数：
        rank_row: 排行榜条目。

    返回：
        `(main_net文本, main_net_5d文本)`；缺字段为空串。

    异常：无。

    副作用：无。
    """
    today = decimal_text(to_decimal(rank_row.get("zljlr")), NET_DECIMALS)
    inflow = to_decimal(rank_row.get("zllr_d5"))
    outflow = to_decimal(rank_row.get("zllc_d5"))
    five = ""
    if inflow is not None and outflow is not None:
        five = decimal_text(inflow - outflow, NET_DECIMALS)
    return today, five


def _assemble_row(
    code: str,
    name: str,
    rank: dict[str, dict[str, str]],
    wind_raw: dict[str, list[str]],
    suspension: dict[str, str],
    last_days: dict[str, str],
    day: date,
) -> tuple[dict[str, str], str]:
    """拼一只的 moneyflow 行，并返回 Wind 六列标记。

    功能：腾讯定 1/5 日四列；东财 20/60 日六列整列留空（固定只走 Wind，不调东财、
        不读缓存）；Wind 六列走 `wind_six`；`flow_last_date` 取行情索引
        `last_day`、没有时退目标日；状态位按停牌标记计算。

    参数：
        code: 6 位代码。
        name: 证券简称。
        rank: 腾讯排行榜（代码→条目）。
        wind_raw: Wind 原始行（Wind 代码→七元组）。
        suspension: 代码→is_suspended。
        last_days: 代码→行情索引 last_day。
        day: 目标交易日。

    返回：
        `(row, wind_mark)`；wind_mark 为 `ok`/`blank`/`placeholder_zero`。

    异常：无。

    副作用：无。
    """
    rank_row = rank.get(code) or {}
    today, five = _tencent_pair(rank_row)
    wind_values, mark = wind_six(
        wind_raw.get(code + (".SH" if code[0] in "56" else ".SZ"))
    )
    flow_last = last_days.get(code) or day.isoformat()
    row: dict[str, str] = {col: "" for col in MONEYFLOW_OUT_COLUMNS}
    row.update(
        {
            "code": code,
            "name": name,
            "flow_last_date": flow_last,
            "main_net": today,
            "main_net_5d": five,
            "d1_tx": today,
            "d5_tx": five,
        }
    )
    row.update(wind_values)
    suspended = suspension.get(code, "")
    row["main_net_status"] = status_of(row["main_net"], suspended)
    row["main_net_5d_status"] = status_of(row["main_net_5d"], suspended)
    return row, mark


def _append_wind_gaps(
    codes: list[str],
    wind_failures: list[str],
    placeholder_zero: int,
    gaps: list[dict[str, str]],
) -> None:
    """登记 Wind 六列的部分失败与占位 0 缺口。

    参数：
        codes: universe 代码序。
        wind_failures: Wind 失败批说明。
        placeholder_zero: 占位 0 只数。
        gaps: 缺口记录（原地追加）。

    返回：无。

    异常：无。

    副作用：修改 gaps。
    """
    if wind_failures:
        gaps.append(
            {
                "code": f"ALL({len(codes)})",
                # 受影响的是全部六列，列名必须写全——gaps 是给用户看的证据
                "field": "/".join(WIND_COLUMNS),
                # 文案已在 fetch_wind_flow 里聚合好（含异常分布与首例原文），这里不再加前缀
                "error": "；".join(wind_failures[:3]),
            }
        )
    if placeholder_zero:
        gaps.append(
            {
                "code": f"{placeholder_zero}",
                "field": "/".join(WIND_COLUMNS),
                "error": "Wind 四值全 0 且天数为 0，判占位 0，六列留空（不当真实 0）",
            }
        )


def _append_window_blank_gap(total: int, gaps: list[dict[str, str]]) -> None:
    """登记东财 20/60 日六列整列留空的缺口（Wind 缺失期口径）。

    功能：20/60 日固定只走 Wind，不调东财 fflow、不取同花顺成交额、不读任何缓存；
        东财那六列整列留空（不填 0、不用前一日值、不跨源填充），按契约登记一条
        `ALL(全池只数)` 缺口，`field` 用 `REPLAY_SIX_COLUMNS` 逐字拼接。

    参数：
        total: 全池只数。
        gaps: 缺口记录（原地追加）。

    返回：无。

    异常：无。

    副作用：修改 gaps。
    """
    gaps.append(
        {
            "code": f"ALL({total})",
            "field": "/".join(REPLAY_SIX_COLUMNS),
            "error": (
                "20/60 日固定只走 Wind：不调东财 fflow、不回放 moneyflow 缓存，"
                "六列整列留空（不填 0、不用前一日值、不跨源填充）"
            ),
        }
    )


def _append_missing_rank_gaps(
    rows: list[dict[str, str]],
    rank: dict[str, dict[str, str]],
    suspension: dict[str, str],
    gaps: list[dict[str, str]],
) -> None:
    """逐只登记腾讯排行榜缺失代码造成的 1/5 日缺口。

    功能：排行榜可用（非空）时逐行检查 `main_net`、`main_net_5d`，任一为空就按
        代码各登记一条（`field="main_net/main_net_5d"`），写明排行榜未返回该代码、
        该行两列留空且状态 missing、当日停牌标记；不汇总成一条 ALL。排行榜整体
        不可用时已有 ALL 条，本函数不再逐只重复。

    参数：
        rows: 已构建的 moneyflow 行。
        rank: 腾讯排行榜（代码→条目）。
        suspension: 代码→is_suspended。
        gaps: 缺口记录（原地追加）。

    返回：无。

    异常：无。

    副作用：修改 gaps。
    """
    if not rank:
        return
    for row in rows:
        if row["main_net"] != "" and row["main_net_5d"] != "":
            continue
        code = row["code"]
        gaps.append(
            {
                "code": code,
                "field": "main_net/main_net_5d",
                "error": (
                    "腾讯排行榜 getBoardRankList 未返回该代码（长期停牌/退市整理不在"
                    "排行榜），本行 main_net、main_net_5d 留空、状态 missing"
                    f"（is_suspended={suspension.get(code, '')}）；不估算、不用旧值顶"
                ),
            }
        )


def _build_checks(
    rows: list[dict[str, str]],
    rank: dict[str, dict[str, str]],
    wind_blank: int,
    placeholder_zero: int,
    suspension: dict[str, str],
) -> dict[str, object]:
    """汇总 moneyflow 的 checks 统计与来源标记。

    功能：东财/同花顺/缓存降级三项已退役，对应键保留但恒为
        `em_available=False`、`em_probed/em_fetched/em_failed=0`、
        `em_fail_ratio="0.000"`、`ths_available=False`、`ths_amount_got=0`、
        `fallback_used=False`、`fallback_source_date/fallback_file=""`；
        六列非空计数按行现算（现行口径恒为 0），`flow_last_date_source` 只留
        「行情索引 last_day → 目标日」一种。

    参数：
        rows: 已构建的行。
        rank: 腾讯排行榜。
        wind_blank: Wind 六列空行只数。
        placeholder_zero: Wind 占位 0 只数。
        suspension: 代码→停牌标记（只取只数）。

    返回：
        checks 字典。

    异常：无。

    副作用：无。
    """
    return {
        "rows": len(rows),
        "tx_rank_got": len(rank),
        "em_available": False,
        "em_probed": 0,
        "em_fetched": 0,
        "em_failed": 0,
        "em_fail_ratio": "0.000",
        "ths_available": False,
        "ths_amount_got": 0,
        "fallback_used": False,
        "fallback_source_date": "",
        "fallback_file": "",
        "main_net_nonnull": sum(1 for row in rows if row["main_net"] != ""),
        "main_net_20d_nonnull": sum(1 for row in rows if row["main_net_20d"] != ""),
        "main_net_20d_pct_nonnull": sum(
            1 for row in rows if row["main_net_20d_pct"] != ""
        ),
        "main_net_60d_nonnull": sum(1 for row in rows if row["main_net_60d"] != ""),
        "main_net_60d_pct_nonnull": sum(
            1 for row in rows if row["main_net_60d_pct"] != ""
        ),
        "wind_nonnull": sum(1 for row in rows if row["wind_main_net_20d"] != ""),
        "wind_blank": wind_blank,
        "wind_placeholder_zero": placeholder_zero,
        "suspended_known": len(suspension),
        "flow_last_date_source": "行情索引 last_day → 目标日",
        "status_rule": "空=missing；0 且停牌=real；0 且未停牌=zero_unverified；其余 real",
        "unit": "万元（pct 为百分数）",
    }


def _assemble_rows(
    codes: list[str],
    names: dict[str, str],
    rank: dict[str, dict[str, str]],
    wind_raw: dict[str, list[str]],
    suspension: dict[str, str],
    last_days: dict[str, str],
    day: date,
) -> tuple[list[dict[str, str]], int, int]:
    """按 universe 原序逐只拼行并统计 Wind 六列空/占位 0。

    参数：
        codes: universe 代码序。
        names: 代码→名称。
        rank: 腾讯排行榜。
        wind_raw: Wind 原始行。
        suspension: 代码→停牌标记。
        last_days: 代码→行情索引 last_day。
        day: 目标交易日。

    返回：
        `(rows, wind_blank, placeholder_zero)`。

    异常：无。

    副作用：无。
    """
    rows: list[dict[str, str]] = []
    placeholder_zero = 0
    wind_blank = 0
    for code in codes:
        row, mark = _assemble_row(
            code,
            names.get(code, ""),
            rank,
            wind_raw,
            suspension,
            last_days,
            day,
        )
        placeholder_zero += 1 if mark == "placeholder_zero" else 0
        wind_blank += 1 if mark == "blank" else 0
        rows.append(row)
    return rows, wind_blank, placeholder_zero


def load_moneyflow(
    src_root: Path,
    day: date,
    hub_root: Path | None = None,
) -> tuple[list[dict[str, str]], dict[str, object], list[dict[str, str]]]:
    """构建 moneyflow 当日份（21 列）。

    功能：腾讯定 1/5 日四列、Wind 出 `wind_` 六列；东财 20/60 日六列不取数（固定
        只走 Wind），整列留空并登记 `ALL(全池只数)` 缺口；排行榜缺失的代码逐只登记
        1/5 日缺口；状态位结合当日停牌。

    参数：
        src_root: 行情层输入根。
        day: 目标交易日。
        hub_root: 派生层输出根（读快照停牌与行情索引 last_day）。

    返回：
        `(rows, checks, gaps)`。

    异常：
        `DataMissingError`: universe.csv 缺失。

    副作用：发起 HTTPS 请求（腾讯排行、Wind MCP）；读 Wind 凭据文件；读快照与行情索引
            （只读）；不写文件。
    """
    uni_rows, _u_checks, _u_gaps = universe_a.load_universe(src_root)
    codes = [row["code"] for row in uni_rows]
    names = {row["code"]: row["name"] for row in uni_rows}
    gaps: list[dict[str, str]] = []
    rank = fetch_tx_rank()
    if not rank:
        gaps.append(
            {
                "code": f"ALL({len(codes)})",
                "field": "main_net/main_net_5d/d1_tx/d5_tx",
                "error": "腾讯排行榜不可用，1 日与 5 日四列整列为空（不用东财顶）",
            }
        )
    _append_window_blank_gap(len(codes), gaps)
    wind_raw, wind_failures = fetch_wind_flow(codes)
    suspension = _load_suspension(hub_root, day)
    last_days = _load_last_days(hub_root, day)
    rows, wind_blank, placeholder_zero = _assemble_rows(
        codes, names, rank, wind_raw, suspension, last_days, day
    )
    _append_missing_rank_gaps(rows, rank, suspension, gaps)
    _append_wind_gaps(codes, wind_failures, placeholder_zero, gaps)
    checks = _build_checks(rows, rank, wind_blank, placeholder_zero, suspension)
    return rows, checks, gaps

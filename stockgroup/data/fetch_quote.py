"""快照合成：腾讯九列兜底 + Wind 首发五列。

功能：
    把「昨日收盘快照」这一件事做完整：先取腾讯全池九列（它是 `name` / `vol` /
    `amplitude` 的唯一来源，也是 Wind 缺列时的兜底），再取 Wind 五列
    （最新成交价 / 前收盘 / 今开 / 最高 / 最低），按原脚本口径合成。

    口径（三条，改哪条都会让数字对不上）：

    1. **五列走 Wind、三列恒走腾讯**：Wind 没有简称白名单，`name` 必须用腾讯；
       `vol` 的单位是「手」（腾讯原始值），换成 Wind 的股数会差 100 倍。
    2. **五列任一为空 → 整只退腾讯**：不做「部分列用 Wind 部分用腾讯」的拼接，
       那只会在除权日造出开盘价与最新价来自不同口径的怪物行。
    3. **判停牌只认腾讯 `vol == 0`**：Wind 在停牌日返回 null，拿 null 判停牌
       会让停牌只数凭空暴涨（实测过 4 只变 200+）。

参数：
    见 `merge_snapshot`。

返回：
    `merge_snapshot` 返回 (快照字典, 填好口径统计的 `CollectStat`)。

异常：
    不向上抛：取不到就登记缺口，由调用方按 `gaps` 决定是否退 2。

副作用：
    发起 HTTPS 请求（腾讯行情 + Wind MCP）；读取 Wind 凭据文件（只读）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

from stockgroup.data import wind
from stockgroup.data.fetch_io import CollectStat, UniverseRow
from stockgroup.data.net import http_get

# 腾讯行情一次最多塞多少只。原脚本用 60，实测稳定；再多会被截断成部分返回
QUOTE_BATCH: int = 60

# 快照段超时阈值（秒）。超了只打 WARN 不中断（原脚本 SNAPSHOT_SLOW_SEC = 480，
# 单日 Wind 慢时也照常交付，由采集员按 warn 字段复核）
SNAPSHOT_SLOW_SEC: int = 480

# 腾讯行情字段下标。逐字取自原脚本 QMAP，少一个都会读到别的列
# （vol 在下标 6，high/low 在 33/34，amplitude 在 43——不是连续的，别顺推）
_QMAP: dict[str, int] = {
    "name": 1,
    "code": 2,
    "last": 3,
    "prev_close": 4,
    "open": 5,
    "vol": 6,
    "high": 33,
    "low": 34,
    "amplitude": 43,
}


def fetch_tencent_quotes(
    codes: list[str],
    prefix_of: Callable[[str], str],
) -> dict[str, dict[str, str]]:
    """批量取腾讯行情快照（九列原文）。

    功能：
        一次最多 `QUOTE_BATCH` 只，用调用方给的前缀函数改写代码以绕开同码。
        返回的每只都是字符串原值：`name` 恒用腾讯（Wind 无简称白名单）、
        `vol` 恒用腾讯（单位「手」）、`amplitude` 恒用腾讯。

        取不到（响应里没有该代码或字段不足）的不进结果字典，由调用方登记缺口
        ——不在这里补 0，补 0 会让「缺口」与「真的零」分不开。

    参数：
        codes: 6 位代码列表。
        prefix_of: 把 6 位代码转成带前缀代码的可调用对象，通常是
            `fetch.tx_prefix`。用参数传而不是直接 import，是为了避免
            `fetch` 与 `fetch_quote` 互相 import 成环。

    返回：
        `{code: {'name','last','prev_close','open','high','low','vol','amplitude'}}`。

    异常：无（单批失败时这一批全部缺席，由调用方判缺口）。

    副作用：
        发起若干次 HTTPS 请求。
    """
    quotes: dict[str, dict[str, str]] = {}
    for offset in range(0, len(codes), QUOTE_BATCH):
        chunk = codes[offset : offset + QUOTE_BATCH]
        url = "http://qt.gtimg.cn/q=" + ",".join(prefix_of(code) for code in chunk)
        try:
            text = http_get(url, encoding="gb18030")
        except OSError:
            continue
        for line in text.strip().split("\n"):
            if "~" not in line:
                continue
            fields = line.split("~")
            if len(fields) < 44:
                continue
            code = fields[_QMAP["code"]]
            record: dict[str, str] = {}
            for key, index in _QMAP.items():
                if key == "code":
                    continue
                record[key] = fields[index] if index < len(fields) else ""
            quotes[code] = record
    return quotes


def merge_snapshot(
    universe: list[UniverseRow],
    prefix_of: Callable[[str], str],
) -> tuple[dict[str, dict[str, str]], CollectStat]:
    """合成快照：Wind 首发五列，腾讯兜底并承担三列。

    功能：
        顺序与原脚本一致：
        1. 先取腾讯全池快照（`name`/`vol`/`amplitude` 恒用它，也用于兜底与判停牌）；
        2. 再取 Wind 五列；
        3. 五列齐全 → 用 Wind 五列 + 腾讯三列；
        4. 否则 → 整只退腾讯，并用腾讯 `vol == 0` 判停牌；
        5. 腾讯也没有 → 记进 `gaps`，价格写 0，**不用旧值顶替**。

        `gaps` 里的只同时价格全 0，下游按 `last = 0` 判缺口、按 `vol = 0`
        判停牌——两种零的语义不同，所以停牌不进 `gaps`、缺口不进 `suspended`。

    参数：
        universe: 标的全集（提供代码与兜底用的简称）。
        prefix_of: 同 `fetch_tencent_quotes`。

    返回：
        (快照字典, 填好快照统计的 `CollectStat`)。

    异常：无（取不到就记缺口）。

    副作用：
        发起 HTTPS 请求；读取 Wind 凭据文件（只读）。
    """
    codes = [row.code for row in universe]
    name_map = {row.code: row.name for row in universe}
    # 快照整体计时的起点：腾讯全池快照 + Wind 取数两段都算进去（旧脚本同口径）
    snap_started = time.monotonic()
    tencent = fetch_tencent_quotes(codes, prefix_of)
    wind_quotes, wind_failed, wind_elapsed, batch_fail = wind.fetch_wind_quotes(codes)

    stat = CollectStat()
    stat.wind_elapsed = round(wind_elapsed, 1)
    # 单批失败的批次明细与警告原样登记，供 meta.json 如实上报
    stat.batch_fail = batch_fail
    snapshot: dict[str, dict[str, str]] = {}
    for code in codes:
        local = tencent.get(code) or {}
        remote = wind_quotes.get(code)
        if remote is not None and code not in wind_failed:
            # 五列走 Wind，三列走腾讯原值
            snapshot[code] = {
                "name": local.get("name") or name_map.get(code, ""),
                "last": remote["last"],
                "prev_close": remote["prev_close"],
                "open": remote["open"],
                "high": remote["high"],
                "low": remote["low"],
                "vol": local.get("vol") or "0",
                "amplitude": local.get("amplitude") or "0",
            }
            stat.wind_got += 1
            continue
        if local and local.get("last"):
            snapshot[code] = {
                "name": local.get("name") or name_map.get(code, ""),
                "last": local.get("last") or "0",
                "prev_close": local.get("prev_close") or "0",
                "open": local.get("open") or "0",
                "high": local.get("high") or "0",
                "low": local.get("low") or "0",
                "vol": local.get("vol") or "0",
                "amplitude": local.get("amplitude") or "0",
            }
            stat.tencent_fallback += 1
            if is_zero(local.get("vol")):
                stat.suspended.append(code)
            continue
        # 两个源都没有：价格写 0，登记缺口，不拿旧值顶
        snapshot[code] = {
            "name": name_map.get(code, ""),
            "last": "0",
            "prev_close": "0",
            "open": "0",
            "high": "0",
            "low": "0",
            "vol": "0",
            "amplitude": "0",
        }
        stat.gaps.append(code)
    # 快照整体耗时：含腾讯全池快照与 Wind 两段，缺了会恒为 0（W36 已修）
    stat.snapshot_elapsed = round(time.monotonic() - snap_started, 1)
    if stat.snapshot_elapsed > SNAPSHOT_SLOW_SEC:
        stat.warn = f"WARN snapshot_slow elapsed={stat.snapshot_elapsed:.1f}s"
    return snapshot, stat


def is_zero(text: str | None) -> bool:
    """判断一个行情字段是否是数值零。

    功能：
        停牌判据只用「成交量是否为 0」。腾讯给的是字符串（可能带小数），
        先试 `Decimal` 转换，转不了就当非零（保守：不把解析失败算停牌——
        少报一只停牌，好过把正常票标成停牌后从池里剔除）。

    参数：
        text: 字段原值，可为 None。

    返回：
        是零返回 True，其余 False。

    异常：无。

    副作用：无。
    """
    if text is None:
        return False
    try:
        return Decimal(str(text).strip()) == 0
    except (InvalidOperation, ValueError):
        return False

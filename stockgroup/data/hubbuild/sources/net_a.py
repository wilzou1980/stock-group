"""派生层需要自定义请求头时的 HTTP GET（`net.http_get` 只带固定 UA）。

功能：
    BOT 的取数脚本按来源加 `Referer`：东财 datacenter 要
    `data.eastmoney.com`，同花顺要 `stockpage.10jqka.com.cn`，腾讯排行要
    `gu.qq.com`。缺 Referer 时东财回 HTML/空体、同花顺直接 403（2026-12-24
    实测）。`net.http_get` 只有固定 UA，故在此补一层可带请求头的 GET，仍复用
    `net` 的 TLS 上下文、UA 与退避常量，避免两套重试策略漂移。

参数：见 `get_text` / `get_json`。
返回：见 `get_text` / `get_json`。
异常：
    `OSError`: `retries` 轮全失败（含 `urllib.error.URLError`）。
    `ValueError`: `get_json` 取到的正文不是合法 JSON。
副作用：发起 HTTPS 请求；重试之间 sleep。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from stockgroup.data.net import RETRY_BASE_SLEEP, TLS_CONTEXT, UA

# 单请求超时（秒）。同花顺与东财 datacenter 实测量级在 1~3 s，15 s 足够
HTTP_TIMEOUT: int = 15

# 重试轮数。派生层单只失败只让该只留空，三轮即可
HTTP_RETRIES: int = 3


def get_text(
    url: str,
    headers: dict[str, str] | None = None,
    encoding: str = "utf-8",
    *,
    timeout: int = HTTP_TIMEOUT,
    retries: int = HTTP_RETRIES,
) -> str:
    """带自定义请求头与重试的 GET，返回解码后的正文。

    功能：
        把 `net.UA` 与调用方请求头合并后发请求；空正文视为失败并重试。退避
        与 `net.http_get` 同式：`RETRY_BASE_SLEEP × (attempt + 1)` 秒。

    参数：
        url: 目标地址。
        headers: 额外请求头；None 表示只用 `net.UA`。
        encoding: 正文解码编码。
        timeout: 单请求超时秒数。
        retries: 重试轮数。

    返回：
        解码后的正文字符串（非空）。

    异常：
        `OSError`: 所有轮次都失败时抛最后一次异常。

    副作用：
        发起 HTTPS 请求；重试之间 sleep。
    """
    merged: dict[str, str] = dict(UA)
    if headers:
        merged.update(headers)
    last_error: BaseException | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers=merged)
            with urllib.request.urlopen(
                request, timeout=timeout, context=TLS_CONTEXT
            ) as response:
                raw = response.read()
            if not raw:
                raise OSError("empty response")
            return raw.decode(encoding, "ignore")
        except (OSError, urllib.error.URLError) as err:
            last_error = err
            if attempt + 1 < retries:
                time.sleep(RETRY_BASE_SLEEP * (attempt + 1))
    raise last_error if last_error is not None else OSError("unknown fetch error")


def get_json(
    url: str,
    headers: dict[str, str] | None = None,
    *,
    timeout: int = HTTP_TIMEOUT,
    retries: int = HTTP_RETRIES,
) -> dict[str, Any]:
    """GET 并解析 JSON 对象。

    功能：`get_text` 的 JSON 包装；解析失败直接抛 `ValueError`，由调用方折算
        成「该只留空」。

    参数：
        url: 目标地址。
        headers: 额外请求头。
        timeout: 单请求超时秒数。
        retries: 重试轮数。

    返回：
        解析后的 JSON 对象。

    异常：
        `OSError`: 网络全失败。
        `ValueError`: 正文不是合法 JSON。
        `TypeError`: JSON 顶层不是对象。

    副作用：发起 HTTPS 请求。
    """
    text = get_text(url, headers, "utf-8", timeout=timeout, retries=retries)
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise TypeError("JSON 顶层不是对象")
    return payload

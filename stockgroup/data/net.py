"""行情层 HTTP 取数原语：TLS 上下文与带重试的 GET。

功能：
    把「抓一次网页」这件事收在一处，供 `fetch.py` / `wind.py` 之外的取数路径
    复用。取数侧的口径（域名、字段下标、复权参数）不在这里，各归各的模块。

    为什么单独一层：腾讯/新浪偶发 501、SSL 断连、空响应，实测每天都会碰上
    几次（历史事故：右侧复盘中断过）。重试策略必须全局一致——四轮、退避
    `0.6 × (i + 1)` 秒，与原脚本 `pubdata.py:39-57` 逐字对齐；分散到各模块
    各写一遍，早晚会出现一处退避 0 秒一处退避 5 秒的漂移。

参数：
    见 `http_get`。

返回：
    见 `http_get`。

异常：
    OSError / urllib.error.URLError: 四轮都失败时抛出最后一次的异常。

副作用：
    `http_get` 发起 HTTPS 请求并在重试之间 sleep；模块导入时构造一次 TLS 上下文。
"""

from __future__ import annotations

import ssl
import time
import urllib.error
import urllib.request

# 请求头。腾讯对空 UA 会回 501，必须带；Accept 一并给全避免被内容协商
UA: dict[str, str] = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Accept": "*/*",
}

# 单请求超时（秒）。腾讯日K接口在晚间高峰偶尔超过 20 s，25 s 是原脚本取值
HTTP_TIMEOUT: int = 25

# 重试轮数。四轮覆盖「一次 501 + 一次 SSL 断连 + 一次空响应」的连续故障
HTTP_RETRIES: int = 4

# 重试基础退避（秒）。第 i 轮等 RETRY_BASE_SLEEP × (i + 1)
RETRY_BASE_SLEEP: float = 0.6


def _ssl_context() -> ssl.SSLContext:
    """构造宽松的 TLS 上下文。

    功能：
        部分校园网/企业代理会对证书链做替换，严格校验会直接失败。取数场景不
        传输敏感数据（凭据只在请求头里），因此关闭主机名校验与证书校验，与
        原脚本保持一致。

    参数：无。
    返回：配置好的 `SSLContext`。
    异常：无。
    副作用：无。
    """
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


# 进程内复用同一个 TLS 上下文：每只票重建一次，4,606 只就是 4,606 次，很贵
TLS_CONTEXT: ssl.SSLContext = _ssl_context()


def http_get(url: str, encoding: str = "utf-8") -> str:
    """带重试的 GET，返回解码后的正文。

    功能：
        四轮重试，退避 `RETRY_BASE_SLEEP × (attempt + 1)` 秒。空响应视为失败
        （腾讯偶发 200 + 空体，不重试会让该只票凭空变成「无数据」）。

    参数：
        url: 目标地址。
        encoding: 正文解码编码（腾讯行情是 gb18030，日K是 utf-8）。

    返回：
        解码后的正文字符串。

    异常：
        OSError: 四轮全失败（含 `urllib.error.URLError`，它是 OSError 子类）。

    副作用：
        发起 HTTPS 请求；重试之间 sleep。
    """
    last_error: BaseException | None = None
    for attempt in range(HTTP_RETRIES):
        try:
            request = urllib.request.Request(url, headers=dict(UA))
            with urllib.request.urlopen(
                request, timeout=HTTP_TIMEOUT, context=TLS_CONTEXT
            ) as response:
                raw = response.read()
            if not raw:
                raise OSError("empty response")
            return raw.decode(encoding, "ignore")
        except (OSError, urllib.error.URLError) as err:
            last_error = err
            if attempt + 1 < HTTP_RETRIES:
                time.sleep(RETRY_BASE_SLEEP * (attempt + 1))
    raise last_error if last_error is not None else OSError("unknown fetch error")

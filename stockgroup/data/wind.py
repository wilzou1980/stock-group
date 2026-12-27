"""Wind MCP 快照客户端：只取白名单五列，凭据运行时从连接器配置读取。

功能：
    照搬 `D:\\AI文档\\BOT\\tools\\build_trade_data.py` 的快照口径，把「Wind 首发、
    五列白名单」这一段取数能力搬进本仓库，供 `collect` 子命令调用。

    口径要点（逐条对应原脚本，改口径前先读原脚本注释）：

    1. **只取五列**：`last` / `prev_close` / `open` / `high` / `low`。`name` /
       `vol` / `amplitude` 恒走腾讯——`vol` 的单位是「手」，Wind 给的是股数，
       写表还要除回整手，落表精度一样、收益为零，只多一层单位漂移风险。
    2. **批量 150**：实测 200/300 报「服务暂时不可用」，150 稳定。
    3. **代码带交易所后缀**：`600xxx.SH` / `000xxx.SZ`。同码四只
       （000001/000905/000852/000688）靠后缀天然避开，不依赖 COLLIDE 改写。
    4. **判停牌只认腾讯 vol=0**：Wind 停牌日常返回 null，绝不能拿 null 当停牌标记，
       否则全池停牌数会凭空暴涨。
    5. **五列任一为空整只退腾讯**：单列混源会让同一只票的价格与昨收来自不同
       复权基准，比整只退腾讯更危险。

    凭据：从 `D:\\deepseek\\storages\\mcp_connector.json` 的 wind 连接读 URL 与
    bearer token，**只读、不落盘、不打印、不进日志**。P-02（凭据长期方案）由用户
    拍板前，这里按现成连接器读取；读不到就整体退腾讯并如实上报 `wind_got=0`。

参数：
    见各函数；批量函数收 6 位代码列表。

返回：
    `fetch_wind_quotes()` 返回五列字典、失败代码集合、耗时与批次失败明细。

异常：
    本模块**不向上抛网络异常**——Wind 是「首发」不是「唯一」源，取不到就退腾讯。
    凭据文件不存在、JSON 结构不符、单批失败都折算成「这些代码进失败集合」。

副作用：
    发起 HTTPS 请求；读取凭据文件（只读）；不写任何文件。

依据：`build_trade_data.py` 第 56~160 行（`_wind_snapshot_batches`）与
      `docs/需求/需求_20261206_行情层采集接口.md` 第 21~24 行。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

# Wind 连接器配置文件的绝对路径。这是本机唯一存放该凭据的地方，只读
_CONNECTOR_CFG: str = r"D:\deepseek\storages\mcp_connector.json"

# 连接器里的 key，用来在 connections 表里定位 Wind 这一条
_CONNECTOR_KEY: str = "wind-stock-data-stock-data"

# 单批只数。实测 200/300 报「服务暂时不可用」，150 稳定（约 10~12 s/批）
WIND_BATCH: int = 150

# 允许走 Wind 的五列（列名是本项目内部名，右侧是 Wind 返回的中文列名）
WIND_COLS: tuple[str, ...] = ("last", "prev_close", "open", "high", "low")

# 内部列名到 Wind 中文列名的映射，逐字取自原脚本 WIND_FIELD
WIND_FIELD: dict[str, str] = {
    "last": "最新成交价",
    "prev_close": "前收盘价",
    "open": "今日开盘价",
    "high": "今日最高价",
    "low": "今日最低价",
}

# 请求字段串。多取几列只为返回结构稳定，实际采用哪几列由 WIND_COLS 白名单决定
WIND_IDX: str = (
    "中文简称,最新交易日,最新成交价,前收盘价,今日开盘价,今日最高价,今日最低价,"
    "成交量,成交额,换手率,量比,振幅,总市值2,流通市值,市盈率(TTM),市净率,52周最高,52周最低"
)

# 单批重试次数（原脚本 attempt in range(2)：失败一次等 2 s 再试一次）
_WIND_ATTEMPTS: int = 2

# 失败重试之间的等待秒数
_WIND_RETRY_SLEEP: float = 2.0

# 单次 RPC 的超时秒数（原脚本 timeout=300，Wind 单批确实可能慢到十几秒）
_WIND_TIMEOUT: int = 300


def _load_credentials() -> tuple[str, str]:
    """读取 Wind 连接器的 URL 与 bearer token。

    功能：
        从本机连接器配置里定位 key 为 `wind-stock-data-stock-data` 的连接，
        返回 (url, token)。返回值只在本模块内用于拼请求头，**绝不打印、
        绝不写进任何文件或日志**。

    参数：无。

    返回：
        (url, token) 二元组；token 可能为空串（配置里没有鉴权时）。

    异常：
        RuntimeError: 配置文件不存在、JSON 结构不符、找不到该连接。
            调用方（`fetch_wind_quotes`）会把它当「Wind 不可用」处理。

    副作用：读取凭据文件（只读一次）。
    """
    try:
        with open(_CONNECTOR_CFG, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError) as err:
        raise RuntimeError(f"Wind 连接器配置不可读：{type(err).__name__}") from err
    # 兼容两种布局：顶层就是 connections，或包在 tables.connections 下
    table = raw.get("tables", {}).get("connections", raw)
    if isinstance(table, dict):
        for value in table.values():
            if isinstance(value, dict) and value.get("key") == _CONNECTOR_KEY:
                url = str(value.get("url") or "")
                token = str((value.get("auth") or {}).get("bearerToken") or "")
                if not url:
                    raise RuntimeError("Wind 连接器缺少 url")
                return url, token
    raise RuntimeError("Wind 连接器配置里找不到该 key")


class _McpClient:
    """最小可用的 MCP streamable-http 客户端（JSON-RPC，纯标准库）。

    功能：
        Wind 提供的是 MCP 服务，取数要先 `initialize` 握手、再 `tools/call`。
        只实现本项目用到的三个动作：握手、发通知、调用工具。响应可能是纯 JSON，
        也可能是 SSE（`data: {...}` 逐行），两种都要认。

    参数：
        url: MCP 端点。
        token: bearer token（只放进请求头）。

    返回：无（构造即握手）。

    异常：
        RuntimeError: 握手失败或响应里没有匹配的 id。

    副作用：
        发起 HTTPS 请求；保存 `Mcp-Session-Id` 供后续请求复用。
    """

    def __init__(self, url: str, token: str) -> None:
        """构造客户端并完成 MCP 握手。

        功能：保存端点与凭据，立刻调 `initialize`，握手失败即抛。
        参数：
            url: MCP 端点地址。
            token: bearer token。
        返回：无。
        异常：
            RuntimeError: 握手失败。
        副作用：发起一次 HTTPS 请求。
        """
        # 端点地址，来自连接器配置
        self.url: str = url
        # bearer token，只在请求头里出现，不打印不落盘
        self._token: str = token
        # 会话 id，握手响应头里带回，后续请求要复用
        self.session_id: str = ""
        # 是否成功发出 notifications/initialized 通知；部分服务端不需要它也能用
        self.notified: bool = False
        # JSON-RPC 自增 id，用于把响应与请求对上
        self._seq: int = 0
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "stockgroup-collect", "version": "1.0"},
            },
        )
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except (OSError, urllib.error.URLError):
            # 通知是「尽力而为」：部分服务端不回也不影响后续调用。
            # 失败不抛，但把状态记成 False，供调用方在日志里说明，不写成空的 except。
            self.notified = False

    def _post(self, payload: dict[str, Any]) -> str:
        """发一次 JSON-RPC POST，返回响应原文。

        功能：
            拼请求头（含 bearer 与可选的会话 id）并发起请求，顺带把响应头里的
            `Mcp-Session-Id` 记下来。

        参数：
            payload: 完整 JSON-RPC 报文。

        返回：
            响应正文（可能是 JSON，也可能是 SSE 文本）。

        异常：
            OSError / urllib.error.URLError: 网络层失败。

        副作用：
            发起 HTTPS 请求；可能更新 `self.session_id`。
        """
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + self._token,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.url, data=body, headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=_WIND_TIMEOUT) as response:
            sid = response.headers.get("Mcp-Session-Id")
            if sid:
                self.session_id = sid
            return response.read().decode("utf-8", "replace")

    @staticmethod
    def _parse_messages(body: str) -> list[dict[str, Any]]:
        """把响应正文解析成若干 JSON-RPC 报文。

        功能：
            streamable-http 可能回纯 JSON，也可能回 SSE（每行 `data: {...}`），
            两种格式都拆成报文列表；解析不了的片段直接丢弃（不是本项目能修的）。

        参数：
            body: 响应原文。

        返回：
            报文列表，可能为空。

        异常：无（解析失败的片段被跳过）。

        副作用：无。
        """
        messages: list[dict[str, Any]] = []
        if body.lstrip().startswith("{"):
            try:
                messages.append(json.loads(body))
            except ValueError:
                return messages
            return messages
        for line in body.splitlines():
            stripped = line.strip()
            if not stripped.startswith("data:"):
                continue
            fragment = stripped[5:].strip()
            if not fragment or fragment == "[DONE]":
                continue
            try:
                messages.append(json.loads(fragment))
            except ValueError:
                continue
        return messages

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """发一次带 id 的 JSON-RPC 调用并取回结果。

        功能：
            自增 id → POST → 在响应报文里找同 id 的那条 → 返回 `result`。

        参数：
            method: 方法名，如 `initialize` / `tools/call`。
            params: 方法参数；None 表示不带。

        返回：
            `result` 字段的内容（结构由方法决定）。

        异常：
            RuntimeError: 响应里有 `error`，或找不到匹配 id 的报文。
            ValueError: 响应正文完全不是 JSON-RPC（例如额度耗尽时服务端直接回
                中文提示）——把正文前 80 字带进异常，调用方才能把原文写进缺口。

        副作用：
            发起一次 HTTPS 请求。
        """
        self._seq += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": self._seq}
        if params is not None:
            payload["params"] = params
        body = self._post(payload)
        messages = self._parse_messages(body)
        if not messages:
            raise ValueError(f"非 JSON 响应：{body[:80]}")
        for message in messages:
            if message.get("id") != self._seq:
                continue
            if "error" in message:
                raise RuntimeError(
                    f"MCP error: {json.dumps(message['error'], ensure_ascii=False)[:300]}"
                )
            return message.get("result")
        raise RuntimeError(f"no matching response: {body[:200]}")

    def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        """调用一个 MCP 工具，把结果里的文本片段拼起来返回。

        功能：
            `tools/call` 的返回是 `content` 数组，本项目要的 JSON 落在 text 片段里，
            拼起来交给调用方 `json.loads`。

        参数：
            name: 工具名。
            arguments: 工具参数。

        返回：
            拼接后的文本。

        异常：
            RuntimeError: RPC 层失败。

        副作用：
            发起一次 HTTPS 请求。
        """
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            return ""
        parts: list[str] = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(parts)


def _wind_code(code: str) -> str:
    """把 6 位代码补成 Wind 的带后缀形态。

    功能：
        沪深两市靠后缀区分：`6xxxxx`/`5xxxxx` → `.SH`，其余 → `.SZ`。
        **不处理北交所**——北交所已在 `SKIP_PREFIX` 里被剔除，不会走到这里。

    参数：
        code: 6 位证券代码。

    返回：
        带 `.SH` / `.SZ` 后缀的 Wind 代码。

    异常：无。

    副作用：无。
    """
    return code + (".SH" if code[0] in "56" else ".SZ")


def _as_text(value: Any) -> str:
    """把 Wind 返回的单元格值转成去空白的字符串。

    功能：
        Wind 对空值给 `None` 或空串。统一成字符串，空值统一成 `''`，
        便于上层用「是否为空串」判「这一列没取到」。

    参数：
        value: 单元格原值。

    返回：
        去空白的字符串；None 返回 `''`。

    异常：无。

    副作用：无。
    """
    if value is None:
        return ""
    return str(value).strip()


def fetch_wind_quotes(
    codes: list[str],
) -> tuple[dict[str, dict[str, str]], set[str], float, list[tuple[int, str]]]:
    """批量取 Wind 快照五列。

    功能：
        按 `WIND_BATCH` 分批调 Wind，返回「代码 → 五列字符串」的字典，以及
        需要退腾讯的代码集合。失败分三种，全部折算成「进失败集合」：

        1. 凭据读不到 / 握手失败 → 整批全进失败集合，`wind_got` 自然为 0；
        2. 单批两次都失败 → 该批代码进失败集合，其余批次照常；
        3. 某只票五列里有空值 → 该只进失败集合（整只退腾讯，不混源）。

        **不抛异常**：Wind 是首发不是唯一源，取不到就该退腾讯并如实上报，
        而不是让整条采集命令因为一个可选源崩掉。

        单批失败不再静默 `continue`：批次序号与异常摘要（截 90 字）追加进
        `batch_fail`，与 `trade_data/meta.json` 的 `batch_fail` 同形，采集员
        能直接看出「退腾讯 454 只是分摊在哪几批、因为什么」。

    参数：
        codes: 6 位代码列表，顺序即返回字典的键集合。

    返回：
        (五列字典, 失败代码集合, Wind 耗时秒数, 批次失败明细)。五列字典只含成功
        取到五列的代码，每个值是 `{'last': '12.19', ...}` 形态的字符串；批次失败
        明细是 `[(批次序号, 异常摘要), ...]`，全成功时为空列表。

    异常：无。

    副作用：
        发起若干次 HTTPS 请求；读取一次凭据文件；不写任何文件。
    """
    started = time.monotonic()
    quotes: dict[str, dict[str, str]] = {}
    failed: set[str] = set(codes)
    # 单批彻底失败时登记的明细：批次序号从 1 起，异常摘要截 90 字
    batch_fail: list[tuple[int, str]] = []
    try:
        url, token = _load_credentials()
        client = _McpClient(url, token)
    except (RuntimeError, OSError, urllib.error.URLError) as err:
        # 凭据不可用或握手失败：整池退腾讯，由上层如实报 wind_got=0
        batch_fail.append((1, f"credentials/handshake: {err!r}"[:90]))
        return quotes, failed, time.monotonic() - started, batch_fail

    for offset in range(0, len(codes), WIND_BATCH):
        # 本批序号（从 1 起），与旧脚本 `i // WIND_BATCH + 1` 一致
        batch_no = offset // WIND_BATCH + 1
        chunk = codes[offset : offset + WIND_BATCH]
        # 本批的 Wind 代码串，带后缀天然避开同码四只
        wind_codes = ",".join(_wind_code(code) for code in chunk)
        rows: list[list[Any]] | None = None
        columns: list[str] = []
        last_error = ""
        for attempt in range(_WIND_ATTEMPTS):
            try:
                text = client.call_tool(
                    "get_stock_price_indicators",
                    {"windcode": wind_codes, "indexes": WIND_IDX},
                )
                payload = json.loads(text)
                data = payload.get("data") or {}
                rows = list(data.get("rows") or [])
                columns = [
                    str(col.get("name") or "") for col in data.get("columns") or []
                ]
                if payload.get("error") or not rows:
                    raise RuntimeError(f"data empty err={payload.get('error')!r}")
                break
            except (RuntimeError, ValueError, OSError, urllib.error.URLError) as err:
                rows = None
                last_error = repr(err)
                if attempt + 1 < _WIND_ATTEMPTS:
                    time.sleep(_WIND_RETRY_SLEEP)
        if not rows:
            # 本批彻底失败：这批代码保持「在失败集合里」，明细交上层写进 meta
            batch_fail.append((batch_no, last_error[:90]))
            continue
        # Wind 代码列的位置：有「Wind代码」就用它，否则按原脚本约定取最后一列
        code_index = (
            columns.index("Wind代码") if "Wind代码" in columns else len(columns) - 1
        )
        column_index = {name: pos for pos, name in enumerate(columns)}
        for row in rows:
            raw_code = _as_text(row[code_index]) if code_index < len(row) else ""
            if not raw_code:
                continue
            # Wind 回的是带后缀代码，去掉后缀还原 6 位
            code = raw_code.split(".")[0]
            values: dict[str, str] = {}
            complete = True
            for key in WIND_COLS:
                pos = column_index.get(WIND_FIELD[key])
                value = _as_text(row[pos]) if pos is not None and pos < len(row) else ""
                if not value:
                    complete = False
                    break
                values[key] = value
            if not complete:
                # 五列有空值：这只不进 quotes，继续留在失败集合里退腾讯
                continue
            quotes[code] = values
            failed.discard(code)
    return quotes, failed, time.monotonic() - started, batch_fail

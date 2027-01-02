"""UI 服务骨架：绑定、路由、静态白名单、/api 回环校验、唯一写入口。

功能：把宪章 v1.2 第五条与 `docs/需求/需求_20261208_UI三页重构.md`
      的边界变成可执行断言，实现未落地时立即失败并指名缺哪一条。
参数：无（常量见下方）。
返回：无（pytest 收集）。
异常：任一边界被破坏即 AssertionError，消息给出实际值与期望值。
副作用：每个用例会起/停一个只绑 127.0.0.1 的临时服务（端口 0 由系统分配），
        不触碰数据库、不写 data/ 下任何文件。

依据：`.specify/memory/constitution.md` 第五条（UI 判据）；
      `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §9.1（进度文件）。
"""

from __future__ import annotations

import ast
import http.client
import json
import re
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

# UI 源码目录：宪章第五条 B-04 的 grep 作用对象
UI_DIR: Path = Path(__file__).resolve().parents[2] / "stockgroup" / "ui"

# 写方法名：宪章要求整个 UI 源码目录里只出现一处，故拼装后再比对，
# 避免本测试文件本身成为被 grep 命中的对象（本文件不在 UI_DIR 下，但仍保持写法一致）
WRITE_METHOD_TOKENS: tuple[str, ...] = (
    "do_" + "POST",
    "do_" + "PUT",
    "do_" + "DELETE",
)

# 原型里凭空编造、库里根本没有的金额：正式页面一个都不许出现，出现即写了假数据。
# 注意 4,606 / 4,424 这类只数不在此列——它们本身就是真实值（meta.stocks=4606、
# 可交易池 4424），页面从真实来源渲染它们是正确的，不算写死假数据。
PROTOTYPE_FAKE_VALUES: tuple[str, ...] = (
    "592,122.02",  # 原型虚构的团队总资产
    "204,254.27",  # 原型虚构的右长总资产
    "187,867.75",  # 原型虚构的左长总资产
    "356,900.00",  # 原型虚构的持仓市值
    "235,222.02",  # 原型虚构的现金
)


def _iter_ui_sources() -> list[Path]:
    """列出 UI 源码目录下全部 .py 文件。

    功能：供写入口唯一性与第三方依赖两条断言共用的文件清单。
    参数：无。
    返回：按路径排序的 .py 文件列表。
    异常：UI_DIR 不存在时抛出 FileNotFoundError（说明骨架未建）。
    副作用：无（只读目录项）。
    """
    if not UI_DIR.is_dir():
        raise FileNotFoundError(f"UI 源码目录不存在：{UI_DIR}")
    return sorted(p for p in UI_DIR.rglob("*.py") if p.is_file())


def _request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """向临时服务发一次 HTTP 请求。

    功能：用标准库 http.client 直连 127.0.0.1:<port>，取状态行、响应头与响应体。
    参数：
        port: 临时服务实际监听端口。
        method: HTTP 方法，如 "GET" / "POST"。
        path: 请求路径，原样发送（不做规范化，便于验证路径穿越）。
        headers: 额外请求头。
        body: 请求体字节，None 表示无请求体。
    返回：
        (状态码, 小写化响应头字典, 响应体字节)。
    异常：连接失败时抛出 ConnectionError，提示服务未起来。
    副作用：网络回环一次；连接用完即关。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        payload = resp.read()
        headers_out = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers_out, payload
    except OSError as exc:  # 连不上就是服务没起来，不该当成断言失败悄悄过去
        raise ConnectionError(f"无法连接 127.0.0.1:{port}：{exc}") from exc
    finally:
        conn.close()


# ============ 零、真实产物目录守卫（任何用例都不许写进 data/outputs/） ============


def _make_fake_db(path: Path) -> Path:
    """造一个几 KB 的假库，供 `POST /api/run` 的用例当 `config.DB_PATH`。

    功能：`stockgroup/ui/rollback.py::prepare()` 会在起子进程之前**整库复制**
          `config.DB_PATH`。若用例没把 `DB_PATH` 指走，那次复制读的就是仓库里
          真实的 433 MB 库；一旦哪个用例走到 abort/restore，还会拿快照覆盖真库。
          这里造一个带 `schema_version` 表的小库顶上，复制成本可忽略。
    参数：
        path: 假库文件路径（父目录不存在时自动创建）。
    返回：该路径。
    异常：建表失败由 sqlite3 抛出（不吞）。
    副作用：写一个 sqlite 文件（在 `data/tmp/` 下的临时目录里）。
    """
    import sqlite3 as _sqlite3

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE schema_version ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (1, 'test')"
        )
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture(autouse=True)
def guard_real_outputs_dir() -> Any:
    """禁止任何用例在真实 `data/outputs/` 下新增/删除条目。

    功能：`POST /api/run` 的用例若忘了替换 `subprocess.Popen` 或忘了把
          `config.OUTPUTS_DIR` 指向临时目录，就会真起一个 CLI 子进程，
          往真实产物目录写 `.lock` 与 `run_progress.json`——实测发生过一次
          （pid 15504，锁 `data/outputs/20261213/.lock`）。这里用前后快照比对兜底，
          让这种污染当场变红，而不是靠人记得替换替身。
    参数：无。
    返回：生成器，不产出值。
    异常：用例期间真实产物目录的条目集合发生变化即 AssertionError。
    副作用：每个用例前后各扫一次 `data/outputs/`（只读）。
    """
    from stockgroup import config as _config

    real = Path(_config.DATA_DIR) / "outputs"

    def _snapshot() -> set[str]:
        if not real.is_dir():
            return set()
        return {p.name for p in real.iterdir()}

    before = _snapshot()
    yield
    after = _snapshot()
    assert before == after, (
        "用例污染了真实产物目录 data/outputs/："
        f"新增 {sorted(after - before)}，消失 {sorted(before - after)}。"
        "请把 config.OUTPUTS_DIR 指向临时目录，并替换 subprocess.Popen。"
    )


def _assert_db_not_real() -> None:
    """断言当前 `config.DB_PATH` 不是仓库里那本真库（含它的 -wal/-shm）。

    功能：把「用例绝不能拿真库当快照源」变成一条会当场红掉的判据。
          `POST /api/run` 会 `rollback.prepare()` 整库复制 `config.DB_PATH`，
          再走到 abort 就会用快照覆盖它——那是能弄丢数据的路径。
          判据锚的是**真库文件本身**，不是「目录在 data/ 下」：本仓库的测试
          临时目录本来就建在 `data/tmp/`（`out_root` fixture 用 `_w217_<uuid>`，
          因为本机沙箱下 `tmp_path` 会 `PermissionError: [WinError 5]`），
          按目录判会把所有正常隔离的用例一并判红。真库另有 `guard_real_outputs_dir`
          守 `data/outputs/`，两者合起来覆盖「不许碰真实数据」这一条。
    参数：无。
    返回：无。
    异常：
        AssertionError: `config.DB_PATH` 解析后等于真库（或其旁挂文件）时抛出。
    副作用：无（只读路径与模块常量）。
    """
    from stockgroup import config as _config

    real_db = (Path(_config.DATA_DIR) / "stockgroup.db").resolve()
    db_path = Path(_config.DB_PATH).resolve()
    forbidden = {str(real_db), f"{real_db}-wal", f"{real_db}-shm"}
    assert str(db_path) not in forbidden, (
        f"测试不得指向真实库：config.DB_PATH={db_path} 就是仓库里那本真库。"
        "请在用例里把它指到临时目录（见 _redirect_outputs）。"
    )


@pytest.fixture(scope="module")
def running_server() -> Any:
    """起一个只绑回环的临时 UI 服务，供全模块复用。

    功能：调用 create_server(port=0) 让系统分配空闲端口，后台线程提供服务。
    参数：无。
    返回：生成器，产出 (绑定地址, 端口)。
    异常：端口占用或绑定到非回环地址时由 create_server 自身抛出。
    副作用：启动并关闭一次 HTTP 服务；仅监听 127.0.0.1。
    """
    from stockgroup.ui.server import create_server

    server = create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield host, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ============ 一、绑定与写入口唯一性（宪章第五条 3③④） ============


def test_server_binds_loopback_only(running_server: tuple[str, int]) -> None:
    """服务只绑 127.0.0.1，出现 0.0.0.0 即失败。"""
    host, _port = running_server
    assert host == "127.0.0.1", f"绑定地址必须为 127.0.0.1，实际 {host!r}"


def test_write_entry_hits_exactly_once() -> None:
    """UI 源码目录里写方法定义必须恰好命中 1 处。"""
    pattern = re.compile("|".join(re.escape(t) for t in WRITE_METHOD_TOKENS))
    hits: list[str] = []
    for path in _iter_ui_sources():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                hits.append(f"{path.relative_to(UI_DIR)}:{lineno}")
    assert len(hits) == 1, f"写入口必须恰好 1 处，实际 {len(hits)} 处：{hits}"


def test_no_third_party_runtime_imports() -> None:
    """UI 源码只允许标准库与本项目包，不许引前端框架或第三方运行时。"""
    allowed = set(sys.stdlib_module_names) | {"stockgroup"}
    offenders: list[str] = []
    for path in _iter_ui_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level or node.module is None:
                    continue  # 相对导入只会在本项目包内部
                roots = [node.module.split(".")[0]]
            else:
                continue
            for root in roots:
                if root not in allowed:
                    offenders.append(f"{path.name}:{root}")
    assert not offenders, f"出现非标准库依赖：{offenders}"


# ============ 二、/api/* 回环校验（宪章第五条 2） ============


def test_api_rejects_cross_origin(running_server: tuple[str, int]) -> None:
    """非回环来源访问 /api/* 一律 403。"""
    _host, port = running_server
    status, _headers, payload = _request(
        port, "GET", "/api/run-status", headers={"Origin": "http://evil.example"}
    )
    assert status == 403, f"非回环 Origin 必须 403，实际 {status}，响应 {payload!r}"


def test_api_rejects_loopback_origin_on_other_port(
    running_server: tuple[str, int],
) -> None:
    """回环主机但端口不符的 Origin 也要拒，防端口混淆。"""
    _host, port = running_server
    wrong = f"http://127.0.0.1:{port + 1}"
    status, _headers, _payload = _request(
        port, "GET", "/api/run-status", headers={"Origin": wrong}
    )
    assert status == 403, f"端口不符的 Origin 必须 403，实际 {status}"


def test_api_allows_loopback_origin(running_server: tuple[str, int]) -> None:
    """本页自己发起的回环 Origin 必须放行。"""
    _host, port = running_server
    status, _headers, payload = _request(
        port, "GET", "/api/run-status", headers={"Origin": f"http://127.0.0.1:{port}"}
    )
    assert status == 200, f"回环 Origin 必须 200，实际 {status}，响应 {payload!r}"
    data = json.loads(payload.decode("utf-8"))
    assert "overall_status" in data, f"响应缺 overall_status：{data}"


def test_api_unknown_route_is_404(running_server: tuple[str, int]) -> None:
    """未注册的 /api 路径返回 404，不落到静态处理。"""
    _host, port = running_server
    status, _headers, _payload = _request(port, "GET", "/api/not-a-route")
    assert status == 404, f"未知 /api 路由必须 404，实际 {status}"


# ============ 三、唯一写入口 = 真起 CLI 子进程（契约 §13.8 / §13.11 的 A 方案） ============

# 本组用例固定的「库中最新交易日」。用常量而不是真实库值，避免真实数据换日后
# 用例跟着漂移；与系统当天刻意不同，便于断言启动的是最新交易日而非服务器当日。
LATEST_TRADE_DATE: str = "2026-12-18"


def _pin_latest_trade_date(monkeypatch: pytest.MonkeyPatch, latest: str) -> None:
    """把服务端读到的「最新交易日」钉成指定值，并把时钟钉到另一天。

    功能：POST /api/run 的 as_of 必须来自 `read_bar_latest_date()`（与页面同源），
          不是 `today_dashed()`。本函数同时替换两者：若实现退回服务器时钟，
          断言会立刻看到 2026-12-19 而不是 2026-12-18。
    参数：
        monkeypatch: pytest 的 monkeypatch（用例结束自动还原）。
        latest: 要钉成的最新交易日，形如 2026-12-18。
    返回：无。
    异常：无。
    副作用：改三个模块属性，用后自动还原。
    """
    from stockgroup.ui import server as srv
    from stockgroup.ui import sources as ui_sources

    monkeypatch.setattr(
        srv,
        "read_bar_latest_date",
        lambda: {"ok": True, "date": latest, "source": "bar", "error": None},
    )
    monkeypatch.setattr(ui_sources, "today_dashed", lambda: "2026-12-19")
    # 若实现回退成 import today_dashed 后直接调用，这里也必须钉成 12-19
    monkeypatch.setattr(srv, "today_dashed", lambda: "2026-12-19", raising=False)


@pytest.fixture
def out_root() -> Any:
    """在仓库内自建一个临时 outputs 根目录。

    功能：本组用例会查/造 `data/outputs/<跑批日>/.lock`，绝不能落在真实 data/ 下，
          否则测试会污染真实产物目录、留下假锁挡住真跑。
          **不用 pytest 的 tmp_path**：本机 DSH 沙箱下 pytest 建临时目录会报
          `PermissionError: [WinError 5]`（同一根因也让
          `tests/integration/test_20261204_seed_replay.py` 的 4 个用例 error）。
          **也不用 tempfile.mkdtemp**：实测它建出来的目录在该沙箱里自己不可写
          （在其下 mkdir / 写文件一律 WinError 5），而用 `Path.mkdir` 建的目录正常，
          故这里用确定性目录名 + mkdir。
    参数：无。
    返回：生成器，产出临时 outputs 根目录。
    异常：目录创建失败由 mkdir 抛出（不应静默跳过）。
    副作用：在 `data/tmp/` 下建一个以 `_w217_` 开头的目录，用例结束整目录删除。
    """
    import shutil
    import uuid

    from stockgroup import config as _config

    base = Path(_config.TMP_DIR)
    root = base / f"_w217_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _redirect_outputs(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    """把产物目录、库、临时目录、采集目录与派生层两块一起指向本用例的临时目录。

    功能：`POST /api/run` 现在会在起子进程之前调用
          `stockgroup/ui/rollback.py::prepare()` **整库复制** `config.DB_PATH`，
          W136 起还会把采集落盘目录整目录复制进快照。
          只隔离 `OUTPUTS_DIR` 的后果都不轻：跑测试时反复复制仓库里那本
          433 MB 真库；临时快照被写进真实的 `data/tmp/rollback/`；一旦某用例
          走到 abort/restore，还会拿快照覆盖真库与真实 `data/collect/`。
          W282 起回滚扩到派生层两块（需求 B-06），故六处一起指走：
            ① `OUTPUTS_DIR`      → `root`（`.lock` 与当日产物目录）
            ② `DB_PATH`          → `root/"db/stockgroup.db"`（几 KB 假库）
            ③ `TMP_DIR`          → `root/"tmp"`（快照根与 skip flag）
            ④ `COLLECT_OUT_DIR`  → `root/"collect"`（采集落盘目录）
            ⑤ `DATA_HUB_BUILT_DIR` → `root/"hub"`（派生层目录）
            ⑥ `HUB_DB_PATH`       → `root/"hub_db/stockgroup_hub.db"`（派生层库）
    参数：
        monkeypatch: pytest 的 monkeypatch（用例结束自动还原）。
        root: `out_root` fixture 给出的临时目录。
    返回：该临时目录。
    异常：
        AssertionError: 指完后 `config.DB_PATH` 仍落在仓库 `data/` 下时抛出
            （说明隔离没生效，绝不能让这种状态继续跑下去）。
    副作用：改三个模块级常量的指向并建一个假库，用后由 monkeypatch 自动还原。
    """
    monkeypatch.setattr("stockgroup.config.OUTPUTS_DIR", root)
    fake_db = _make_fake_db(root / "db" / "stockgroup.db")
    monkeypatch.setattr("stockgroup.config.DB_PATH", fake_db)
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("stockgroup.config.TMP_DIR", tmp_dir)
    monkeypatch.setattr("stockgroup.config.COLLECT_OUT_DIR", root / "collect")
    monkeypatch.setattr("stockgroup.config.DATA_HUB_BUILT_DIR", root / "hub")
    monkeypatch.setattr(
        "stockgroup.config.HUB_DB_PATH", root / "hub_db" / "stockgroup_hub.db"
    )
    _assert_db_not_real()
    return root


class _FakeProc:
    """替身进程：只实现被服务端用到的 `pid` 与 `poll()`。"""

    def __init__(self, pid: int = 4321) -> None:
        self.pid = pid

    def poll(self) -> None:
        """始终报「还在跑」，避免服务端把替身判成秒退。"""
        return


class _FastExitProc:
    """替身进程：一被轮询就报指定的退出码（模拟 CLI 遇 skip flag 立即退出）。"""

    def __init__(self, exit_code: int, pid: int = 4321) -> None:
        self.pid = pid
        self.exit_code = exit_code

    def poll(self) -> int:
        """报出预设退出码，触发服务端走「未确认到锁」分支。"""
        return self.exit_code


@contextmanager
def _fresh_server() -> Any:
    """起一个本用例专用的临时 UI 服务（不共享模块级 running_server）。

    功能：用于需要干净「本次启动的 as_of」进程内状态的用例，避免模块级
          服务上残留的前序用例启动记录污染断言。
    参数：无。
    返回：生成器，产出 (绑定地址, 端口)。
    异常：绑定失败由 create_server 抛出。
    副作用：起/停一次只绑 127.0.0.1 的 HTTP 服务。
    """
    from stockgroup.ui.server import create_server

    server = create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield host, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _write_progress(root: Path, compact: str, payload: dict[str, Any]) -> Path:
    """在临时 outputs 根目录的指定日期目录下写一份 run_progress.json。

    功能：构造「进度文件已存在」的夹具，供已完成判定与目录定位断言使用。
    参数：
        root: `out_root` fixture 给出的临时 outputs 根。
        compact: 紧凑日期串，如 20261218。
        payload: 要写入的进度字典。
    返回：写出的进度文件路径。
    异常：写文件失败由 write_text 抛出。
    副作用：在临时目录内写一个 JSON 文件（不触碰真实 data/outputs/）。
    """
    day_dir = root / compact
    day_dir.mkdir(parents=True, exist_ok=True)
    path = day_dir / "run_progress.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _fake_popen_factory(
    lock_path: Path,
    calls: list[list[str]],
    *,
    create_lock: bool = True,
    pid: int = 4321,
) -> Any:
    """造一个会记录调用、并按需写出 CLI 锁文件的 Popen 替身。

    功能：真实 Popen 会去跑整条流水线（几十秒且会写库），测试不能真起；
          但服务端判定「启动成功」的依据是 **CLI 的 .lock 是否出现**，
          所以替身必须在被调用时把锁文件写出来，才能走到 202 那条分支。
    参数：
        lock_path: 本次跑批日对应的 CLI 锁文件路径。
        calls: 收集每次调用参数表的列表，供断言命令行是否与预期逐字一致。
        create_lock: 是否模拟 CLI 阶段 0 取锁成功（False 用来越权测试「没取到锁」）。
        pid: 替身进程号。
    返回：
        可直接替换 subprocess.Popen 的可调用对象。
    异常：无。
    副作用：写一个锁文件（在临时目录内）。
    """

    def _fake_popen(argv: list[str], **_kwargs: Any) -> _FakeProc:
        calls.append(list(argv))
        if create_lock:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text(f"pid={pid} at=test\n", encoding="utf-8")
        return _FakeProc(pid)

    return _fake_popen


def test_post_run_starts_real_cli_subprocess(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """POST /api/run 必须真起 `python -m stockgroup run <当日>`，返回 202 且 started=true。

    这是「写入口接通」的核心断言：旧实现恒 501，本用例能把它与 501 区分开。
    """
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    lock_path = srv._run_lock_path(LATEST_TRADE_DATE)
    calls: list[list[str]] = []
    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen_factory(lock_path, calls))

    _host, port = running_server
    status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))

    assert status == 202, f"启动成功必须 202（不是 501），实际 {status}，响应 {data}"
    assert data["ok"] is True, f"必须 ok=True，实际 {data}"
    assert data["started"] is True, f"必须 started=True，实际 {data}"
    assert data["pid"] == 4321, f"响应须给出真实 pid，实际 {data}"
    assert len(calls) == 1, f"必须恰好起一次子进程，实际 {len(calls)} 次"
    assert calls[0][-1] == "--commit", f"argv 末尾必须是 --commit，实际 {calls[0]}"
    # 反向守卫：501 已经不可能是这条端点的正常返回
    assert status != 501


def test_post_run_command_field_matches_actual_argv(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """响应体的 `command` 必须与实际拼出的命令行逐字一致，不许写别的命令。"""
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    lock_path = srv._run_lock_path(LATEST_TRADE_DATE)
    calls: list[list[str]] = []
    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen_factory(lock_path, calls))

    _host, port = running_server
    status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))
    today = LATEST_TRADE_DATE

    assert status == 202, f"实际 {status}，响应 {data}"
    assert calls, "没有起子进程，断言会空转"
    argv = calls[0]
    assert argv == [sys.executable, "-m", "stockgroup", "run", today, "--commit"], (
        f"子进程参数必须是解释器 + -m stockgroup run <最新交易日> --commit，实际 {argv}"
    )
    assert argv[-1] == "--commit", f"argv 末尾必须是 --commit，实际 {argv}"
    assert data["command"] == f"python -m stockgroup run {today} --commit", (
        f"command 字段与实际命令不一致：{data['command']}"
    )
    # 不允许出现「占位符当日」这种糊弄写法
    assert "<当日>" not in data["command"]


def test_post_run_conflict_when_cli_lock_held(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """CLI 锁已存在时必须 409，且**一次子进程都不许起**（不排队、不并发）。"""
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    lock_path = srv._run_lock_path(LATEST_TRADE_DATE)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text("pid=999 at=test\n", encoding="utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen_factory(lock_path, calls))

    _host, port = running_server
    status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))

    assert status == 409, f"锁被占必须 409，实际 {status}，响应 {data}"
    assert data["started"] is False, f"被拒时不得报 started=true，实际 {data}"
    assert data["ok"] is False, f"被拒时 ok 必须为 False，实际 {data}"
    assert calls == [], f"锁已存在时不许起子进程，实际起了 {len(calls)} 次"
    assert "lock_file" in data, f"被拒时须指明是哪把锁，实际 {data}"


def test_post_run_second_concurrent_request_is_409(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """同一时刻第二个 POST 必须 409——用进程内启动窗口互斥模拟「第一个还在起」。"""
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    lock_path = srv._run_lock_path(LATEST_TRADE_DATE)
    calls: list[list[str]] = []
    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen_factory(lock_path, calls))

    _host, port = running_server
    # 占住「正在起子进程」的窗口，模拟第一个请求尚未返回
    acquired = srv._SPAWN_MUTEX.acquire(blocking=False)
    assert acquired, "互斥锁应可立即取得（前置条件）"
    try:
        status, _headers, payload = _request(port, "POST", "/api/run")
    finally:
        srv._SPAWN_MUTEX.release()
    data = json.loads(payload.decode("utf-8"))

    assert status == 409, f"并发第二个必须 409，实际 {status}，响应 {data}"
    assert data["started"] is False, f"并发被拒时不得报 started=true，实际 {data}"
    assert calls == [], f"并发被拒时不许起子进程，实际起了 {len(calls)} 次"


def test_post_run_reports_failure_when_lock_never_appears(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """子进程起了但限时内没拿到锁 → 不得谎报成功（ok/started 必须为 False）。"""
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    lock_path = srv._run_lock_path(LATEST_TRADE_DATE)
    calls: list[list[str]] = []
    # create_lock=False：替身永远不写出 .lock，模拟「起了但没在跑流水线」
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        _fake_popen_factory(lock_path, calls, create_lock=False),
    )
    # 把等待窗口压到极短，避免用例拖时间
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 0.2)

    _host, port = running_server
    status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))

    assert status == 409, f"没确认到锁必须如实报冲突/失败，实际 {status}，响应 {data}"
    assert data["started"] is False, f"没拿到锁绝不能报 started=true，实际 {data}"
    assert data["ok"] is False, f"没拿到锁绝不能报 ok=true，实际 {data}"
    assert len(calls) == 1, "这一条是「起了但没取到锁」，应当恰好起过一次"


def test_post_run_ignores_business_params(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """请求体里的业务参数一律不采纳，日期取库中最新交易日。

    注意：必须同样替换 Popen 并把 OUTPUTS_DIR 指向临时目录——
    早期版本漏了这两步，会让用例真的起一个 CLI 子进程、
    往真实 `data/outputs/<当日>/` 写锁与进度文件，污染真实产物目录。
    """
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    lock_path = srv._run_lock_path(LATEST_TRADE_DATE)
    calls: list[list[str]] = []
    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen_factory(lock_path, calls))

    _host, port = running_server
    body = json.dumps({"date": "2020-01-01", "send_mail": True}).encode("utf-8")
    status, _headers, payload = _request(
        port,
        "POST",
        "/api/run",
        headers={"Content-Type": "application/json"},
        body=body,
    )
    data = json.loads(payload.decode("utf-8"))

    assert status == 202, f"替身已取到锁，应当 202，实际 {status}，响应 {data}"
    assert data["date_source"] == "bar", f"日期必须取库中最新交易日，实际 {data}"
    assert data["date"] == LATEST_TRADE_DATE, f"日期必须是最新交易日，实际 {data}"
    assert "2020-01-01" not in payload.decode("utf-8"), "请求体日期不得被采纳"
    assert calls and "2020-01-01" not in calls[0], (
        f"请求体日期不得进命令行，实际 {calls}"
    )
    assert "send_mail" not in payload.decode("utf-8"), "请求体开关不得回显"


def test_post_run_uses_latest_trade_date_not_server_today(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """启动的 as_of 必须是库中最新的交易日，不是服务器当天的日期。

    特意把时钟（2026-12-19）与最新交易日（2026-12-18）造成不同值：
    若实现退回 `today_dashed()`，argv 里就会是 2026-12-19，本用例立即红。
    """
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, "2026-12-18")
    lock_path = srv._run_lock_path("2026-12-18")
    calls: list[list[str]] = []
    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen_factory(lock_path, calls))

    _host, port = running_server
    status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))

    assert status == 202, f"实际 {status}，响应 {data}"
    assert len(calls) == 1, f"必须恰好起一次子进程，实际 {len(calls)} 次"
    argv = calls[0]
    assert argv == [
        sys.executable,
        "-m",
        "stockgroup",
        "run",
        "2026-12-18",
        "--commit",
    ], f"argv 必须用最新交易日 2026-12-18 而不是系统当天 2026-12-19：{argv}"
    assert "2026-12-19" not in argv, f"argv 里不得出现服务器当日：{argv}"
    assert data["date"] == "2026-12-18", f"回包 date 必须是最新交易日：{data}"
    assert data["command"] == "python -m stockgroup run 2026-12-18 --commit", (
        f"command 字段必须用最新交易日并带 --commit：{data}"
    )


def test_post_run_fails_honestly_when_latest_trade_date_unavailable(
    running_server: tuple[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取不到最新交易日时不得猜日期，必须返回失败 JSON 且不起子进程。"""
    from stockgroup.ui import server as srv

    monkeypatch.setattr(
        srv,
        "read_bar_latest_date",
        lambda: {
            "ok": True,
            "date": "2026-12-20",
            "source": "server",
            "error": "bar 表无 daily 行，数据日回退为服务器当日",
        },
    )
    calls: list[list[str]] = []
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        _fake_popen_factory(srv._run_lock_path("2026-12-20"), calls),
    )

    _host, port = running_server
    status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))

    assert status == 503, f"取不到最新交易日应如实报 503，实际 {status}，响应 {data}"
    assert data["ok"] is False and data["started"] is False, f"不得报启动成功：{data}"
    assert "取不到最新交易日" in data["reason"], f"reason 必须写明原因：{data}"
    assert data.get("date_source") == "unavailable", f"date_source 不得伪称 bar：{data}"
    assert calls == [], f"取不到最新交易日时不许起子进程，实际起了 {len(calls)} 次"


def test_run_argv_and_command_text_include_commit() -> None:
    """底层拼装函数：argv 末尾恒为 --commit，文案与 argv 逐字对应。"""
    from stockgroup.ui import server as srv

    as_of = "2026-12-18"
    assert srv._run_argv(as_of) == [
        sys.executable,
        "-m",
        "stockgroup",
        "run",
        as_of,
        "--commit",
    ]
    assert srv._run_argv(as_of)[-1] == "--commit"
    assert srv._run_command_text(as_of) == f"python -m stockgroup run {as_of} --commit"


def test_post_run_already_completed_is_200_not_error(
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """skip flag 导致子进程 exit_code=1 且进度文件确认已完成 → 200「已完成，未重跑」。

    两条判定依据必须同时成立：退出码 1 + progress 文件 overall_status=SUCCESS 且
    各阶段全 OK/SKIP；并且不以 --force 自动重跑。
    """
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    _write_progress(
        out_root,
        "20261218",
        {
            "as_of": LATEST_TRADE_DATE,
            "overall_status": "SUCCESS",
            "exit_code": 0,
            "error": None,
            "stages": [
                {"name": "采集行情", "status": "OK"},
                {"name": "报告", "status": "OK"},
                {"name": "邮件", "status": "SKIP"},
            ],
        },
    )
    calls: list[list[str]] = []

    def _fake_popen(argv: list[str], **_kwargs: Any) -> _FastExitProc:
        calls.append(list(argv))
        return _FastExitProc(1)

    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 0.2)

    with _fresh_server() as (_host, port):
        status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))

    assert status == 200, f"已完成应回 200，实际 {status}，响应 {data}"
    assert data["ok"] is True and data["started"] is False, f"不得报启动成功：{data}"
    assert data.get("completed") is True, f"必须带 completed=true 供前端区分：{data}"
    assert "已完成" in data["reason"], f"reason 必须写明已完成：{data}"
    assert LATEST_TRADE_DATE in data["reason"], f"reason 必须写明日期：{data}"
    assert data["date"] == LATEST_TRADE_DATE, f"date 必须照旧如实填：{data}"
    assert data["date_source"] == "bar", f"date_source 必须照旧如实填：{data}"
    assert len(calls) == 1, f"应恰好起过一次，实际 {len(calls)} 次"
    argv = calls[0]
    assert argv == [
        sys.executable,
        "-m",
        "stockgroup",
        "run",
        LATEST_TRADE_DATE,
        "--commit",
    ], f"argv 不得被自动加上 --force：{argv}"
    assert "--force" not in argv, f"不得自动 --force：{argv}"


def test_post_run_fast_exit_without_completed_progress_is_still_failure(
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """仅 exit_code=1 但进度文件不是 SUCCESS/全 OK-SKIP → 仍按真失败报 500。"""
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    _write_progress(
        out_root,
        "20261218",
        {
            "as_of": LATEST_TRADE_DATE,
            "overall_status": "FAILED",
            "exit_code": 1,
            "error": {"code": "skip_blocked", "stage": "启动"},
            "stages": [{"name": "采集行情", "status": "FAIL"}],
        },
    )
    calls: list[list[str]] = []

    def _fake_popen(argv: list[str], **_kwargs: Any) -> _FastExitProc:
        calls.append(list(argv))
        return _FastExitProc(1)

    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 0.2)

    with _fresh_server() as (_host, port):
        status, _headers, payload = _request(port, "POST", "/api/run")
    data = json.loads(payload.decode("utf-8"))

    assert status == 500, f"未确认完成必须按真失败报 500，实际 {status}，响应 {data}"
    assert data["ok"] is False and data["started"] is False, f"不得报成功：{data}"
    assert data.get("completed") is not True, f"不得误判为已完成：{data}"
    assert "子进程立即退出" in data["reason"], f"必须如实报立即退出：{data}"
    assert len(calls) == 1, f"应恰好起过一次，实际 {len(calls)} 次"
    assert "--force" not in calls[0], f"不得自动 --force：{calls[0]}"


def test_run_status_reads_launched_as_of_directory(
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """/api/run-status 读「本次按钮启动的 as_of」目录，不串服务器当日目录。"""
    from stockgroup.ui import server as srv

    _redirect_outputs(monkeypatch, out_root)
    _pin_latest_trade_date(monkeypatch, LATEST_TRADE_DATE)
    # 启动日目录：进度 SUCCESS + 专属标记
    _write_progress(
        out_root,
        "20261218",
        {
            "as_of": LATEST_TRADE_DATE,
            "overall_status": "SUCCESS",
            "exit_code": 0,
            "error": None,
            "stages": [{"name": "标记应来自20261218", "status": "OK"}],
        },
    )
    # 服务器当日目录（today_dashed 钉成 2026-12-19）：进度 FAILED + 另一标记
    _write_progress(
        out_root,
        "20261219",
        {
            "as_of": "2026-12-19",
            "overall_status": "FAILED",
            "exit_code": 3,
            "error": {"code": "data_missing", "stage": "数据门禁"},
            "stages": [{"name": "标记不应出现", "status": "FAIL"}],
        },
    )
    lock_path = srv._run_lock_path(LATEST_TRADE_DATE)
    calls: list[list[str]] = []
    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen_factory(lock_path, calls))

    with _fresh_server() as (_host, port):
        started_status, _headers, started_payload = _request(port, "POST", "/api/run")
        assert started_status == 202, (
            f"先确认启动受理，实际 {started_status}：{started_payload!r}"
        )
        status, _headers, payload = _request(port, "GET", "/api/run-status")
    data = json.loads(payload.decode("utf-8"))
    text = payload.decode("utf-8")

    assert status == 200, f"实际 {status}，响应 {data}"
    assert data["overall_status"] == "SUCCESS", f"必须读 20261218 的进度：{data}"
    assert (data["progress"] or {}).get("stages", [{}])[0].get(
        "name"
    ) == "标记应来自20261218", f"进度内容必须来自 20261218：{data}"
    assert "标记不应出现" not in text, "不得串到服务器当日 20261219 的进度文件"
    assert data["run_date"] == LATEST_TRADE_DATE, f"run_date 必须用启动的 as_of：{data}"
    assert data["run_date_compact"] == "20261218", f"run_date_compact 必须一致：{data}"
    assert data["date"] == LATEST_TRADE_DATE, f"date 必须写明：{data}"
    assert data["date_source"] == "launch_record", f"须注明来源为启动记录：{data}"

    # 读到终态后启动记录已清理：下一次请求回落到最新交易日口径并写明 date_source
    with _fresh_server() as (_host, port):
        status2, _headers, payload2 = _request(port, "GET", "/api/run-status")
    data2 = json.loads(payload2.decode("utf-8"))
    assert status2 == 200, f"实际 {status2}，响应 {data2}"
    assert data2["date"] == LATEST_TRADE_DATE, f"回落最新交易日：{data2}"
    assert data2["date_source"] == "bar", f"回落时须写明 date_source=bar：{data2}"
    assert data2["run_date_compact"] == "20261218", f"回落读最新交易日目录：{data2}"


def test_post_unknown_api_is_404(running_server: tuple[str, int]) -> None:
    """未注册的 POST 路径返回 404，不执行任何写入。"""
    _host, port = running_server
    status, _headers, _payload = _request(port, "POST", "/api/anything")
    assert status == 404, f"未知 POST 路由必须 404，实际 {status}"


def _sha256_file(path: Path) -> str:
    """算文件的 sha256（分块读，真库 433 MB 也不吃内存）。

    功能：给「真库一个字节都没动」提供可比的指纹。
    参数：
        path: 目标文件。
    返回：十六进制摘要；文件不存在时返回空串。
    异常：读取失败由 open 抛出。
    副作用：只读。
    """
    import hashlib

    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_prepare_snapshots_fake_db_and_never_touches_real_db(
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """启动前快照必须只复制隔离出来的假库，真库跑前跑后逐字节不变。

    功能：这是「隔离生效」的反证。`POST /api/run` 在起子进程前会
          `rollback.prepare()` 整库复制 `config.DB_PATH`：
          ① 快照里的库必须与假库内容一致（sha256 相同），证明复制的是假库；
          ② 仓库里真实 `data/stockgroup.db` 的 sha256 跑前跑后必须相同，
             证明整条路径根本没打开过真库；
          ③ 快照必须落在隔离出来的 `config.TMP_DIR` 下，不许写进真实
             `data/tmp/rollback/`。
    参数：
        monkeypatch: pytest 的 monkeypatch（用例结束自动还原）。
        out_root: 临时目录（`data/tmp/_w217_<uuid>`）。
    返回：无。
    异常：任一条件不满足即 AssertionError。
    副作用：在临时目录里写快照；只读真库一次用于算摘要。
    """
    from stockgroup import config as _config
    from stockgroup.ui import rollback

    real_db = Path(_config.DATA_DIR) / "stockgroup.db"
    real_before = _sha256_file(real_db)

    _redirect_outputs(monkeypatch, out_root)
    fake_db = Path(_config.DB_PATH)
    fake_sha = _sha256_file(fake_db)
    assert fake_sha, "前置：隔离出来的假库必须存在"

    snap = rollback.prepare("2026-12-18", "20261218")
    try:
        assert snap.db_copy is not None and snap.db_copy.is_file(), (
            f"快照里必须有库副本，实际 {snap}"
        )
        assert _sha256_file(snap.db_copy) == fake_sha, (
            "快照里的库必须就是隔离出来的假库（sha256 不一致说明复制了别的库）"
        )
        snap_root = rollback.snapshot_root().resolve()
        assert snap.dir_path.resolve().parent == snap_root, (
            f"快照必须落在隔离的 TMP_DIR 下，实际 {snap.dir_path}，根 {snap_root}"
        )
        assert snap_root == (out_root / "tmp" / "rollback").resolve(), (
            f"快照根必须来自隔离的 TMP_DIR，实际 {snap_root}"
        )
    finally:
        rollback.discard(snap)

    assert _sha256_file(real_db) == real_before, (
        f"真库 {real_db} 在快照期间被读改：跑前 {real_before}，跑后 "
        f"{_sha256_file(real_db)}（隔离没生效）"
    )


def test_redirect_outputs_isolates_db_tmp_and_collect(
    monkeypatch: pytest.MonkeyPatch,
    out_root: Path,
) -> None:
    """`_redirect_outputs()` 必须把库、临时目录、采集目录一起指走，不是只指产物目录。"""
    from stockgroup import config as _config

    _redirect_outputs(monkeypatch, out_root)

    assert Path(_config.OUTPUTS_DIR) == out_root, (
        f"产物目录须指向临时根：{_config.OUTPUTS_DIR}"
    )
    assert Path(_config.DB_PATH) == out_root / "db" / "stockgroup.db", (
        f"库须指向临时目录里的假库，实际 {_config.DB_PATH}"
    )
    assert Path(_config.TMP_DIR) == out_root / "tmp", (
        f"临时目录须指向临时根下的 tmp，实际 {_config.TMP_DIR}"
    )
    assert Path(_config.COLLECT_OUT_DIR) == out_root / "collect", (
        "采集目录须指向临时根下的 collect（W136 起它也进快照，"
        f"不指走会复制真实 data/collect/），实际 {_config.COLLECT_OUT_DIR}"
    )
    assert Path(_config.DATA_HUB_BUILT_DIR) == out_root / "hub", (
        "派生层目录须指向临时根下的 hub（W282 起它也进快照，"
        f"不指走会复制真实 data/hub/），实际 {_config.DATA_HUB_BUILT_DIR}"
    )
    assert Path(_config.HUB_DB_PATH) == out_root / "hub_db" / "stockgroup_hub.db", (
        "派生层库须指向临时根下的 hub_db（W282 起它也进快照，"
        f"不指走会复制真实 data/stockgroup_hub.db），实际 {_config.HUB_DB_PATH}"
    )
    assert Path(_config.DB_PATH).is_file(), "假库必须真的建出来"
    # 隔离后仍能算作「不是真库」——这一条同时守住守卫本身没写错
    _assert_db_not_real()


# ============ 四、四页路由与空态 ============


@pytest.mark.parametrize(
    ("path", "title_fragment"),
    [
        ("/", "持仓情况"),
        ("/trading", "交易计划"),
        ("/screen", "候选股票"),
        ("/issues", "异常情况"),
    ],
)
def test_pages_render(
    running_server: tuple[str, int], path: str, title_fragment: str
) -> None:
    """四页都能以 text/html 渲染，且页面标题含各自页名。"""
    _host, port = running_server
    status, headers, payload = _request(port, "GET", path)
    assert status == 200, f"{path} 必须 200，实际 {status}"
    assert headers.get("content-type", "").startswith("text/html"), headers.get(
        "content-type"
    )
    text = payload.decode("utf-8")
    assert title_fragment in text, f"{path} 页面应出现「{title_fragment}」"
    assert '<a class="skip-link" href="#main">' in text, f"{path} 缺跳转链接"


def test_pages_carry_no_fabricated_values(running_server: tuple[str, int]) -> None:
    """页面不得出现原型里的排版示例值——没有真数据就只能空态。"""
    _host, port = running_server
    for path in ("/", "/trading", "/screen", "/issues"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        for fake in PROTOTYPE_FAKE_VALUES:
            assert fake not in text, f"{path} 出现原型示例值 {fake!r}，属于写死假数据"


def test_pages_declare_empty_state(running_server: tuple[str, int]) -> None:
    """每页都必须把「有数据」或「为什么没有」写清楚，不允许空白页。

    功能：真库已持仓/有成交，异常页的 gates 与 screen 产物仍可能缺；无论哪一侧，
          页面都要给出明确措辞（空态、未落盘、未生成等），不能留白。
    参数：
        running_server: 已起的本地服务 (host, port)。
    返回：无。
    异常：不符即 AssertionError。
    副作用：只发 HTTP GET，不写盘。
    """
    _host, port = running_server
    markers = ("暂无", "空态", "未接入", "未落盘", "未生成", "0 行")
    for path in ("/", "/trading", "/screen", "/issues"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        # W149：首页有真数据时不再写「0 行」这类空态话术，改由 KPI 主数字坐实，
        # 因此「有数据」也算把话说清楚——判据是页面要么报空态、要么给出真数字。
        has_numbers = 'class="kpi-lead"' in text and 'data-account="' in text
        # 2026-12-28：/issues 在 gates/screen 真产物落盘后也不再出现空态文案，
        # 改由「数据表 + 状态徽章」坐实有数据，与首页同一判据；真空白页仍会被拦。
        has_tables = '<table class="data">' in text and 'class="badge' in text
        assert has_numbers or has_tables or any(marker in text for marker in markers), (
            f"{path} 既无真实数据说明也无空态文案"
        )
        assert "<section" in text and len(text) > 4000, f"{path} 页面结构缺失或过短"


def test_nav_marks_current_page(running_server: tuple[str, int]) -> None:
    """导航四项、当前页恰好一个 aria-current。"""
    _host, port = running_server
    for path in ("/", "/trading", "/screen", "/issues"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        assert text.count('class="rail__link"') == 4, f"{path} 导航必须恰好 4 项"
        assert text.count('aria-current="page"') == 1, f"{path} 当前页标记必须恰好 1 处"


# ============ 五、只读静态（白名单，不可穿越） ============


def test_static_serves_tokens_css(running_server: tuple[str, int]) -> None:
    """设计令牌 CSS 可从 /static/tokens.css 取到。"""
    _host, port = running_server
    status, headers, payload = _request(port, "GET", "/static/tokens.css")
    assert status == 200, f"/static/tokens.css 必须 200，实际 {status}"
    assert headers.get("content-type", "").startswith("text/css"), headers.get(
        "content-type"
    )
    assert b"--primary-600" in payload, "取到的不是 tokens.css"


def test_static_serves_app_css(running_server: tuple[str, int]) -> None:
    """组件样式可从 /static/prototypes/app.css 取到（与原型路径布局一致）。"""
    _host, port = running_server
    status, _headers, payload = _request(port, "GET", "/static/prototypes/app.css")
    assert status == 200, f"/static/prototypes/app.css 必须 200，实际 {status}"
    assert b".rail__link" in payload, "取到的不是 app.css"


def test_static_serves_page_fixes_css(running_server: tuple[str, int]) -> None:
    """视图层兼容补丁可从 /static/page-fixes.css 取到，且只含桌面规则。"""
    _host, port = running_server
    status, headers, payload = _request(port, "GET", "/static/page-fixes.css")
    assert status == 200, f"/static/page-fixes.css 必须 200，实际 {status}"
    assert headers.get("content-type", "").startswith("text/css"), headers.get(
        "content-type"
    )
    text = payload.decode("utf-8")
    assert ".statusrow--triple" in text, "缺三列修饰类，三列真数据表会被四列栅格错排"
    # 用户 2026-12-11 拍板只做电脑桌面，补丁里不得再出现窄屏媒体查询
    # （注释里提到该词是说明，判据只认真正的规则写法 max-width: 与 @media）
    assert "max-width:" not in text, (
        "page-fixes.css 不得含 max-width 窄屏规则（违背桌面-only 拍板）"
    )
    assert "@media" not in text, "page-fixes.css 不得含 @media，补丁只做桌面基础样式"


def test_page_fixes_defines_badge_idle(running_server: tuple[str, int]) -> None:
    """`.badge--idle` 必须由补丁定义，且用中性色令牌而非硬编码色值。

    背景：app.css 定义了 badge--a/b/c/d/full/lite/none/live/exit-*/pending/
    running/ok/fail/skip，**唯独缺 badge--idle**，而原型 00-首页.html 三处
    在用它（用户 2026-12-12 拍板「badge--idle 类由你补丁里补」）。
    """
    _host, port = running_server
    _status, _headers, payload = _request(port, "GET", "/static/page-fixes.css")
    text = payload.decode("utf-8")
    assert ".badge--idle {" in text, "补丁里必须有 .badge--idle 规则"
    # 取该规则块做局部断言，避免整文件里有别的颜色蒙混过关
    block = text.split(".badge--idle {", 1)[1].split("}", 1)[0]
    assert "var(--neutral-700)" in block, (
        "前景必须是 neutral-700（contrast_check.py:113 口径）"
    )
    assert "var(--neutral-100)" in block, "背景必须是 neutral-100（同上）"
    assert "var(--neutral-300)" in block, "边框必须是 neutral-300"
    # 不允许在补丁里出现十六进制硬编码，颜色只能来自 tokens.css
    lowered = block.lower()
    for bad in ("#", "rgb(", "hsl("):
        assert bad not in lowered, (
            f"badge--idle 块内出现硬编码色值 {bad!r}，应只用 tokens 变量"
        )


def test_badges_used_by_pages_are_all_defined(running_server: tuple[str, int]) -> None:
    """页面用到的每个 badge--* 都必须能被某个样式表定义，防止再出现「用了没定义」。

    做法：把三页 HTML 与三张样式表都取下来，抽出页面里出现的 badge--X，
    再检查 X 是否在 app.css 或 page-fixes.css 里有 `.badge--X` 定义。
    """
    _host, port = running_server
    css = ""
    for css_path in ("/static/prototypes/app.css", "/static/page-fixes.css"):
        status, _headers, payload = _request(port, "GET", css_path)
        assert status == 200, f"{css_path} 必须 200，实际 {status}"
        css += payload.decode("utf-8")

    seen: set[str] = set()
    missing: dict[str, str] = {}
    # 判定必须锚到大括号，否则 `.badge--idleX` 会让 `.badge--idle` 子串误命中
    # （实测：改成 .badge--idleX 后，用 `in` 判定的版本仍然绿，是假通过）。
    # 允许种类名与大括号之间任意空白：app.css 里 `.badge--exit-stoploss   {` 是三空格。
    for page in ("/", "/trading", "/screen", "/issues"):
        status, _headers, payload = _request(port, "GET", page)
        assert status == 200, f"{page} 必须 200，实际 {status}"
        html = payload.decode("utf-8")
        for kind in re.findall(r"badge--([a-z0-9_-]+)", html):
            seen.add(kind)
            if re.search(rf"\.badge--{re.escape(kind)}\s*\{{", css) is None:
                missing.setdefault(kind, page)

    assert seen, "页面里一枚徽标都没抽到，正则或页面结构有问题（断言不能空转）"
    assert not missing, f"这些徽标类没有样式定义：{missing}"


@pytest.mark.parametrize(
    "path",
    [
        "/static/../config.py",
        "/static/../../config.py",
        "/static/%2e%2e/config.py",
        "/static/stockgroup/config.py",
        "/static/tokens.css.bak",
    ],
)
def test_static_rejects_anything_outside_whitelist(
    running_server: tuple[str, int], path: str
) -> None:
    """静态只走白名单，任何穿越或非白名单路径一律 404。"""
    _host, port = running_server
    status, _headers, _payload = _request(port, "GET", path)
    assert status == 404, f"{path} 必须 404，实际 {status}"


# ============ 六、响应安全头 ============


def test_security_headers_present(running_server: tuple[str, int]) -> None:
    """HTML 响应带 nosniff 与同源策略头，防被外部页面套壳取数。"""
    _host, port = running_server
    _status, headers, _payload = _request(port, "GET", "/")
    assert headers.get("x-content-type-options") == "nosniff"
    assert "content-security-policy" in headers
    assert headers.get("referrer-policy") == "same-origin"


# ============ 七、数据日口径（用户 2026-12-12 拍板：默认显示 12-09） ============


def test_as_of_comes_from_bar_not_clock() -> None:
    """数据日必须取库中 bar 最新交易日，不能取服务器当日。

    依据：用户 2026-12-12 拍板「看板默认显示12-09」，而库里 bar 最新交易日
    正是 2026-12-09。若哪天有人把它改回 date.today()，本测试立即红。
    """
    from stockgroup.ui.sources import read_bar_latest_date

    latest = read_bar_latest_date()
    assert latest["ok"] is True, f"读取失败：{latest['error']}"
    assert latest["source"] == "bar", (
        f"数据日来源应为 bar，实际 {latest['source']}（error={latest['error']}）"
    )
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", latest["date"]), (
        f"日期格式不对：{latest['date']}"
    )


def test_as_of_and_run_date_are_separate_fields() -> None:
    """数据日与跑批日必须是两个独立字段，各自锁定来源。

    数据日回答「数据到哪天」，跑批日回答「哪一天跑批」。
    契约 §9.1 规定进度文件落在 data/outputs/<跑批日>/，两者不必不同日。
    正确口径是分别锁来源，而不是断言「数据日 != 今天」：真库每日导完当日
    数据后 bar 最新交易日就是今天，这个断言从当天起必然变红（W175 修正）。
    功能：组合断言快照的日期字段。
    参数：无。
    返回：无（断言失败即抛 AssertionError）。
    异常：AssertionError（任一日期口径不符）。
    副作用：collect_snapshot() 只读库与磁盘，不写任何文件。
    """
    from stockgroup.ui.sources import (
        collect_snapshot,
        read_bar_latest_date,
        today_dashed,
    )

    snap = collect_snapshot()
    # ① 跑批日必须 == 服务器当日
    assert snap["run_date"] == today_dashed(), "跑批日必须是服务器当日"
    # ② 数据日按来源分别锁：bar 时必须 == 库中 bar 最新交易日，回退时 == 今天
    if snap["as_of_source"] == "bar":
        latest = read_bar_latest_date()
        assert latest["source"] == "bar", f"bar 来源复核失败：{latest}"
        assert snap["as_of"] == latest["date"], (
            f"as_of={snap['as_of']} 与库中 bar 最新交易日 {latest['date']} 不一致"
        )
    else:
        assert snap["as_of_source"] == "server", (
            f"未知数据日来源：{snap['as_of_source']!r}"
        )
        assert snap["as_of"] == today_dashed(), (
            f"服务器回退时 as_of={snap['as_of']} 应等于今天 {today_dashed()}"
        )
    # 紧凑形式必须与带横线形式指向同一天，不能各取一次时钟
    assert snap["as_of_compact"] == snap["as_of"].replace("-", "")
    assert snap["run_date_compact"] == snap["run_date"].replace("-", "")


def test_page_marks_data_date_and_run_date(running_server: tuple[str, int]) -> None:
    """数据日只在首页顶栏短标签出现 1 处；交易/选股页只留顶栏数据日，异常页仍标两日期。

    W149 口径经 W184 修订（经理 21:14 裁定）：弹窗数据日行已随「多余文字一律不要」
    删除，首页整页「数据日」计数由 2 改为 1（仅顶栏 #dataChip），且弹窗内不得再含
    .modal__dateline；W338（用户 2027-01-02 15:02/15:04）删掉 `/trading` 与
    `/screen` 正文顶部 .pagehead 与页脚说明后，这两页不再出现「跑批日」，
    只保留顶栏「数据日」短标签；`/issues` 的「数据日」「跑批日」断言保留。
    """
    _host, port = running_server

    _status, _headers, payload = _request(port, "GET", "/")
    home = payload.decode("utf-8")
    # W184：顶栏「数据日 MM-DD」短标签是首页唯一一处数据日，弹窗数据日行已删除。
    assert home.count("数据日") == 1, (
        f"首页「数据日」应恰好 1 处（只剩顶栏 chip），实际 {home.count('数据日')} 处"
    )
    chip_count = home.count('id="dataChip"')
    assert chip_count == 1, (
        f"首页数据日短标签 #dataChip 应有且仅有 1 个，实际 {chip_count} 个"
    )
    assert 'class="modal__dateline"' not in home, (
        '首页弹窗已删除数据日行，不应再出现 class="modal__dateline"'
    )
    main = re.search(r'<main class="page" id="main">(.*?)</main>', home, re.DOTALL)
    assert main is not None, "首页缺少正文容器"
    assert "数据日" not in main.group(1), "首页正文不应再写数据日"

    for path in ("/issues",):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        assert "数据日" in text, f"{path} 缺「数据日」标注"
        assert "跑批日" in text, f"{path} 缺「跑批日」标注"
        assert "as_of 20" not in text, f"{path} 仍在用旧文案 as_of，应改为「数据日」"

    # W338：/trading 与 /screen 正文顶部 .pagehead 与页脚说明已删，只留顶栏数据日
    for path in ("/trading", "/screen"):
        _status, _headers, payload = _request(port, "GET", path)
        text = payload.decode("utf-8")
        assert "数据日" in text, f"{path} 顶栏缺「数据日」短标签"
        assert "跑批日" not in text, f"{path} 不应再出现「跑批日」"
        assert "pagehead__kicker" not in text, f"{path} 不应再出现 .pagehead__kicker"
        assert "as_of 20" not in text, f"{path} 仍在用旧文案 as_of，应改为「数据日」"


def test_run_status_exposes_both_dates(running_server: tuple[str, int]) -> None:
    """/api/run-status 必须同时给出两组日期，前端轮询才不会把两者混成一天。"""
    _host, port = running_server
    status, _headers, payload = _request(port, "GET", "/api/run-status")
    assert status == 200
    data = json.loads(payload.decode("utf-8"))
    for key in (
        "as_of",
        "as_of_compact",
        "as_of_source",
        "run_date",
        "run_date_compact",
    ):
        assert key in data, f"/api/run-status 缺字段 {key}"
    assert data["as_of_compact"] == data["as_of"].replace("-", "")
    assert data["run_date_compact"] == data["run_date"].replace("-", "")


def test_lag_between_meta_and_bar_is_no_longer_shown(
    running_server: tuple[str, int],
) -> None:
    """W139b：行情层交付块整块删除后，首页不再展示 meta 与 bar 的日期差。

    原用例要求页面「必须写明」两者不同步（2026-12-11 实测差 2 天）。用户
    2026-12-20 要求首页只留持仓、资金曲线与右下角按钮，那条提示随 01 区块
    一并删除，故此处改为守住「首页不再出现该提示」，同时确认两个日期
    仍由 /api/run-status 分别给出——披露位置变了，口径数据没丢。
    """
    from stockgroup.ui.sources import collect_snapshot

    snap = collect_snapshot()
    _host, port = running_server
    _status, _headers, payload = _request(port, "GET", "/")
    text = payload.decode("utf-8")
    assert "日期不一致" not in text, "首页不应再出现采集层与库的日期差提示"
    assert "meta.last_day" not in text, "首页不应再出现采集层字段名"

    _status, _headers, payload = _request(port, "GET", "/api/run-status")
    data = json.loads(payload.decode("utf-8"))
    assert data["as_of"] == snap["as_of"], "接口的数据日必须与快照一致"
    assert data["run_date"], "接口仍须给出跑批日"

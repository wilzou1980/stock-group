"""测试 `stockgroup/ui/server.py` 的 WAL 旁挂回收（W167 验收 P3-1 / W174）。

功能：
    覆盖「POST /api/run/abort 成功回滚后 data 目录残留 stockgroup.db-shm / -wal」
    这一条：验证服务端在响应发出前会安全回收只读打开 WAL 库留下的空旁挂，
    且不碰主库内容、不碰带未合并数据的非空 WAL。

边界：
    - 全部用例把 `config.DB_PATH` / `OUTPUTS_DIR` / `TMP_DIR` / `COLLECT_OUT_DIR`
      指到 `data/tmp/` 下的临时目录，绝不碰真实 `data/stockgroup.db`；
    - 只替换 `subprocess.Popen`，不起真流水线；
    - 回收判定用 sha256 与文件存在性双重取证。

异常：
    旁挂没清掉、主库被改动或非空 WAL 被删，都会让断言变红。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from stockgroup import config as _config

# 本次跑批日（与库中真实最新交易日无关，测试自己钉）
RUN_DATE: str = "2026-12-18"
RUN_COMPACT: str = "20261218"


# ============ 一、HTTP 与临时目录小工具 ============


def _request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """向临时服务发一次请求。

    功能：用标准库 `http.client` 直连 127.0.0.1:<port>。
    参数：
        port: 临时服务实际监听端口。
        method: HTTP 方法。
        path: 请求路径。
        headers: 额外请求头。
        body: 请求体字节。
    返回：(状态码, 小写化响应头, 响应体字节)。
    异常：连不上时抛 ConnectionError。
    副作用：网络回环一次。
    """
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        payload = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, payload
    except OSError as exc:
        raise ConnectionError(f"无法连接 127.0.0.1:{port}：{exc}") from exc
    finally:
        conn.close()


@contextmanager
def _fresh_server() -> Any:
    """起一个本用例专用的临时 UI 服务。

    功能：`create_server(port=0)` 让系统分配端口，后台线程服务；用例结束即关。
    参数：无。
    返回：生成器，产出端口。
    异常：绑定失败由 create_server 抛出。
    副作用：起/停一次只绑 127.0.0.1 的 HTTP 服务。
    """
    from stockgroup.ui.server import create_server

    server = create_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _sandbox_root() -> Path:
    """在 `data/tmp/` 下建一个本用例独占的临时根目录。

    功能：不用 pytest 的 `tmp_path`——本机沙箱下它建出来的目录不可写，
          改用 `Path.mkdir` 建的目录正常。调用方负责删除。
    参数：无。
    返回：临时根目录。
    异常：创建失败由 mkdir 抛出。
    副作用：在 `data/tmp/` 下建目录。
    """
    root = Path(_config.TMP_DIR) / f"_w174sidecar_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _sha256(path: Path) -> str:
    """算文件 sha256。

    功能：作为「主库有没有被改动」的硬证据。
    参数：path: 文件路径。
    返回：十六进制摘要；文件不存在时返回空串。
    异常：读取失败由 open 抛出。
    副作用：读文件。
    """
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _make_wal_db(path: Path) -> None:
    """造一个 WAL 模式的迷你库。

    功能：旁挂 `-wal`/`-shm` 只在 WAL 模式的库上才会由只读打开留下，
          所以临时库必须真的设成 WAL，用一行数据证明主库可读。
    参数：path: 要创建的库文件路径。
    返回：无。
    异常：建表或切 WAL 失败由 sqlite3 抛出。
    副作用：写一个 sqlite 文件（含 WAL 模式标记）。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
        assert mode is not None and str(mode[0]).lower() == "wal", (
            f"前置：临时库必须切到 WAL 模式，实际 {mode!r}"
        )
        conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO probe (note) VALUES ('launch-before')")
        conn.commit()
    finally:
        conn.close()


def _read_via_ro(path: Path) -> int:
    """按 `sources._open_readonly()` 的同款方式（mode=ro）读一次库。

    功能：复现 W167 验收观测到的残留来源——只读连接打开 WAL 库后会在库旁
          留下 `-shm`/`-wal`。
    参数：path: 库文件路径。
    返回：probe 表行数。
    异常：读失败由 sqlite3 抛出。
    副作用：以只读 URI 打开库一次（保活期间旁挂存在，关闭后空旁挂可能残留）。
    """
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    try:
        row = conn.execute("SELECT count(*) FROM probe").fetchone()
        return int(row[0]) if row is not None else 0
    finally:
        conn.close()


class _FakeProc:
    """替身进程：模拟「CLI 已取锁、正在写当日产物」的子进程。

    属性：
        pid: 替身进程号。
        terminated: 是否被 terminate 过（断言用）。
        killed: 是否被 kill 过（断言用）。
    """

    def __init__(self, lock_path: Path, day_dir: Path) -> None:
        self.pid = 4321
        self.terminated = False
        self.killed = False
        self._exit_code: int | None = None
        # 取锁 + 写进度，模拟流水线跑到一半
        day_dir.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("pid=4321 at=test\n", encoding="utf-8")
        progress = day_dir / "run_progress.json"
        progress.write_text(
            json.dumps(
                {
                    "as_of": RUN_DATE,
                    "overall_status": "RUNNING",
                    "exit_code": None,
                    "stages": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def poll(self) -> int | None:
        """返回预设退出码；被终止后报退出。"""
        return self._exit_code

    def terminate(self) -> None:
        """记录被终止，并立刻报退出（避免用例等满 grace 期）。"""
        self.terminated = True
        self._exit_code = 0

    def kill(self) -> None:
        """记录被强杀。"""
        self.killed = True
        self._exit_code = -9


# ============ 二、公共夹具 ============


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> Any:
    """把库、产物目录、快照目录、采集目录全部关进 `data/tmp/` 下的临时目录。

    功能：同时钉住五件事——
          ① `config.DB_PATH` 指向 WAL 模式的迷你库；
          ② `config.OUTPUTS_DIR` 指向临时产物根（`.lock` 与当日目录都落这里）；
          ③ `config.TMP_DIR` 指向临时快照根（`rollback.prune()` 不会碰真实快照）；
          ④ `config.COLLECT_OUT_DIR` 指向临时采集目录（快照还原不会碰真实 collect/）；
          ⑤ 「最新交易日」钉成 RUN_DATE，时钟钉到另一天。
    参数：monkeypatch: pytest 的 monkeypatch。
    返回：生成器，产出命名空间（root / db / outputs / tmp / collect）。
    异常：无。
    副作用：改若干模块属性，用例结束自动还原；结束时删临时目录。
    """
    import shutil
    from types import SimpleNamespace

    from stockgroup.ui import server as srv
    from stockgroup.ui import sources as ui_sources

    root = _sandbox_root()
    db_path = root / "db" / "stockgroup.db"
    outputs = root / "outputs"
    tmp = root / "tmp"
    collect = root / "collect"
    outputs.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    _make_wal_db(db_path)

    monkeypatch.setattr(_config, "DB_PATH", db_path)
    monkeypatch.setattr(_config, "OUTPUTS_DIR", outputs)
    monkeypatch.setattr(_config, "TMP_DIR", tmp)
    monkeypatch.setattr(_config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(
        srv,
        "read_bar_latest_date",
        lambda: {"ok": True, "date": RUN_DATE, "source": "bar", "error": None},
    )
    monkeypatch.setattr(ui_sources, "today_dashed", lambda: "2026-12-19")
    monkeypatch.setattr(srv, "today_dashed", lambda: "2026-12-19", raising=False)
    try:
        yield SimpleNamespace(
            root=root, db=db_path, outputs=outputs, tmp=tmp, collect=collect
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ============ 三、用例 ============


def test_reclaim_removes_empty_sidecars_and_keeps_main_db(
    sandbox: Any,
) -> None:
    """只读打开留下的空旁挂必须被回收，主库逐字节不变且数据仍可读。"""
    from stockgroup.ui import server as srv

    db = sandbox.db
    db_before = _sha256(db)
    assert db_before, "前置：临时库必须存在"

    assert _read_via_ro(db) == 1, "前置：只读连接应能读到那一行数据"
    wal = Path(f"{db}-wal")
    shm = Path(f"{db}-shm")
    assert wal.exists() and shm.exists(), (
        f"前置：WAL 库被只读打开后应留下 -wal/-shm，实际 wal={wal.exists()} shm={shm.exists()}"
    )
    assert wal.stat().st_size == 0, (
        f"前置：只读打开不会写 WAL，应保持 0 字节，实际 {wal.stat().st_size}"
    )

    removed = srv._reclaim_db_sidecars()

    assert sorted(removed) == ["-shm", "-wal"], f"应报出真正消失的两个旁挂：{removed}"
    assert not wal.exists(), f"-wal 应被回收消失：{wal}"
    assert not shm.exists(), f"-shm 应被回收消失：{shm}"
    assert _sha256(db) == db_before, "回收旁挂不得改动主库内容（sha256 必须一致）"
    assert _read_via_ro(db) == 1, "回收后主库数据必须仍可读"


def test_reclaim_is_noop_when_no_sidecars_or_db_missing(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库旁没有旁挂、或库文件不存在时，回收必须是空操作。"""
    from stockgroup.ui import server as srv

    db = sandbox.db
    removed = srv._reclaim_db_sidecars()
    assert removed == [], f"没有旁挂时不该回收任何东西，实际 {removed}"
    assert db.is_file(), "主库不应因回收被删"

    monkeypatch.setattr(_config, "DB_PATH", sandbox.root / "no-such.db")
    assert srv._reclaim_db_sidecars() == [], "库不存在时应直接返回空列表"


def test_reclaim_leaves_non_empty_wal_untouched(sandbox: Any) -> None:
    """带未合并数据的非空 -wal 一律不碰：不 checkpoint、不改主库、不删文件。"""
    from stockgroup.ui import server as srv

    db = sandbox.db
    wal = Path(f"{db}-wal")
    # 另起一个读写连接写入并保持连接打开，让 WAL 里有未合并的数据页
    writer = sqlite3.connect(str(db))
    try:
        writer.execute("INSERT INTO probe (note) VALUES ('unmerged')")
        writer.commit()
        assert wal.exists() and wal.stat().st_size > 0, (
            f"前置：写入未合并的 WAL 应使 -wal 非空，实际 size={wal.stat().st_size if wal.exists() else None}"
        )
        wal_before = wal.read_bytes()
        db_before = _sha256(db)

        removed = srv._reclaim_db_sidecars()

        assert removed == [], f"非空 WAL 不得回收，实际 {removed}"
        assert wal.exists(), "非空 -wal 不得被删除"
        assert wal.read_bytes() == wal_before, "非空 -wal 内容必须原样不动"
        assert _sha256(db) == db_before, "非空 WAL 时不得 checkpoint 改动主库"
        rows = writer.execute("SELECT count(*) FROM probe").fetchone()
        assert rows is not None and int(rows[0]) == 2, f"写入的行必须仍在：{rows}"
    finally:
        writer.close()


def test_abort_response_leaves_no_sidecars_after_wal_reads(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 abort 链路：回滚后响应发出时库旁不得再残留 -wal/-shm，主库 sha 回到启动前。"""
    from stockgroup.ui import server as srv

    db = sandbox.db
    db_before = _sha256(db)
    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    assert not day_dir.exists(), "前置：启动前当日产物目录必须不存在"

    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        # 启动前先复现 W167 现场：只读连接打开 WAL 库后库旁留下 -wal/-shm，
        # 随后快照会把它们一并复制、回滚时又会一并放回，正是残留的来源。
        assert _read_via_ro(db) == 1, "前置：只读连接应能读到那一行数据"
        assert Path(f"{db}-wal").exists() and Path(f"{db}-shm").exists(), (
            f"前置：只读打开后库旁应留有 -wal/-shm，实际 wal={Path(f'{db}-wal').exists()} "
            f"shm={Path(f'{db}-shm').exists()}"
        )

        status, _headers, payload = _request(port, "POST", "/api/run")
        started = json.loads(payload.decode("utf-8"))
        assert status == 202 and started["started"] is True, (
            f"前置：启动应 202 且 started=true，实际 {status} {started}"
        )

        status, _headers, payload = _request(port, "POST", "/api/run/abort")
        data = json.loads(payload.decode("utf-8"))

        # 响应刚拿到就核对磁盘：abort 200 发出时旁挂必须已经清干净
        assert status == 200, f"终止成功必须 200，实际 {status}，响应 {data}"
        assert data["ok"] is True and data["db_restored"] is True, (
            f"必须报 ok/db_restored=True：{data}"
        )
        assert not Path(f"{db}-wal").exists(), f"abort 回包后不得残留 -wal：{db}-wal"
        assert not Path(f"{db}-shm").exists(), f"abort 回包后不得残留 -shm：{db}-shm"
        assert not day_dir.exists(), f"当日产物目录应被回滚删除：{day_dir}"

        # 再查一次状态（会只读读库），这次响应后也不得残留旁挂
        status, _headers, payload = _request(port, "GET", "/api/run-status")
        snap = json.loads(payload.decode("utf-8"))
        assert status == 200, f"终止后 /api/run-status 应 200，实际 {status}"
        assert snap["overall_status"] == "ABORTED", (
            f"终止后进度状态应为 ABORTED，实际 {snap['overall_status']}"
        )
        assert not Path(f"{db}-wal").exists(), "状态接口响应后不得残留 -wal"
        assert not Path(f"{db}-shm").exists(), "状态接口响应后不得残留 -shm"

    assert _sha256(db) == db_before, (
        "主库内容必须逐字节还原到启动之前（sha256 不一致说明还原或回收改动了主库）"
    )

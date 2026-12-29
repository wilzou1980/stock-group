"""测试 `stockgroup/ui/server.py` 的终止端点 `/api/run/abort`（需求 §一④ / 验收 A-04）。

功能：
    验证「终止并回滚」的完整链路：没有本次界面启动的复盘时拒绝（409，绝不误杀）；
    有在跑的子进程时终止子进程、把整库与 `<跑批日>` 产物还原到点击启动之前，
    并把回滚结果如实写进响应。

边界：
    - 只替换 `subprocess.Popen`（真起会把整条流水线跑几十秒并写真实库）；
    - `config.DB_PATH` / `config.OUTPUTS_DIR` / `config.TMP_DIR` 全部指向
      `data/tmp/` 下的临时目录，绝不碰真实 `data/stockgroup.db` 与 `data/outputs/`；
    - 回滚判定用 sha256：库还原前后的摘要必须逐字相同，产物目录必须回到「不存在」。

异常：
    任一回滚不彻底都会让断言变红，不允许用「已回滚」的空话蒙过。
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

# 本次跑批日（与库中真实最新交易日的口径无关，测试自己钉）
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
          每个用例独立，避免前序用例的启动记录互相污染。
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

    功能：不用 pytest 的 `tmp_path`——本机沙箱下它建出来的目录不可写
          （`tests/unit/test_ui_server.py` 的 `out_root` 有同样说明），
          改用 `Path.mkdir` 建的目录正常。调用方负责删除。
    参数：无。
    返回：临时根目录。
    异常：创建失败由 mkdir 抛出。
    副作用：在 `data/tmp/` 下建目录。
    """
    root = Path(_config.TMP_DIR) / f"_w134abort_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _sha256(path: Path) -> str:
    """算文件 sha256。

    功能：作为「库是否逐字节还原」的硬证据。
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


def _make_db(path: Path) -> None:
    """造一个带一行数据的迷你库。

    功能：真快照/真还原需要真库文件；用迷你库让整条回滚链路真跑一遍，
          又不至于复制真实 2.9M 行的大库。
    参数：path: 要创建的库文件路径。
    返回：无。
    异常：建表失败由 sqlite3 抛出。
    副作用：写一个 sqlite 文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO probe (note) VALUES ('launch-before')")
        conn.commit()
    finally:
        conn.close()


class _FakeProc:
    """替身进程：模拟「CLI 已取锁、正在写当日产物」的子进程。

    属性：
        pid: 替身进程号。
        terminated: 是否被 terminate 过（断言用）。
        killed: 是否被 kill 过（断言用）。
        wrote: 子进程「写出来」的文件列表（回滚后应全部消失）。
    """

    def __init__(
        self,
        lock_path: Path,
        day_dir: Path,
        progress_state: str = "RUNNING",
        flag_path: Path | None = None,
        collect_dir: Path | None = None,
    ) -> None:
        self.pid = 4321
        self.terminated = False
        self.killed = False
        self._exit_code: int | None = None
        self.wrote: list[Path] = []
        # 取锁 + 写进度 + 写一份当日产物，模拟流水线跑到一半
        day_dir.mkdir(parents=True, exist_ok=True)
        self.wrote.append(lock_path)
        lock_path.write_text("pid=4321 at=test\n", encoding="utf-8")
        progress = day_dir / "run_progress.json"
        progress.write_text(
            json.dumps(
                {
                    "as_of": RUN_DATE,
                    "overall_status": progress_state,
                    "exit_code": 0 if progress_state == "SUCCESS" else None,
                    "stages": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.wrote.append(progress)
        # 当日「已完成」标记：跑到底的流水线会写它，这里让替身也写一份
        if flag_path is not None:
            flag_path.parent.mkdir(parents=True, exist_ok=True)
            flag_path.write_text("as_of=2026-12-18\n", encoding="utf-8")
            self.wrote.append(flag_path)
        # 采集目录：真跑会重写 `universe.csv` 并可能留下 `-tmp` 半成品，
        # 这里模拟「改写一个已有文件 + 新增一个文件」，用来看回滚是否收得回来
        if collect_dir is not None:
            collect_dir.mkdir(parents=True, exist_ok=True)
            universe = collect_dir / "universe.csv"
            universe.write_text("code,name\n000001,跑批后写入\n", encoding="utf-8")
            self.wrote.append(universe)
            added = collect_dir / "bars_today.csv"
            added.write_text("code,close\n000001,10.00\n", encoding="utf-8")
            self.wrote.append(added)
        report = day_dir / "复盘报告.md"
        report.write_text("半成品，应当被回滚删除\n", encoding="utf-8")
        self.wrote.append(report)

    def poll(self) -> int | None:
        """返回预设退出码；被终止后报 0。"""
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
    """把库、产物目录、快照目录与派生层两块全部关进 `data/tmp/` 下的临时目录。

    功能：同时钉住七件事——
          ① `config.DB_PATH` 指向迷你库（真快照要复制它）；
          ② `config.OUTPUTS_DIR` 指向临时产物根（`.lock` 与当日目录都落这里）；
          ③ `config.TMP_DIR` 指向临时快照根（`rollback.prune()` 不会碰真实快照）；
          ④ `config.COLLECT_OUT_DIR` 指向临时采集目录（W136 起采集目录也进快照，
             不指走就会复制/删掉真实的 `data/collect/`）；
          ⑤ `config.DATA_HUB_BUILT_DIR` 指向 `root/hub` 与 `config.HUB_DB_PATH`
             指向 `root/hub_db/stockgroup_hub.db`（W282 起回滚扩到派生层两块，
             不指走就会复制/删掉真实的 `data/hub/` 与真实的派生层库）；
          ⑥ 「最新交易日」钉成 RUN_DATE；
          ⑦ 时钟钉到另一天。
    参数：monkeypatch: pytest 的 monkeypatch。
    返回：生成器，产出命名空间（root / db / outputs / tmp / collect / hub / hub_db）。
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
    hub = root / "hub"
    hub_db = root / "hub_db" / "stockgroup_hub.db"
    outputs.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    _make_db(db_path)

    monkeypatch.setattr(_config, "DB_PATH", db_path)
    monkeypatch.setattr(_config, "OUTPUTS_DIR", outputs)
    monkeypatch.setattr(_config, "TMP_DIR", tmp)
    monkeypatch.setattr(_config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(_config, "DATA_HUB_BUILT_DIR", hub)
    monkeypatch.setattr(_config, "HUB_DB_PATH", hub_db)
    monkeypatch.setattr(
        srv,
        "read_bar_latest_date",
        lambda: {"ok": True, "date": RUN_DATE, "source": "bar", "error": None},
    )
    monkeypatch.setattr(ui_sources, "today_dashed", lambda: "2026-12-19")
    monkeypatch.setattr(srv, "today_dashed", lambda: "2026-12-19", raising=False)
    try:
        yield SimpleNamespace(
            root=root,
            db=db_path,
            outputs=outputs,
            tmp=tmp,
            collect=collect,
            hub=hub,
            hub_db=hub_db,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ============ 三、用例 ============


def test_abort_without_launched_run_is_409(sandbox: Any) -> None:
    """没启动过就点终止：必须 409 且明确「无可终止」，绝不误杀别的进程。"""
    with _fresh_server() as port:
        status, _headers, payload = _request(port, "POST", "/api/run/abort")
        data = json.loads(payload.decode("utf-8"))

    assert status == 409, f"无在跑复盘时必须 409，实际 {status}，响应 {data}"
    assert data["ok"] is False, f"ok 必须 False，实际 {data}"
    assert data["aborted"] is False, f"未终止就不能报 aborted，实际 {data}"
    assert data["rolled_back"] is False, f"未回滚就不能报 rolled_back，实际 {data}"
    assert "没有" in data["error"], f"原因须说清「没有启动中的复盘」，实际 {data}"


def test_abort_terminates_child_and_restores_db_and_outputs(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实回滚链路：杀子进程 + 库 sha256 还原一致 + 当日产物目录消失。

    这是验收 A-04 的核心断言（旧实现没有终止端点，本用例能把它与 501/404 区分开）。
    """
    from stockgroup.ui import server as srv

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    assert not day_dir.exists(), "前置：启动前当日产物目录必须不存在"

    db_before = _sha256(sandbox.db)
    assert db_before, "前置：迷你库必须存在"

    holder: list[_FakeProc] = []

    def _fake_popen(argv: list[str], **_kwargs: Any) -> _FakeProc:
        proc = _FakeProc(lock_path, day_dir)
        holder.append(proc)
        return proc

    monkeypatch.setattr(srv.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        status, _headers, payload = _request(port, "POST", "/api/run")
        started = json.loads(payload.decode("utf-8"))
        assert status == 202, f"启动应 202，实际 {status}，响应 {started}"
        assert started["started"] is True, f"须确认已启动，实际 {started}"
        assert day_dir.is_dir(), "前置：替身子进程应已写出当日目录"

        status, _headers, payload = _request(port, "POST", "/api/run/abort")
        data = json.loads(payload.decode("utf-8"))

    proc = holder[0]
    assert status == 200, f"终止成功必须 200，实际 {status}，响应 {data}"
    assert data["ok"] is True, f"必须 ok=True，实际 {data}"
    assert data["aborted"] is True, f"必须 aborted=True，实际 {data}"
    assert data["rolled_back"] is True, f"必须 rolled_back=True，实际 {data}"
    assert data["as_of"] == RUN_DATE, f"as_of 须是本次跑批日，实际 {data}"
    assert data["db_restored"] is True, f"库必须真的还原，实际 {data}"

    assert proc.terminated is True, "子进程必须被 terminate"
    assert _sha256(sandbox.db) == db_before, (
        "库内容必须逐字节还原到启动之前（sha256 不一致说明还原不彻底）"
    )
    assert not day_dir.exists(), (
        f"启动前不存在的当日产物目录必须整个删除，实际残留 {sorted(p.name for p in day_dir.iterdir()) if day_dir.is_dir() else '已删除'}"
    )
    for path in proc.wrote:
        assert not path.exists(), f"子进程写出的文件必须被回滚删掉：{path}"


def test_abort_leaves_no_launch_record(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """终止后不得留下「还在跑」的记录：再点一次终止必须 409，不能重复回滚。"""
    from stockgroup.ui import server as srv

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)

    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        assert _request(port, "POST", "/api/run/abort")[0] == 200
        status, _headers, payload = _request(port, "POST", "/api/run/abort")
        again = json.loads(payload.decode("utf-8"))

    assert status == 409, f"重复终止必须 409，实际 {status}，响应 {again}"
    assert again["aborted"] is False, f"未做任何回滚就不能报 aborted，实际 {again}"


def test_status_reports_aborted_after_abort(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """终止后 `/api/run-status` 必须报 ABORTED，界面据此显示「已回滚」。"""
    from stockgroup.ui import server as srv

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)

    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        assert _request(port, "POST", "/api/run/abort")[0] == 200
        status, _headers, payload = _request(port, "GET", "/api/run-status")
        data = json.loads(payload.decode("utf-8"))

    assert status == 200, f"状态端点应 200，实际 {status}"
    # 状态在顶层 overall_status；progress 是 run_progress.json 原文（已随回滚删除，故为 None）
    state = data["overall_status"]
    assert state == "ABORTED", (
        f"终止后进度状态必须是 ABORTED（界面靠它显示已回滚），实际 {state}，响应 {data}"
    )


def test_abort_does_not_touch_data_collect(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回滚不得动 `data/collect/`（需求 §四）：它的内容与摘要必须原样保留。"""
    from stockgroup.ui import server as srv

    collect = sandbox.root / "data_collect"
    collect.mkdir(parents=True, exist_ok=True)
    keep = collect / "keep.txt"
    keep.write_text("采集目录的内容不许被回滚碰\n", encoding="utf-8")
    before = _sha256(keep)

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        assert _request(port, "POST", "/api/run/abort")[0] == 200

    assert keep.is_file(), "回滚不得删除采集目录里的文件"
    assert _sha256(keep) == before, "回滚不得改动采集目录里的文件内容"


def _snapshot_dirs() -> list[Path]:
    """列出当前隔离快照根下的全部快照目录（按名字升序）。

    功能：给「快照该留 / 该删」两类断言提供同一口径。
    参数：无。
    返回：快照目录列表；根不存在时为空列表。
    异常：无。
    副作用：只读目录项。
    """
    from stockgroup.ui import rollback

    root = rollback.snapshot_root()
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir())


def test_abort_keeps_snapshot_for_later(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """终止并回滚之后，本次快照必须仍在（供人工取证/再回滚），只受 keep=3 轮换。"""
    from stockgroup.ui import server as srv

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        assert len(_snapshot_dirs()) == 1, "启动后必须正好留下一份启动前快照"
        assert _request(port, "POST", "/api/run/abort")[0] == 200

    dirs = _snapshot_dirs()
    assert len(dirs) == 1, f"回滚后快照必须保留（供人工取证），实际 {dirs}"
    assert (dirs[0] / "stockgroup.db").is_file(), (
        f"保留下来的快照必须含库副本，实际 {sorted(p.name for p in dirs[0].iterdir())}"
    )


def test_success_terminal_discards_snapshot(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """整轮跑成功后，启动前快照必须当场删掉——它再也不会被用到，而一份就是整个库。

    这条同时守住「只靠 prune(keep=3) 慢慢轮换」的错法：连续几个成功日会把
    三份整库副本一直占着盘。失败/终止的快照仍保留（另两条用例守）。
    """
    from stockgroup.ui import server as srv

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir, progress_state="SUCCESS"),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        assert len(_snapshot_dirs()) == 1, "启动后必须先有一份启动前快照"
        status, _headers, payload = _request(port, "GET", "/api/run-status")
        data = json.loads(payload.decode("utf-8"))
        assert status == 200, f"状态端点应 200，实际 {status}"
        assert data["overall_status"] == "SUCCESS", f"前置：应读到成功终态，实际 {data}"

    assert _snapshot_dirs() == [], (
        f"成功后快照必须删掉，实际残留 {[p.name for p in _snapshot_dirs()]}"
    )


def test_failed_terminal_keeps_snapshot(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """失败终态必须保留快照：那天可能已经写了一半，需要人工取证或回滚。"""
    from stockgroup.ui import server as srv

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir, progress_state="FAILED"),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        status, _headers, payload = _request(port, "GET", "/api/run-status")
        data = json.loads(payload.decode("utf-8"))
        assert status == 200, f"状态端点应 200，实际 {status}"
        assert data["overall_status"] == "FAILED", f"前置：应读到失败终态，实际 {data}"

    assert len(_snapshot_dirs()) == 1, (
        f"失败后快照必须保留，实际 {[p.name for p in _snapshot_dirs()]}"
    )


# ============ 四、W136：跑前状态必须还原（标记/锁）+ 采集目录进快照 ============


def _dir_digests(path: Path) -> dict[str, str]:
    """算目录内每个文件的 sha256（按相对路径），用来逐文件比对。

    功能：给「回滚后目录与跑前一致」提供可比的指纹表；新增文件会以新键出现，
          消失文件会缺键，两者都能被断言抓到。
    参数：
        path: 目标目录。
    返回：{相对路径: sha256}；目录不存在时为空字典。
    异常：读取失败由 open 抛出。
    副作用：只读。
    """
    if not path.is_dir():
        return {}
    return {
        str(p.relative_to(path)).replace("\\", "/"): _sha256(p)
        for p in sorted(path.rglob("*"))
        if p.is_file()
    }


def test_abort_restores_skip_flag_that_existed_before(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """跑前就有「当日已完成」标记时，abort 必须把它**还原**，不许删掉。

    这是 W136 缺陷 1 的回归：12-18 那天 15:01 真跑过，标记本来在盘上；
    W134 无条件 unlink，等于谎称这天没跑过，下次点按钮会重跑一整天。
    """
    from stockgroup.ui import server as srv

    flag = sandbox.tmp / f"skip_daily_{RUN_COMPACT}.flag"
    flag.write_text("as_of=2026-12-18 done=1\n", encoding="utf-8")
    flag_before = _sha256(flag)
    assert flag_before, "前置：标记文件要真的有内容"

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        status, _headers, payload = _request(port, "POST", "/api/run/abort")
    data = json.loads(payload.decode("utf-8"))

    assert status == 200, f"终止应 200，实际 {status}：{data}"
    assert data["rolled_back"] is True, f"须报已回滚：{data}"
    assert flag.is_file(), "跑前存在的「已完成」标记必须还原，不许被删"
    assert _sha256(flag) == flag_before, (
        f"标记内容必须逐字节还原：跑前 {flag_before}，现在 {_sha256(flag)}"
    )
    assert flag.name in (data.get("restored_files") or []), (
        f"响应须如实写明明细在 restored_files：{data}"
    )


def test_abort_removes_skip_flag_created_during_run(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """跑前没有标记时，跑批过程中新写的标记必须在 abort 后删掉。

    与上一条成对：还原的判据是「跑前有没有」，不是「一律删」或「一律留」。
    """
    from stockgroup.ui import server as srv

    flag = sandbox.tmp / f"skip_daily_{RUN_COMPACT}.flag"
    assert not flag.exists(), "前置：跑前不该有标记"

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(lock_path, day_dir, flag_path=flag),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        assert flag.is_file(), "前置：替身进程应在跑批中写下标记"
        status, _headers, payload = _request(port, "POST", "/api/run/abort")
    data = json.loads(payload.decode("utf-8"))

    assert status == 200, f"终止应 200，实际 {status}：{data}"
    assert not flag.exists(), "跑前不存在的标记必须被删掉，否则会把今天算成已跑完"
    assert flag.name in (data.get("removed_files") or []), (
        f"响应须如实写明明细在 removed_files：{data}"
    )


def test_restore_puts_back_lock_that_existed_before(sandbox: Any) -> None:
    """跑前就存在的 `.lock` 必须按原内容放回（锁存在时 POST 起不来，故直接调模块）。

    功能：覆盖 abort 走不到的路径——`_launch_or_reject` 见到 `.lock` 就 409，
          所以「锁本来就在」这一态只能对 `rollback.prepare/restore` 直接验。
    """
    from stockgroup.ui import rollback

    lock = rollback.lock_path_of(RUN_COMPACT)
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("pid=99999 at=stub\n", encoding="utf-8")
    lock_before = _sha256(lock)

    snap = rollback.prepare(RUN_DATE, RUN_COMPACT)
    try:
        # 模拟本次运行：锁被改写、标记被新建
        lock.write_text("pid=17808 at=run\n", encoding="utf-8")
        flag = rollback.skip_flag_path_of(RUN_COMPACT)
        flag.write_text("done\n", encoding="utf-8")

        facts = rollback.restore(snap)
    finally:
        rollback.discard(snap)

    assert lock.is_file(), "跑前存在的锁必须还原"
    assert _sha256(lock) == lock_before, "锁内容必须逐字节还原"
    assert lock.name in facts["restored_files"], f"须记入 restored_files：{facts}"
    assert not flag.exists(), "跑前不存在的标记仍应删掉"
    assert facts["collect_action"] == "kept", (
        f"跑前没有采集目录、运行中也没建时，动作应为 kept：{facts}"
    )


def test_abort_restores_collect_dir(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`data/collect/` 必须整目录还原：跑批重写的文件回到跑前内容，新增文件消失。

    这是 W136 缺陷 2 的回归：真机实测 20:20 那次 run 重写了 `collect/universe.csv`
    （mtime 15:32→20:20），abort 后它没被还原，于是「产物回了、源没回」，状态不自洽。
    """
    from stockgroup.ui import server as srv

    sandbox.collect.mkdir(parents=True, exist_ok=True)
    (sandbox.collect / "universe.csv").write_text(
        "code,name\n000001,跑前写入\n", encoding="utf-8"
    )
    (sandbox.collect / "meta.json").write_text('{"stocks": 4606}\n', encoding="utf-8")
    before = _dir_digests(sandbox.collect)
    assert len(before) == 2, f"前置：跑前应有两个文件，实际 {before}"

    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(
            lock_path, day_dir, collect_dir=sandbox.collect
        ),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        status, _headers, payload = _request(port, "POST", "/api/run/abort")
    data = json.loads(payload.decode("utf-8"))

    assert status == 200, f"终止应 200，实际 {status}：{data}"
    assert data["collect_action"] == "restored", f"须报采集目录已还原：{data}"
    assert _dir_digests(sandbox.collect) == before, (
        "采集目录必须逐文件回到跑前状态："
        f"跑前 {before}，现在 {_dir_digests(sandbox.collect)}"
    )
    assert not (sandbox.collect / "bars_today.csv").exists(), "跑批新增的文件必须消失"


def test_abort_removes_collect_dir_created_during_run(
    sandbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """跑前没有采集目录时，跑批新建的整个目录必须被删掉。"""
    from stockgroup.ui import server as srv

    assert not sandbox.collect.exists(), "前置：跑前不该有采集目录"
    day_dir = sandbox.outputs / RUN_COMPACT
    lock_path = srv._run_lock_path(RUN_DATE)
    monkeypatch.setattr(
        srv.subprocess,
        "Popen",
        lambda argv, **_kwargs: _FakeProc(
            lock_path, day_dir, collect_dir=sandbox.collect
        ),
    )
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _fresh_server() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        assert sandbox.collect.is_dir(), "前置：替身进程应建出采集目录"
        status, _headers, payload = _request(port, "POST", "/api/run/abort")
    data = json.loads(payload.decode("utf-8"))

    assert status == 200, f"终止应 200，实际 {status}：{data}"
    assert data["collect_action"] == "removed", f"须报采集目录已删除：{data}"
    assert not sandbox.collect.exists(), "跑前不存在的采集目录必须整个删掉"


def test_restore_cleans_tmp_residue_in_collect(sandbox: Any) -> None:
    """采集目录里**跑前就存在**的 `*-tmp` 半成品，回滚后也必须消失。

    说明为什么用「跑前就有的残留」：运行中新造的残留会被整目录还原顺手带走，
    验不到 `_tmp_residues()`；只有已被拍进快照的残留才会被 copytree 带回来，
    这一条才真正守住「回滚到跑前状态时不留半成品」。
    """
    from stockgroup.ui import rollback

    sandbox.collect.mkdir(parents=True, exist_ok=True)
    good = sandbox.collect / "universe.csv"
    good.write_text("code,name\n000001,跑前写入\n", encoding="utf-8")
    good_before = _sha256(good)
    residue_file = sandbox.collect / "bars.csv-tmp"
    residue_file.write_text("half written\n", encoding="utf-8")
    residue_dir = sandbox.collect / "snapshot-tmp"
    residue_dir.mkdir()
    (residue_dir / "inner.csv").write_text("x\n", encoding="utf-8")

    snap = rollback.prepare(RUN_DATE, RUN_COMPACT)
    assert snap.collect_copy is not None, "快照必须带采集副本目录"
    assert (snap.collect_copy / "bars.csv-tmp").is_file(), (
        "前置：残留应被拍进快照，否则本用例验不到清理逻辑"
    )
    try:
        facts = rollback.restore(snap)
    finally:
        rollback.discard(snap)

    assert good.is_file() and _sha256(good) == good_before, "正常文件必须原样保留"
    assert not (sandbox.collect / "bars.csv-tmp").exists(), "`-tmp` 半成品文件必须清掉"
    assert not (sandbox.collect / "snapshot-tmp").exists(), "`-tmp` 半成品目录必须清掉"
    assert "bars.csv-tmp" in facts["removed_files"], (
        f"须如实记入 removed_files：{facts}"
    )
    assert facts["collect_action"] == "restored", f"采集目录应报 restored：{facts}"

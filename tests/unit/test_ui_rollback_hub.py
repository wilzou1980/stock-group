"""W282 单测：回滚扩到派生层（`data/hub` 与 `data/stockgroup_hub.db`）。

功能：
    按设计 §六（需求 B-06）验四件事：①派生层目录跑前存在/不存在两态的还原；
    ②派生层库跑前存在/不存在两态的还原与 sha256 一致；③abort 响应带
    `hub_action` / `hub_db_restored` / `hub_db_sha256` 三个新键；
    ④旧式 Snapshot（没有四个 hub 字段）restore 时一律不动派生层两块。

边界：
    - `config.DB_PATH` / `OUTPUTS_DIR` / `TMP_DIR` / `COLLECT_OUT_DIR` /
      `DATA_HUB_BUILT_DIR` / `HUB_DB_PATH` 全部指向 `data/tmp/` 下的临时目录，
      绝不碰真实 `data/` 下任何一个文件；
    - 只替身 `subprocess.Popen`，不起真子进程、不跑真流水线。

异常：
    任一回滚不彻底都会让断言变红。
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

# 本次跑批日（测试自己钉，与库中真实最新交易日无关）
RUN_DATE: str = "2026-12-18"
RUN_COMPACT: str = "20261218"


def _sha256(path: Path) -> str:
    """算文件 sha256（作为「是否逐字节还原」的硬证据）。"""
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _make_sqlite(path: Path, marker: str) -> None:
    """造一个只有一行数据的迷你 sqlite 库（派生层库的替身）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("DROP TABLE IF EXISTS probe")
        conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO probe (note) VALUES (?)", (marker,))
        conn.commit()
    finally:
        conn.close()


def _sandbox_root() -> Path:
    """在 `data/tmp/` 下建本用例独占的临时根（不用 pytest 的 `tmp_path`）。"""
    root = Path(_config.TMP_DIR) / f"_w282rb_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def sb(monkeypatch: pytest.MonkeyPatch) -> Any:
    """把回滚涉及的全部路径关进临时根（含派生层两块）。"""
    import shutil
    from types import SimpleNamespace

    root = _sandbox_root()
    db_path = root / "db" / "stockgroup.db"
    outputs = root / "outputs"
    tmp = root / "tmp"
    collect = root / "collect"
    hub = root / "hub"
    hub_db = root / "hub_db" / "stockgroup_hub.db"
    outputs.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    _make_sqlite(db_path, "before-launch")
    _make_sqlite(hub_db, "hub-before-launch")

    monkeypatch.setattr(_config, "DB_PATH", db_path)
    monkeypatch.setattr(_config, "OUTPUTS_DIR", outputs)
    monkeypatch.setattr(_config, "TMP_DIR", tmp)
    monkeypatch.setattr(_config, "COLLECT_OUT_DIR", collect)
    monkeypatch.setattr(_config, "DATA_HUB_BUILT_DIR", hub)
    monkeypatch.setattr(_config, "HUB_DB_PATH", hub_db)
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


def test_restore_hub_dir_existing_is_restored_byte_for_byte(sb: Any) -> None:
    """派生层目录跑前存在：本次新写的文件必须被整目录覆盖回跑前内容。"""
    from stockgroup.ui import rollback

    sb.hub.mkdir(parents=True, exist_ok=True)
    keep = sb.hub / "universe_20261217.csv"
    keep.write_text("code,name\n000001,跑前写入\n", encoding="utf-8")
    keep_before = _sha256(keep)

    snap = rollback.prepare(RUN_DATE, RUN_COMPACT)
    assert snap.hub_existed is True and snap.hub_copy is not None, "快照须带派生层副本"
    assert snap.hub_db_existed is True and snap.hub_db_copy is not None, (
        "快照须带派生层库副本"
    )
    try:
        # 模拟本次运行：改写已有份 + 新增当日份
        keep.write_text("code,name\n000001,被本次改写\n", encoding="utf-8")
        today = sb.hub / "universe_20261218.csv"
        today.write_text("code,name\n000001,本次新增\n", encoding="utf-8")
        facts = rollback.restore(snap)
    finally:
        rollback.discard(snap)

    assert facts["hub_action"] == "restored", f"派生层目录须报 restored：{facts}"
    assert keep.is_file() and _sha256(keep) == keep_before, "跑前份必须逐字节还原"
    assert not today.exists(), "本次新增的当日份必须被抹掉（不在跑前副本里）"


def test_restore_hub_dir_absent_before_is_removed(sb: Any) -> None:
    """派生层目录跑前不存在：本次新造的目录必须整个删掉。"""
    from stockgroup.ui import rollback

    assert not sb.hub.exists(), "前置：跑前不该有派生层目录"
    snap = rollback.prepare(RUN_DATE, RUN_COMPACT)
    assert snap.hub_existed is False and snap.hub_copy is None
    try:
        sb.hub.mkdir(parents=True, exist_ok=True)
        (sb.hub / "universe_20261218.csv").write_text("x\n", encoding="utf-8")
        facts = rollback.restore(snap)
    finally:
        rollback.discard(snap)

    assert facts["hub_action"] == "removed", f"派生层目录须报 removed：{facts}"
    assert not sb.hub.exists(), "跑前不存在的派生层目录必须整个删掉"


def test_restore_hub_db_existing_restores_sha256(sb: Any) -> None:
    """派生层库跑前存在：还原后 sha256 与跑前逐字节一致，响应给出该摘要。"""
    from stockgroup.ui import rollback

    before = _sha256(sb.hub_db)
    assert before, "前置：派生层库替身必须存在"
    snap = rollback.prepare(RUN_DATE, RUN_COMPACT)
    try:
        _make_sqlite(sb.hub_db, "written-by-this-run")
        assert _sha256(sb.hub_db) != before, "前置：本次应把库改写掉"
        facts = rollback.restore(snap)
    finally:
        rollback.discard(snap)

    assert facts["hub_db_restored"] is True, f"派生层库须报已还原：{facts}"
    assert _sha256(sb.hub_db) == before, "派生层库必须逐字节还原到跑前"
    assert facts["hub_db_sha256"] == before, (
        f"响应里的 sha256 须等于跑前摘要：{facts.get('hub_db_sha256')}"
    )


def test_restore_hub_db_absent_before_is_deleted(sb: Any) -> None:
    """派生层库跑前不存在：本次生成的库连旁挂文件一起删掉。"""
    from stockgroup.ui import rollback

    sb.hub_db.unlink()
    for suffix in ("-wal", "-shm"):
        Path(f"{sb.hub_db}{suffix}").unlink(missing_ok=True)
    snap = rollback.prepare(RUN_DATE, RUN_COMPACT)
    assert snap.hub_db_existed is False and snap.hub_db_copy is None
    try:
        _make_sqlite(sb.hub_db, "created-by-this-run")
        Path(f"{sb.hub_db}-wal").write_text("x", encoding="utf-8")
        facts = rollback.restore(snap)
    finally:
        rollback.discard(snap)

    assert facts["hub_db_restored"] is False, f"本次新造不该算「还原」：{facts}"
    assert not sb.hub_db.exists(), "跑前不存在的派生层库必须删掉"
    assert not Path(f"{sb.hub_db}-wal").exists(), "旁挂 -wal 也必须删掉"
    assert facts["hub_db_sha256"] == "", "库已不存在，摘要应为空串"


def test_old_style_snapshot_keeps_hub_untouched(sb: Any) -> None:
    """旧式 Snapshot（无四个 hub 字段）restore：派生层两块一律 kept，绝不误删。"""
    from stockgroup.ui import rollback

    sb.hub.mkdir(parents=True, exist_ok=True)
    sentinel = sb.hub / "real_looking.csv"
    sentinel.write_text("keep me\n", encoding="utf-8")
    hub_db_before = _sha256(sb.hub_db)

    old = rollback.Snapshot(
        as_of=RUN_DATE,
        run_compact=RUN_COMPACT,
        dir_path=sb.tmp / "old_snap",
        db_copy=None,
        outputs_copy=None,
        outputs_existed=False,
    )
    facts = rollback.restore(old)

    assert facts["hub_action"] == "kept", f"旧快照不得动派生层目录：{facts}"
    assert facts["hub_db_restored"] is False, f"旧快照不得动派生层库：{facts}"
    assert sentinel.is_file(), "派生层目录里的真实文件不得被旧快照删掉"
    assert _sha256(sb.hub_db) == hub_db_before, "派生层库不得被旧快照改动"


def test_abort_payload_carries_three_hub_keys(
    sb: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """终止响应必须带 hub_action / hub_db_restored / hub_db_sha256，并真的回滚派生层。"""
    from stockgroup.ui import server as srv
    from stockgroup.ui import sources as ui_sources

    monkeypatch.setattr(
        srv,
        "read_bar_latest_date",
        lambda: {"ok": True, "date": RUN_DATE, "source": "bar", "error": None},
    )
    monkeypatch.setattr(ui_sources, "today_dashed", lambda: "2026-12-19")
    monkeypatch.setattr(srv, "today_dashed", lambda: "2026-12-19", raising=False)
    before = _sha256(sb.hub_db)

    class _FakeProc:
        """替身进程：起跑后往派生层目录与派生层库各写一份，模拟两阶段已跑。"""

        pid = 4321

        def __init__(self) -> None:
            day_dir = sb.outputs / RUN_COMPACT
            day_dir.mkdir(parents=True, exist_ok=True)
            (day_dir / ".lock").write_text("pid=4321 at=test\n", encoding="utf-8")
            sb.hub.mkdir(parents=True, exist_ok=True)
            (sb.hub / "universe_20261218.csv").write_text("x\n", encoding="utf-8")
            _make_sqlite(sb.hub_db, "written-by-this-run")
            self._code: int | None = None

        def poll(self) -> int | None:
            """返回预设退出码。"""
            return self._code

        def terminate(self) -> None:
            """记录被终止并立刻报退出。"""
            self._code = 0

        def kill(self) -> None:
            """记录被强杀（本用例不应走到）。"""
            self._code = -9

    monkeypatch.setattr(srv.subprocess, "Popen", lambda *_a, **_k: _FakeProc())
    monkeypatch.setattr(srv, "RUN_LOCK_CONFIRM_SECONDS", 2.0)

    with _server_port() as port:
        assert _request(port, "POST", "/api/run")[0] == 202
        status, _headers, payload = _request(port, "POST", "/api/run/abort")
    data = json.loads(payload.decode("utf-8"))

    assert status == 200, f"终止应 200，实际 {status}：{data}"
    for key in ("hub_action", "hub_db_restored", "hub_db_sha256"):
        assert key in data, f"响应须带新键 {key}：{data}"
    assert data["hub_action"] in ("restored", "removed"), f"派生层应被回滚：{data}"
    assert data["hub_db_restored"] is True, f"派生层库应被还原：{data}"
    assert data["hub_db_sha256"] == before, "响应摘要须等于跑前摘要"
    assert not (sb.hub / "universe_20261218.csv").exists(), "本次新写的派生层份须消失"


def _request(port: int, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
    """向临时服务发一次请求，返回 (状态码, 响应头, 响应体)。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


@contextmanager
def _server_port() -> Any:
    """起一个只绑 127.0.0.1 的临时 UI 服务，用例结束即关。"""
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

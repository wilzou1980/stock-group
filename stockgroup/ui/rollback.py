"""首页「启动复盘」的回滚支持：启动前拍快照、终止后还原。

功能：
    需求 `docs/需求/需求_20261220_首页UI改版.md` §一④ 要求「终止并回滚」能把
    整库与当日产物还原到点击启动之前。本模块只做三件事：启动前拍快照、
    终止后还原、收尾时清理旧快照。它**不写业务表、不改产物内容**，只做
    文件级复制与删除，故不违反「UI 只读、唯一写入口是 CLI」的边界。

边界：
    - 快照落在 `data/tmp/rollback/<跑批日>_<时间戳>/`，不进 `data/outputs/`；
    - 只还原与本次界面启动相关的库文件和 `<跑批日>` 产物目录，
      `data/collect/` 一个字节都不碰（需求 §四）；
    - 复制/还原失败即抛 `OSError` 或 `sqlite3.Error`，由调用方转成 HTTP 500，
      绝不静默当成「已回滚」。
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from stockgroup import config

# 快照根目录名（落在 `config.TMP_DIR` 下，与真实产物目录隔离）
SNAPSHOT_DIR_NAME: str = "rollback"

# 保留最近几份快照：Q-2 定 3 份，更老的整目录删掉
KEEP_SNAPSHOTS: int = 3

# 库文件的旁挂文件后缀：还原前必须清掉，否则旧 -wal 会把还原的库盖回半旧状态
_DB_SIDE_SUFFIXES: tuple[str, ...] = ("-wal", "-shm")


@dataclass(frozen=True)
class Snapshot:
    """一次启动前的快照句柄。

    属性：
        as_of: 数据日（带横线），只作说明与日志。
        run_compact: 跑批日（紧凑 8 位），决定产物目录名。
        dir_path: 本份快照所在目录。
        db_copy: 库副本路径；库本来就不存在时为 None（还原时不动库）。
        outputs_copy: 产物目录副本；启动前不存在时为 None。
        outputs_existed: 启动前 `<跑批日>` 产物目录是否存在。

    说明：本类是纯数据，不带行为；所有副作用都在模块函数里，便于测试替换。
    """

    as_of: str
    run_compact: str
    dir_path: Path
    db_copy: Path | None
    outputs_copy: Path | None
    outputs_existed: bool


def snapshot_root() -> Path:
    """返回快照根目录（不存在时返回路径本身，不建目录）。

    功能：给 prepare/prune 与测试一个统一的路径来源，避免各处重复拼。
    参数：无。
    返回：`<TMP_DIR>/rollback` 的 Path。
    异常：无。
    副作用：无（只拼路径）。
    """
    return Path(config.TMP_DIR) / SNAPSHOT_DIR_NAME


def outputs_dir_of(run_compact: str) -> Path:
    """返回某跑批日对应的产物目录。

    功能：把「产物目录在哪」收敛到一处，快照与还原共用同一口径。
    参数：
        run_compact: 跑批日紧凑串，如 `20261218`。
    返回：`<OUTPUTS_DIR>/<run_compact>` 的 Path。
    异常：无。
    副作用：无（只拼路径）。
    """
    return Path(config.OUTPUTS_DIR) / run_compact


def lock_path_of(run_compact: str) -> Path:
    """返回某跑批日的 CLI 当日锁路径。

    功能：与 `pipeline/runner.py` 的 `.lock` 同一路径；UI 只删自己启动那次留下的锁。
    参数：
        run_compact: 跑批日紧凑串。
    返回：`<OUTPUTS_DIR>/<run_compact>/.lock` 的 Path。
    异常：无。
    副作用：无（只拼路径）。
    """
    return outputs_dir_of(run_compact) / ".lock"


def skip_flag_path_of(run_compact: str) -> Path:
    """返回某跑批日的「当日已完成」标记文件路径。

    功能：与 `pipeline/runner.py::SKIP_FLAG_TEMPLATE` 同口径，
          `data/tmp/skip_daily_<跑批日>.flag`。
    参数：
        run_compact: 跑批日紧凑串。
    返回：标记文件 Path。
    异常：无。
    副作用：无（只拼路径）。
    """
    return Path(config.TMP_DIR) / f"skip_daily_{run_compact}.flag"


def sha256_of(path: Path) -> str:
    """算出文件的 SHA-256（分块读，避免把 400MB 库整个读进内存）。

    功能：给回执与测试一个可比的指纹，用来证明「还原后与启动前逐字节一致」。
    参数：
        path: 目标文件。
    返回：小写十六进制摘要；文件不存在时返回空串。
    异常：`PermissionError`/`OSError` 由 open 抛出（不吞，调用方需知道读不到）。
    副作用：无（只读）。
    """
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _backup_db(source: Path, target: Path) -> None:
    """把库文件逐字节复制成快照，旁挂的 `-wal`/`-shm` 一并复制。

    功能：需求 §三 A-04 的验收口径是「`data/stockgroup.db` 的 sha256 恢复一致」，
          所以这里必须做**字节级复制**而不是 `Connection.backup()` 的逻辑备份
          （逻辑备份会重排页面，内容等价但摘要不同，过不了 A-04 的比对）。
          单复制主库文件在 WAL 模式下会丢掉未合并的 `-wal`，故旁挂文件同时复制，
          还原时一并放回去，磁盘状态与快照时刻逐字节相同。
    参数：
        source: 源库路径。
        target: 快照里的目标库路径（会被覆盖）。
    返回：无。
    异常：
        `OSError`: 源库读不到或目标写不进（调用方不得起子进程）。
    副作用：新建/覆盖 target 及其旁挂文件。
    """
    shutil.copy2(source, target)
    for suffix in _DB_SIDE_SUFFIXES:
        side = Path(f"{source}{suffix}")
        if side.is_file():
            shutil.copy2(side, Path(f"{target}{suffix}"))


def prepare(as_of: str, run_compact: str) -> Snapshot:
    """启动复盘之前拍一份可还原的快照。

    功能：把整库复制到 `<TMP_DIR>/rollback/<跑批日>_<时间戳>/stockgroup.db`，
          并在启动前 `<跑批日>` 产物目录存在时整目录复制一份；不存在就只记事实，
          终止时据此删掉本次运行新造的目录。
    参数：
        as_of: 数据日（带横线），仅用于日志与快照元数据。
        run_compact: 跑批日紧凑串，决定产物目录。
    返回：
        快照句柄 `Snapshot`。
    异常：
        `OSError`: 快照目录建不出来或产物目录复制失败（此时调用方不得起子进程）。
        `sqlite3.Error`: 库备份失败（同上）。
    副作用：
        在 `config.TMP_DIR` 下新建一个快照目录，可能复制整库与整个产物目录。
    """
    root = snapshot_root()
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dir_path = root / f"{run_compact}_{stamp}"
    # 同一秒内连点两次「启动」时加序号，绝不覆盖上一份快照
    suffix = 1
    while dir_path.exists():
        suffix += 1
        dir_path = root / f"{run_compact}_{stamp}_{suffix}"
    dir_path.mkdir(parents=True, exist_ok=False)

    db_source = Path(config.DB_PATH)
    db_copy: Path | None = None
    if db_source.is_file():
        db_copy = dir_path / "stockgroup.db"
        _backup_db(db_source, db_copy)

    outputs_src = outputs_dir_of(run_compact)
    outputs_existed = outputs_src.is_dir()
    outputs_copy: Path | None = None
    if outputs_existed:
        outputs_copy = dir_path / "outputs"
        shutil.copytree(outputs_src, outputs_copy)

    return Snapshot(
        as_of=as_of,
        run_compact=run_compact,
        dir_path=dir_path,
        db_copy=db_copy,
        outputs_copy=outputs_copy,
        outputs_existed=outputs_existed,
    )


def discard(snap: Snapshot) -> None:
    """丢掉一份没用上的快照（子进程没起来时调用）。

    功能：启动失败时不留垃圾目录，避免 prune 把真正的可还原快照挤掉。
    参数：
        snap: `prepare()` 的返回。
    返回：无。
    异常：无（目录已不在时视为成功）。
    副作用：删除快照目录整棵树。
    """
    shutil.rmtree(snap.dir_path, ignore_errors=True)


def restore(snap: Snapshot) -> dict[str, Any]:
    """把库与当日产物还原到快照时刻，并清掉本次运行留下的锁与标记。

    功能：按 Q-1「整库快照还原」执行：
          ① 产物目录——启动前存在则整目录覆盖回去，不存在则删掉本次新造的；
          ② 库文件——清掉 `-wal`/`-shm` 后整文件覆盖回去；
          ③ 清掉 `.lock` 与当日「已完成」标记，使下一次启动不被挡住。
    参数：
        snap: `prepare()` 的返回。
    返回：
        {"db_restored": bool, "outputs_action": "restored"|"removed"|"kept",
         "removed_files": [文件名...], "db_sha256": str}。
    异常：
        `OSError`: 删除或复制失败（调用方须如实报失败，不得声称已回滚）。
    副作用：
        覆盖 `config.DB_PATH`；覆盖或删除 `<OUTPUTS_DIR>/<跑批日>`；
        删除 `.lock` 与 `skip_daily_<跑批日>.flag`。
    """
    outputs_dir = outputs_dir_of(snap.run_compact)
    outputs_action = "kept"
    if snap.outputs_existed:
        if outputs_dir.is_dir():
            shutil.rmtree(outputs_dir)
        if snap.outputs_copy is not None:
            shutil.copytree(snap.outputs_copy, outputs_dir)
        outputs_action = "restored"
    elif outputs_dir.is_dir():
        shutil.rmtree(outputs_dir)
        outputs_action = "removed"

    db_target = Path(config.DB_PATH)
    db_restored = False
    if snap.db_copy is not None and snap.db_copy.is_file():
        for suffix in _DB_SIDE_SUFFIXES:
            side = Path(str(db_target) + suffix)
            if side.exists():
                side.unlink()
        db_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snap.db_copy, db_target)
        # 快照里若有旁挂的 -wal/-shm，必须一并与主库放回，
        # 否则「主库旧页 + 缺 -wal」会得到一个比快照更旧的库。
        for suffix in _DB_SIDE_SUFFIXES:
            saved = Path(f"{snap.db_copy}{suffix}")
            if saved.is_file():
                shutil.copy2(saved, Path(f"{db_target}{suffix}"))
        db_restored = True

    removed_files: list[str] = []
    for artifact in (lock_path_of(snap.run_compact), skip_flag_path_of(snap.run_compact)):
        if artifact.exists():
            artifact.unlink()
            removed_files.append(artifact.name)

    return {
        "db_restored": db_restored,
        "outputs_action": outputs_action,
        "removed_files": removed_files,
        "db_sha256": sha256_of(db_target),
    }


def prune(keep: int = KEEP_SNAPSHOTS) -> list[str]:
    """只保留最近几份快照，更老的整目录删掉。

    功能：Q-2 要求「成功后清、保留最近 3 份」；快照里含整库副本，不清理会一直涨。
    参数：
        keep: 保留份数，须为正整数。
    返回：
        被删掉的快照目录名列表（按名字升序）。
    异常：
        `ValueError`: keep 小于 1 时抛出（静默保留 0 份等于把回滚能力删了）。
    副作用：删除快照根目录下多余的子目录。
    """
    if keep < 1:
        raise ValueError(f"keep 至少为 1，收到 {keep}")
    root = snapshot_root()
    if not root.is_dir():
        return []
    candidates = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
    stale = candidates[:-keep] if len(candidates) > keep else []
    for path in stale:
        shutil.rmtree(path, ignore_errors=True)
    return [path.name for path in stale]

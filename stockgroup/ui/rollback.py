"""首页「启动复盘」的回滚支持：启动前拍快照、终止后还原。

功能：
    需求 `docs/需求/需求_20261220_首页UI改版.md` §一④ 要求「终止并回滚」能把
    整库与当日产物还原到点击启动之前。本模块只做三件事：启动前拍快照、
    终止后还原、收尾时清理旧快照。它**不写业务表、不改产物内容**，只做
    文件级复制与删除，故不违反「UI 只读、唯一写入口是 CLI」的边界。

边界：
    - 快照落在 `data/tmp/rollback/<跑批日>_<时间戳>/`，不进 `data/outputs/`；
    - 还原范围 = 库文件 + `<跑批日>` 产物目录 + 采集落盘目录 + 派生层目录
      （`config.DATA_HUB_BUILT_DIR`）+ 派生层库（`config.HUB_DB_PATH`）+ 当日锁与
      「已完成」标记；
      采集落盘目录（`config.COLLECT_OUT_DIR`，即 `data/collect/`）**要还原**——
      需求 §一④ 的口径是「回滚今天的所有操作」，产物回了而 `collect/` 没回，
      库里读的源与盘上的源就不自洽（W136 真机实测：`universe.csv` 被重写却没被还原）；
      派生层两块是 W282 按需求 B-06 扩进来的：`run` 新增「派生层生产」「派生层灌库」
      两阶段会写 `data/hub` 与 `data/stockgroup_hub.db`，回滚必须一并还原到点击前。
      `prepare` 只认自产目录 `config.DATA_HUB_BUILT_DIR`——`config.hub_root()` 在
      legacy 时指向 BOT 只读区，legacy 下也不复制/删除它；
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

# 采集落盘目录里会被清掉的临时残留特征：采集写 CSV 时先落 `*-tmp` 再改名，
# 被打断就会留下这些半成品；回滚到跑前状态时它们本就不该存在。
_TMP_RESIDUE_MARK: str = "-tmp"

# 快照里保存「跑前状态文件」的子目录名（当日锁与「已完成」标记）
_STATE_DIR_NAME: str = "state"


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
        collect_copy: 采集落盘目录副本；启动前不存在时为 None。
        collect_existed: 启动前采集落盘目录是否存在。
        skip_flag_copy: 「已完成」标记副本；启动前不存在时为 None。
        skip_flag_existed: 启动前 `skip_daily_<跑批日>.flag` 是否存在。
        lock_copy: 当日锁副本；启动前不存在时为 None。
        lock_existed: 启动前 `.lock` 是否存在。
        hub_copy: 派生层目录副本（快照内 `hub/`）；启动前不存在时为 None。
        hub_existed: 启动前 `config.DATA_HUB_BUILT_DIR` 是否存在。
        hub_db_copy: 派生层库副本（快照内 `stockgroup_hub.db`）；启动前不存在时为 None。
        hub_db_existed: 启动前 `config.HUB_DB_PATH` 是否存在。
        hub_tracked: 这份快照是否拍过派生层两块（W282 起 `prepare()` 一律记 True）。
            只看四个 hub 字段不够：「跑前两块都不存在」时四个字段全是默认值，
            与 W282 之前的旧快照分辨不开，旧快照不动的判据会把本次新造的派生层
            目录与库留下来，回滚就不彻底；故另记一个显式标记。

    说明：本类是纯数据，不带行为；所有副作用都在模块函数里，便于测试替换。
          三个「是否存在」的布尔值是 W136 补的：跑前就有的标记/锁必须**还原**，
          不能像 W134 那样无条件删掉——12-18 那天 15:01 真跑过、标记本来在盘上，
          删掉等于谎称「这天没跑过」，下次点按钮会重跑一整天。
    """

    as_of: str
    run_compact: str
    dir_path: Path
    db_copy: Path | None
    outputs_copy: Path | None
    outputs_existed: bool
    collect_copy: Path | None = None
    collect_existed: bool = False
    skip_flag_copy: Path | None = None
    skip_flag_existed: bool = False
    lock_copy: Path | None = None
    lock_existed: bool = False
    hub_copy: Path | None = None
    hub_existed: bool = False
    hub_db_copy: Path | None = None
    hub_db_existed: bool = False
    hub_tracked: bool = False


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


def collect_dir_of() -> Path:
    """返回采集落盘目录（即 `data/collect/`）。

    功能：把「采集目录在哪」收敛到一处。路径取自 `config.COLLECT_OUT_DIR`
          （`stockgroup/config.py:73`，`DATA_DIR/"collect"`），与
          `pipeline/runner.py` 打印「采集完成，落盘目录 …」用的是同一个常量，
          本模块不自造常量名。
    参数：无。
    返回：采集落盘目录 Path。
    异常：无。
    副作用：无（只读模块常量）。
    """
    return Path(config.COLLECT_OUT_DIR)


def hub_dir_of() -> Path:
    """返回派生层目录（即 `data/hub`，自产目录）。

    功能：只用 `config.DATA_HUB_BUILT_DIR`（自产目录），不用 `config.hub_root()`
          ——后者在 legacy 时指向 BOT 只读区，回滚绝不能去复制或删除它。
    参数：无。
    返回：派生层目录 Path。
    异常：无。
    副作用：无（只读模块常量）。
    """
    return Path(config.DATA_HUB_BUILT_DIR)


def hub_db_path_of() -> Path:
    """返回派生层库文件路径（即 `data/stockgroup_hub.db`）。

    功能：把「派生层库在哪」收敛到一处，快照与还原共用同一口径。
    参数：无。
    返回：派生层库 Path。
    异常：无。
    副作用：无（只读模块常量）。
    """
    return Path(config.HUB_DB_PATH)


def _state_copy(dir_path: Path, name: str) -> Path:
    """返回快照内保存「跑前状态文件」的副本路径。

    功能：当日锁与「已完成」标记放在快照的 `state/` 子目录下，文件名保持原样
          （`.lock`、`skip_daily_<跑批日>.flag`），便于人工进快照目录核对。
    参数：
        dir_path: 快照目录。
        name: 原文件名。
    返回：副本路径（不创建目录）。
    异常：无。
    副作用：无。
    """
    return dir_path / _STATE_DIR_NAME / name


def _tmp_residues(collect_dir: Path) -> list[Path]:
    """列出采集目录里的 `-tmp` 半成品残留。

    功能：采集写 CSV 采用「先写 `<name>-tmp` 再改名」，进程被打断就会留下这些
          半成品；回滚到跑前状态时它们本不该存在，故一并清掉。
    参数：
        collect_dir: 采集落盘目录。
    返回：命中的路径列表（文件或目录）；目录不存在时为空列表。
    异常：无（`iterdir` 的 `PermissionError` 会抛出，由调用方按复制失败处理）。
    副作用：只读目录项。
    """
    if not collect_dir.is_dir():
        return []
    return [p for p in collect_dir.iterdir() if _TMP_RESIDUE_MARK in p.name]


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
          同时记下三样「跑前状态」：采集落盘目录整目录副本、当日锁与「已完成」
          标记是否存在（存在则连内容一起复制）。W136 真机实测抓到的两个缺陷都出在
          这里：标记被无条件删、`data/collect/` 完全没进快照。
    参数：
        as_of: 数据日（带横线），仅用于日志与快照元数据。
        run_compact: 跑批日紧凑串，决定产物目录。
    返回：
        快照句柄 `Snapshot`。
    异常：
        `OSError`: 快照目录建不出来或产物目录复制失败（此时调用方不得起子进程）。
        `sqlite3.Error`: 库备份失败（同上）。
    副作用：
        在 `config.TMP_DIR` 下新建一个快照目录，可能复制整库、整个产物目录、
        采集落盘目录，以及锁与标记两个小文件。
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

    collect_src = collect_dir_of()
    collect_existed = collect_src.is_dir()
    collect_copy: Path | None = None
    if collect_existed:
        collect_copy = dir_path / "collect"
        shutil.copytree(collect_src, collect_copy)

    # 派生层目录与派生层库：run 的「派生层生产」「派生层灌库」两阶段会写它们，
    # 回滚到点击前必须一并拍下（需求 B-06）。只认自产目录与 HUB_DB_PATH。
    hub_src = hub_dir_of()
    hub_existed = hub_src.is_dir()
    hub_copy: Path | None = None
    if hub_existed:
        hub_copy = dir_path / "hub"
        shutil.copytree(hub_src, hub_copy)

    hub_db_src = hub_db_path_of()
    hub_db_existed = hub_db_src.is_file()
    hub_db_copy: Path | None = None
    if hub_db_existed:
        hub_db_copy = dir_path / "stockgroup_hub.db"
        _backup_db(hub_db_src, hub_db_copy)

    # 锁与「已完成」标记：只记存在性 + 内容（各只有几十字节），还原时按记录放置
    state_dir = dir_path / _STATE_DIR_NAME
    skip_src = skip_flag_path_of(run_compact)
    skip_flag_existed = skip_src.is_file()
    skip_flag_copy: Path | None = None
    if skip_flag_existed:
        state_dir.mkdir(parents=True, exist_ok=True)
        skip_flag_copy = _state_copy(dir_path, skip_src.name)
        shutil.copy2(skip_src, skip_flag_copy)

    lock_src = lock_path_of(run_compact)
    lock_existed = lock_src.is_file()
    lock_copy: Path | None = None
    if lock_existed:
        state_dir.mkdir(parents=True, exist_ok=True)
        lock_copy = _state_copy(dir_path, lock_src.name)
        shutil.copy2(lock_src, lock_copy)

    return Snapshot(
        as_of=as_of,
        run_compact=run_compact,
        dir_path=dir_path,
        db_copy=db_copy,
        outputs_copy=outputs_copy,
        outputs_existed=outputs_existed,
        collect_copy=collect_copy,
        collect_existed=collect_existed,
        skip_flag_copy=skip_flag_copy,
        skip_flag_existed=skip_flag_existed,
        lock_copy=lock_copy,
        lock_existed=lock_existed,
        hub_copy=hub_copy,
        hub_existed=hub_existed,
        hub_db_copy=hub_db_copy,
        hub_db_existed=hub_db_existed,
        hub_tracked=True,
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


def _hub_tracked(snap: Snapshot) -> bool:
    """判断这份快照是否拍过派生层两块（`data/hub` 与 `stockgroup_hub.db`）。

    功能：W282 之前的旧 Snapshot（四个 hub 字段全是默认值、`hub_tracked` 也是
        False）没有拍派生层；
        旧快照误调 restore 时**绝不能**按「跑前不存在」去删盘上真实的
        `data/hub` 与 `stockgroup_hub.db`，故未 tracked 时派生层两块的动作都记
        `kept`、一律不动。
        W282 起 `prepare()` 显式记 `hub_tracked=True`：只按四个字段判会漏掉
        「跑前两块都不存在」哪一态（四字段全默认），本次新造的反而删不掉。
        为兼容不带该属性的旧对象，四个字段任一为真也当 tracked 看待。
    参数：
        snap: `prepare()` 的返回或等价旧式对象。
    返回：`hub_tracked` 为真或四个 hub 字段中任一为真即 True。
    异常：无。
    副作用：无（只读字段）。
    """
    return (
        getattr(snap, "hub_tracked", False)
        or snap.hub_existed
        or snap.hub_copy is not None
        or snap.hub_db_existed
        or snap.hub_db_copy is not None
    )


def _restore_hub_dir(snap: Snapshot) -> str:
    """还原派生层目录（`config.DATA_HUB_BUILT_DIR`）。

    功能：跑前存在则整目录覆盖回快照副本（顺带抹掉本次新写的当日份与 latest
        四件）；跑前不存在而本次新造了则整目录删掉。动作三值
        `restored`/`removed`/`kept`，与 outputs/collect 同口径。
    参数：
        snap: 已判定 `_hub_tracked` 为真的快照。
    返回：动作字符串。
    异常：
        `OSError`: 删除或复制失败（调用方须如实报失败）。
    副作用：覆盖或删除 `config.DATA_HUB_BUILT_DIR`。
    """
    hub_dir = hub_dir_of()
    if snap.hub_existed and snap.hub_copy is not None and snap.hub_copy.is_dir():
        if hub_dir.is_dir():
            shutil.rmtree(hub_dir)
        shutil.copytree(snap.hub_copy, hub_dir)
        return "restored"
    if not snap.hub_existed and hub_dir.is_dir():
        shutil.rmtree(hub_dir)
        return "removed"
    return "kept"


def _restore_hub_db(snap: Snapshot) -> bool:
    """还原派生层库（`config.HUB_DB_PATH`）。

    功能：跑前有快照副本则清掉 `-wal`/`-shm` 后逐字节 copy2 回去（连同快照里
        若有旁挂文件一并放回，保证 sha256 与跑前一致）；跑前不存在而本次新生成了
        则删主库及其旁挂、返回 False。没有快照副本且跑前存在时不动它。
    参数：
        snap: 已判定 `_hub_tracked` 为真的快照。
    返回：是否发生了「覆盖还原」（即 `hub_db_restored`）。
    异常：
        `OSError`: 删除或复制失败（调用方须如实报失败）。
    副作用：覆盖或删除 `config.HUB_DB_PATH` 及其 `-wal`/`-shm`。
    """
    hub_db = hub_db_path_of()
    if snap.hub_db_copy is not None and snap.hub_db_copy.is_file():
        for suffix in _DB_SIDE_SUFFIXES:
            side = Path(f"{hub_db}{suffix}")
            if side.exists():
                side.unlink()
        hub_db.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snap.hub_db_copy, hub_db)
        for suffix in _DB_SIDE_SUFFIXES:
            saved = Path(f"{snap.hub_db_copy}{suffix}")
            if saved.is_file():
                shutil.copy2(saved, Path(f"{hub_db}{suffix}"))
        return True
    if not snap.hub_db_existed and hub_db.exists():
        hub_db.unlink()
        for suffix in _DB_SIDE_SUFFIXES:
            side = Path(f"{hub_db}{suffix}")
            if side.exists():
                side.unlink()
    return False


def restore(snap: Snapshot) -> dict[str, Any]:
    """把库、当日产物、采集落盘目录、派生层两块与状态文件还原到快照时刻。

    功能：按 Q-1「整库快照还原」执行：
          ① 产物目录——启动前存在则整目录覆盖回去，不存在则删掉本次新造的；
          ② 库文件——清掉 `-wal`/`-shm` 后整文件覆盖回去；
          ③ 采集落盘目录——启动前存在则整目录覆盖回去，不存在则删掉本次新造的；
             并清掉重写时留下的 `*-tmp` 半成品；
          ④ 派生层目录与派生层库（W282 按需求 B-06 扩充）——跑前存在则覆盖回
             快照副本、跑前不存在而本次新造则删除；旧快照未拍过这两块时一律
             不动（`_hub_tracked` 判据，防止按「跑前不存在」误删真实目录）；
          ⑤ 当日锁与「已完成」标记——**按跑前状态**还原：跑前有就放回原内容，
             跑前没有才删除。W134 曾无条件删除，等于把「12-18 已跑过」改成
              「没跑过」，下次点按钮会重跑一整天（W136 真机实测抓到的缺陷 1）。
    参数：
        snap: `prepare()` 的返回。
    返回：
        {"db_restored": bool, "outputs_action": "restored"|"removed"|"kept",
         "collect_action": "restored"|"removed"|"kept",
         "hub_action": "restored"|"removed"|"kept", "hub_db_restored": bool,
         "removed_files": [文件名...], "restored_files": [文件名...],
         "db_sha256": str, "hub_db_sha256": str}。
    异常：
        `OSError`: 删除或复制失败（调用方须如实报失败，不得声称已回滚）。
    副作用：
        覆盖 `config.DB_PATH`；覆盖或删除 `<OUTPUTS_DIR>/<跑批日>`；
        覆盖或删除 `config.COLLECT_OUT_DIR`；覆盖或删除 `data/hub` 与
        `data/stockgroup_hub.db`；还原或删除 `.lock` 与
        `skip_daily_<跑批日>.flag`。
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

    collect_dir = collect_dir_of()
    collect_action = "kept"
    if snap.collect_existed:
        if collect_dir.is_dir():
            shutil.rmtree(collect_dir)
        if snap.collect_copy is not None:
            shutil.copytree(snap.collect_copy, collect_dir)
        collect_action = "restored"
    elif collect_dir.is_dir():
        shutil.rmtree(collect_dir)
        collect_action = "removed"

    hub_action = "kept"
    hub_db_restored = False
    if _hub_tracked(snap):
        hub_action = _restore_hub_dir(snap)
        hub_db_restored = _restore_hub_db(snap)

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
    restored_files: list[str] = []

    # 采集目录里的 `-tmp` 半成品：多数情况由上面的整目录还原顺手带走，
    # 但「跑前不存在采集目录」或还原后又有人写入时仍可能残留，故再清一遍。
    for residue in _tmp_residues(collect_dir):
        if residue.is_dir():
            shutil.rmtree(residue)
        else:
            residue.unlink()
        removed_files.append(residue.name)

    # 状态文件按跑前状态还原：存在的放回原内容，不存在的才删。
    state_pairs = (
        (lock_path_of(snap.run_compact), snap.lock_copy, snap.lock_existed),
        (
            skip_flag_path_of(snap.run_compact),
            snap.skip_flag_copy,
            snap.skip_flag_existed,
        ),
    )
    for target, copy, existed in state_pairs:
        if existed and copy is not None and copy.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(copy, target)
            restored_files.append(target.name)
        elif not existed and target.exists():
            target.unlink()
            removed_files.append(target.name)

    return {
        "db_restored": db_restored,
        "outputs_action": outputs_action,
        "collect_action": collect_action,
        "hub_action": hub_action,
        "hub_db_restored": hub_db_restored,
        "removed_files": removed_files,
        "restored_files": restored_files,
        "db_sha256": sha256_of(db_target),
        "hub_db_sha256": sha256_of(hub_db_path_of()),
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

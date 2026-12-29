"""`run_progress.json` 的唯一写实现（契约 §9.1，UI 判定进度的唯一来源）。

功能：
    把「一次 `run` 跑到哪一步」写成 `data/outputs/<YYYYMMDD>/run_progress.json`，
    供 `stockgroup/ui` 轮询。本模块只做三件事：维护内存中的进度字典、按契约
    给出的枚举推进阶段状态、原子落盘。**不含任何阶段业务**——阶段调用谁、
    失败怎么退码全部在 `pipeline/runner.py`。

    UI 侧的读取规则（契约 §9.1）在本模块之外实现，故这里只保证写入侧满足判据：
    ① 文件不存在即「未运行」，所以**第一版必须在最慢的阶段（采集行情）之前写完**；
    ② 原子替换（写同目录 `.tmp` 再 `os.replace`），任何时刻读者只会看到完整 JSON，
       看不到写了一半的文件；
    ③ 八个阶段**开跑前一次性预置为 `PENDING`**，UI 才能算百分比分母；
    ④ `started_at`/`updated_at`/`finished_at` 一律 UTC TEXT `YYYY-MM-DD HH:MM:SS`
       （规范 1.6 时间口径），`tz` 常驻 `"UTC"` 供人核对，不靠猜。

    阶段名的八个字面量在这里定稿，与 `contracts/cli-contracts.md` §9.1 逐字一致。
    `stockgroup/ui/sources.py:35` 有一份同值常量（那边判进度要用），两处必须同步；
    本模块不改那个文件（非我创建，属 C-01 范围），漂移风险已登记进回执。

参数：无（模块级只有常量与类）。
返回：无（无模块级状态）。
异常：
    `OSError`: 产物目录建不出来或文件写不进——**不吞**，因为进度写不成整轮就是假的。
副作用：
    覆盖写 `<out_dir>/run_progress.json`（经 `.tmp` 中转）。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` §9.1（L467-660）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stockgroup import config

# 八个阶段名：逐字取 cli-contracts.md §9.1，顺序即执行顺序，不许改写或增删
STAGE_COLLECT: str = "采集行情"
# 阶段 2：等价命令 18 build-hub，生产当日派生层数据（12 数据集）
STAGE_HUBBUILD: str = "派生层生产"
# 阶段 3：等价命令 19 ingest-hub，把当日派生层灌进 hub 库
STAGE_INGEST_HUB: str = "派生层灌库"
# 阶段 4：等价命令 5 check，验外部派生层
STAGE_CHECK: str = "数据门禁"
# 阶段 5：等价命令 7 screen，两套口径分档
STAGE_SCREEN: str = "选股"
# 阶段 6：等价命令 6 trader ×3，并行
STAGE_TRADERS: str = "交易员决策"
# 阶段 7：pipeline/gates.py 全轮校验
STAGE_GATES: str = "全轮校验"
# 阶段 8：等价命令 8 report（不含发信）
STAGE_REPORT: str = "报告"
# 折下来的邮件阶段：2026-12-29 起移出 run 编排，不再进 STAGE_NAMES，只留给 _stage_mail
STAGE_MAIL: str = "邮件"

# 阶段名的固定顺序：预置八个 PENDING 与逐项推进都按它（不含邮件）
STAGE_NAMES: tuple[str, ...] = (
    STAGE_COLLECT,
    STAGE_HUBBUILD,
    STAGE_INGEST_HUB,
    STAGE_CHECK,
    STAGE_SCREEN,
    STAGE_TRADERS,
    STAGE_GATES,
    STAGE_REPORT,
)

# 阶段状态五值：PENDING/RUNNING 只出现在进度文件里，OK/FAIL/SKIP 与 --json 同一套
STATUS_PENDING: str = "PENDING"
# 该阶段正在跑
STATUS_RUNNING: str = "RUNNING"
# 该阶段成功
STATUS_OK: str = "OK"
# 该阶段失败
STATUS_FAIL: str = "FAIL"
# 该阶段按规则跳过（不阻塞后续、不算失败）
STATUS_SKIP: str = "SKIP"

# 整轮状态四值；NOT_STARTED 不写文件，故本模块不会产出该值
OVERALL_RUNNING: str = "RUNNING"
# 全部阶段 OK 或 SKIP
OVERALL_SUCCESS: str = "SUCCESS"
# 任一阶段 FAIL
OVERALL_FAILED: str = "FAILED"

# 进度文件名，落点约定见契约 §9.1
PROGRESS_FILE_NAME: str = "run_progress.json"

# 原子替换的临时后缀：与目标同目录，才能保证 os.replace 是同一文件系统内的改名
PROGRESS_TMP_SUFFIX: str = ".tmp"

# 时区标记字段的固定值
TZ_TEXT: str = "UTC"

# 合法阶段状态集合，供写入前校验（防止误传中文或小写）
VALID_STATUSES: frozenset[str] = frozenset(
    {STATUS_PENDING, STATUS_RUNNING, STATUS_OK, STATUS_FAIL, STATUS_SKIP}
)


def now_utc_text() -> str:
    """取当前 UTC 时刻，格式化成契约规定的时间文本。

    功能：
        契约 §9.1 要求 `started_at`/`updated_at`/`finished_at` 用 UTC TEXT
        `YYYY-MM-DD HH:MM:SS`（对应 `config.DATETIME_FORMAT_UTC`）。全模块只此一处
        取时钟，避免各处各调一次 `datetime.now()` 造成同一次推进里两个时间戳不一致。

    参数：无。

    返回：
        形如 `2026-12-12 03:30:00` 的 UTC 文本。

    异常：无。

    副作用：只读系统时钟。
    """
    return datetime.now(UTC).strftime(config.DATETIME_FORMAT_UTC)


def blank_stage(name: str) -> dict[str, Any]:
    """造一项未开始的阶段记录。

    功能：
        契约 §9.1 规定阶段项含六个字段，未开始时 `started_at`/`finished_at`/
        `elapsed_sec` 为 `null`、`status` 为 `PENDING`。开跑前八个阶段全用本函数
        预置，字段集合从第一版起就是全集，UI 不必判键是否存在。

    参数：
        name: 阶段名，必须是 `STAGE_NAMES` 之一。

    返回：
        单阶段字典，可直接塞进 `stages` 数组。

    异常：
        `ValueError`: 阶段名不在八个之内（写错名字会让 UI 的步骤名对不上）。

    副作用：无（纯函数）。
    """
    if name not in STAGE_NAMES:
        raise ValueError(f"未知阶段名 {name!r}，只允许 {STAGE_NAMES}")
    return {
        "name": name,
        "status": STATUS_PENDING,
        "started_at": None,
        "finished_at": None,
        "elapsed_sec": None,
        "message": "未开始",
        # 步骤内真实计数：未开始时 0/1，UI 不必判键是否存在（W300）
        "progress": {"done": 0, "total": 1},
    }


@dataclass
class RunProgress:
    """一次 `run` 的进度视图，负责按契约推进状态并原子落盘。

    功能：
        持有一份与 `run_progress.json` 同构的字典，每改一次就整篇重写（原子替换）。
        重写而不是追加，是因为契约 §9.1 的语义是「当前快照」，不是日志。

    参数：
        out_dir: 当日产物目录 `data/outputs/<YYYYMMDD>/`，文件名固定。
        as_of_text: 跑批日 `YYYY-MM-DD`（**不是**数据日，见契约 §9.1 落点说明）。

    返回：无。

    异常：
        `OSError`: 目录建不出来或文件写不进。

    副作用：
        建出 `out_dir`；每次推进写一次 `run_progress.json`。
    """

    # 当日产物目录，进度文件与 .lock、四份交付件同处
    out_dir: Path
    # 跑批日，形如 2026-12-12
    as_of_text: str
    # 与文件同构的字典；构造时由本类自己填满，外部只经方法推进
    state: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """构造时预置一份「刚取到锁」的进度。

        功能：
            构造时填满字段全集：`overall_status="RUNNING"`、`current_stage="采集行情"`、
            八个阶段先全部预置为 `PENDING`。按契约 §9.1，取锁后的第一版进度须是
            「采集行情」为 `RUNNING`、其余七项 `PENDING`，故调用方必须在首版落盘前
            先调 `begin(STAGE_COLLECT, …)`（`run_pipeline` 即如此）；只调 `flush()`
            会写出 `current_stage` 指向 `PENDING` 项的不一致快照。

        参数：无。

        返回：无。

        异常：无。

        副作用：无（只填内存字段，落盘由 `flush()` 做）。
        """
        started = now_utc_text()
        self.state = {
            "as_of": self.as_of_text,
            "tz": TZ_TEXT,
            "pid": os.getpid(),
            "started_at": started,
            "updated_at": started,
            "finished_at": None,
            "current_stage": STAGE_COLLECT,
            "overall_status": OVERALL_RUNNING,
            "exit_code": None,
            "error": None,
            "stages": [blank_stage(name) for name in STAGE_NAMES],
        }

    def flush(self) -> Path:
        """把当前进度原子写到 `run_progress.json`。

        功能：
            先写同目录 `run_progress.json.tmp`，再 `os.replace()` 覆盖目标。
            `os.replace` 在同一文件系统内是原子改名，读者任何时刻看到的要么是
            上一版完整文件、要么是新一版完整文件，不会读到半个 JSON——这正是
            契约 §9.1 硬规则 3 要求的。UTF-8 无 BOM + `indent=2`（人读文件）。

        参数：无。

        返回：
            目标文件的绝对路径。

        异常：
            `OSError`: 目录建不出来或写不进（不吞：进度写不成整轮就是假的）。

        副作用：建 `out_dir`；覆盖写两个文件（目标 + 中转）。
        """
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.state["updated_at"] = now_utc_text()
        target = self.out_dir / PROGRESS_FILE_NAME
        staging = self.out_dir / (PROGRESS_FILE_NAME + PROGRESS_TMP_SUFFIX)
        text = json.dumps(self.state, ensure_ascii=False, indent=2) + "\n"
        with open(staging, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(staging, target)
        return target

    def begin(self, stage_name: str, message: str, total: int = 1) -> None:
        """标记某阶段开始并立即落盘。

        功能：
            把该阶段置为 `RUNNING`、写 `started_at`、把 `current_stage` 指到它，
            其余字段不动。契约 §9.1 要求**每阶段开始时更新一次** `updated_at`，
            UI 才敢用「30 分钟无更新」判疑似中断。`progress` 计数从 `0/total`
            起步（W300）：缺省 total=1，有真实子项的阶段（如交易员决策 3 位）
            由调用方传入。

        参数：
            stage_name: 阶段名，必须是八个之一。
            message: 当前动作摘要，如 `抓全池日K 4606 只`。
            total: 该阶段的应做子项总数，至少 1。

        返回：无。

        异常：
            `ValueError`: 阶段名不在八个之内，或 total 越界。

        副作用：写一次进度文件。
        """
        stage = self._stage(stage_name)
        if isinstance(total, bool) or not isinstance(total, int) or total < 1:
            raise ValueError(f"begin() 的 total 必须是 >=1 的整数，收到 {total!r}")
        stage["status"] = STATUS_RUNNING
        stage["started_at"] = now_utc_text()
        stage["finished_at"] = None
        stage["elapsed_sec"] = None
        stage["message"] = message
        # 阶段刚开始时真实计数为 0/total（W300：多给字段，既有字段语义不变）
        stage["progress"] = {"done": 0, "total": total}
        self.state["current_stage"] = stage_name
        self.flush()

    def set_progress(self, stage_name: str, done: int, total: int) -> None:
        """更新某阶段内的真实计数并立即落盘。

        功能：
            供阶段实现上报「已完成子项数 / 应做子项总数」（W300，需求单
            §五 Q-2）。只改该阶段的 `progress` 字段，状态与时间戳等既有字段
            一律不动；落盘仍走 `flush()` 的原子替换。

        参数：
            stage_name: 阶段名，必须是八个之一。
            done: 已完成数量，0 到 total 之间。
            total: 应做总数，至少 1。

        返回：无。

        异常：
            `ValueError`: 阶段名未知，或计数越界、非整数。

        副作用：写一次进度文件。
        """
        stage = self._stage(stage_name)
        if isinstance(done, bool) or isinstance(total, bool):
            raise TypeError("set_progress() 的 done/total 必须是整数，不能是 bool")
        if not isinstance(done, int) or not isinstance(total, int):
            raise TypeError(
                f"set_progress() 的 done/total 必须是整数，收到 {done!r}/{total!r}"
            )
        if total < 1 or done < 0 or done > total:
            raise ValueError(f"set_progress() 计数越界：done={done}, total={total}")
        stage["progress"] = {"done": done, "total": total}
        self.flush()

    def end(self, stage_name: str, status: str, message: str) -> None:
        """标记某阶段结案（`OK` 或 `FAIL`）并立即落盘。

        功能：
            写 `finished_at` 与 `elapsed_sec`（1 位小数），并把 `current_stage`
            清空——该阶段已收尾，下一阶段由 `begin()` 重新指过去。

        参数：
            stage_name: 阶段名。
            status: `OK` 或 `FAIL`（`SKIP` 走 `skip()`）。
            message: 结果摘要；`OK` 填关键计数，`FAIL` 填失败原因。

        返回：无。

        异常：
            `ValueError`: 阶段名未知，或 `status` 不是 `OK`/`FAIL`。

        副作用：写一次进度文件。
        """
        if status not in (STATUS_OK, STATUS_FAIL):
            raise ValueError(f"end() 只接受 OK/FAIL，收到 {status!r}；跳过请用 skip()")
        stage = self._stage(stage_name)
        stage["status"] = status
        stage["finished_at"] = now_utc_text()
        stage["elapsed_sec"] = self._elapsed(stage["started_at"])
        stage["message"] = message
        # 结案即真实计数做满（W300）
        stage["progress"] = {
            "done": stage["progress"]["total"],
            "total": stage["progress"]["total"],
        }
        self.state["current_stage"] = None
        self.flush()

    def skip(self, stage_name: str, message: str) -> None:
        """把某阶段记为 `SKIP` 并立即落盘。

        功能：
            契约 §9.1 的 `SKIP` 是独立态、不算失败（典型场景：没给 `--send-mail`
            时的「邮件」阶段）。跳过时 `started_at` 与 `elapsed_sec` 保持 `null`——
            它没跑过，编一个耗时才是假的。

        参数：
            stage_name: 阶段名。
            message: 跳过理由，如 `未给 --send-mail，跳过发信`。

        返回：无。

        异常：
            `ValueError`: 阶段名不在八个之内。

        副作用：写一次进度文件。
        """
        stage = self._stage(stage_name)
        stage["status"] = STATUS_SKIP
        stage["started_at"] = None
        stage["finished_at"] = None
        stage["elapsed_sec"] = None
        stage["message"] = message
        # 跳过也算结案，真实计数做满（W300）
        stage["progress"] = {
            "done": stage["progress"]["total"],
            "total": stage["progress"]["total"],
        }
        self.state["current_stage"] = None
        self.flush()

    def finish_success(self, exit_code: int = 0) -> None:
        """把整轮收成 `SUCCESS` 并立即落盘。

        功能：
            写 `finished_at`、`exit_code`，`current_stage` 与 `error` 归 `null`。
            只在全部阶段 `OK` 或 `SKIP` 时调用一次。

        参数：
            exit_code: 整轮退出码，成功恒为 0。

        返回：无。

        异常：无。

        副作用：写一次进度文件。
        """
        self.state["overall_status"] = OVERALL_SUCCESS
        self.state["exit_code"] = exit_code
        self.state["finished_at"] = now_utc_text()
        self.state["current_stage"] = None
        self.state["error"] = None
        self.flush()

    def finish_failure(
        self,
        stage_name: str,
        code: str,
        message: str,
        exit_code: int,
    ) -> None:
        """把整轮收成 `FAILED` 并立即落盘。

        功能：
            写 `error={stage, code, message}`、`finished_at`、`exit_code`。
            **下游阶段保持 `PENDING` 而不是改 `SKIP`**：契约 §9.1 的失败样例
            明确「下游未跑记 PENDING」，`SKIP` 的语义是「按规则主动跳过」，两者不能混。

        参数：
            stage_name: 出问题的阶段名。
            code: 失败码，如 `gate_failure` / `data_missing`。
            message: 面向人的失败摘要，如 `FAIL=3 mismatch=0`。
            exit_code: 该阶段的真实退出码（2 或 3）。

        返回：无。

        异常：无。

        副作用：写一次进度文件。
        """
        self.state["overall_status"] = OVERALL_FAILED
        self.state["exit_code"] = exit_code
        self.state["finished_at"] = now_utc_text()
        self.state["current_stage"] = None
        self.state["error"] = {
            "stage": stage_name,
            "code": code,
            "message": message,
        }
        self.flush()

    def amend(self, stage_name: str, status: str, message: str) -> None:
        """改一项已结案阶段的状态与说明并落盘（不改 `started_at`/`elapsed_sec`）。

        功能：
            供「全轮校验」在阶段 8 之后补算两项时有处更新结论——那时该阶段已由
            `end()` 收成过 `OK`，再调 `end()` 会把 `finished_at`/`elapsed_sec` 重算一遍，
            记录下来的耗时就变成「含报告阶段」的假值。本方法只改状态与文案。

        参数：
            stage_name: 阶段名。
            status: 新的状态（`OK` / `FAIL` / `SKIP`）。
            message: 新的说明。

        返回：无。

        异常：
            `ValueError`: 阶段名未知，或状态不是 `OK`/`FAIL`/`SKIP`。

        副作用：写一次进度文件。
        """
        if status not in (STATUS_OK, STATUS_FAIL, STATUS_SKIP):
            raise ValueError(f"amend() 只接受 OK/FAIL/SKIP，收到 {status!r}")
        stage = self._stage(stage_name)
        stage["status"] = status
        stage["message"] = message
        self.flush()

    def stage(self, stage_name: str) -> dict[str, Any]:
        """按名字取一项阶段记录的引用（只读用途）。

        功能：
            供调用方查该阶段当前状态，例如判「某阶段是否已 OK」。

        参数：
            stage_name: 阶段名。

        返回：该阶段的字典（与内部同一对象，改它会直接影响落盘内容）。

        异常：
            `ValueError`: 阶段名不在八个之内。

        副作用：无。
        """
        return self._stage(stage_name)

    def _stage(self, stage_name: str) -> dict[str, Any]:
        """内部查找：按下标取阶段字典，避免逐项比对名字。

        参数：
            stage_name: 阶段名。

        返回：该阶段字典。

        异常：
        `ValueError`: 阶段名不在八个之内。

        副作用：无。
        """
        if stage_name not in STAGE_NAMES:
            raise ValueError(f"未知阶段名 {stage_name!r}，只允许 {STAGE_NAMES}")
        return self.state["stages"][STAGE_NAMES.index(stage_name)]

    @staticmethod
    def _elapsed(started_at: Any) -> float | None:
        """由阶段开始时刻算耗时（秒，1 位小数）。

        功能：
            契约要求 `elapsed_sec` 是 1 位小数的浮点。开始时刻缺失时返回 `None`
            而不是 0——没跑过的阶段编一个 0 秒耗时等于谎报。

        参数：
            started_at: 该阶段的 `started_at` 文本；可能为 `None`。

        返回：
            耗时秒数（`round(x, 1)`），或 `None`。

        异常：无（解析失败按 `None` 处理，不抛——进度文件不该因时间戳格式坏而写不成）。

        副作用：无。
        """
        if not isinstance(started_at, str) or not started_at:
            return None
        try:
            began = datetime.strptime(started_at, config.DATETIME_FORMAT_UTC)
        except ValueError:
            return None
        delta = datetime.now(UTC).replace(tzinfo=None) - began
        return round(delta.total_seconds(), 1)


__all__ = [
    "OVERALL_FAILED",
    "OVERALL_RUNNING",
    "OVERALL_SUCCESS",
    "PROGRESS_FILE_NAME",
    "STAGE_CHECK",
    "STAGE_COLLECT",
    "STAGE_GATES",
    "STAGE_HUBBUILD",
    "STAGE_INGEST_HUB",
    "STAGE_MAIL",
    "STAGE_NAMES",
    "STAGE_REPORT",
    "STAGE_SCREEN",
    "STAGE_TRADERS",
    "STATUS_FAIL",
    "STATUS_OK",
    "STATUS_PENDING",
    "STATUS_RUNNING",
    "STATUS_SKIP",
    "VALID_STATUSES",
    "RunProgress",
    "blank_stage",
    "now_utc_text",
]

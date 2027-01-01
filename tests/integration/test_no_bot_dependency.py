"""W7 脱离只读区验收测试：九键全 `program` 下运行期不触碰 `D:\\AI文档\\BOT`。

功能：
    用「毒化探针」把只读区的每一次 `stat`/`lstat`/`open`/`listdir`/`scandir`
    变成 `PermissionError` 并记账，然后在全 `program` 的沙箱里跑真实代码路径：
    报告层的数据元信息与附件清单、UI 数据层元信息、K1 缺省源判定、universe 读取，
    以及 `run` 八阶段的编排骨架。任何一次触碰都会让用例失败并列出被碰的路径。

纪律：
    全部在 `data/tmp/test_no_bot_dependency/<uuid12>` 沙箱 + `monkeypatch` 改
    `config` 路径常量；不写真实 `data/outputs/`、`data/collect/`，也不读真实只读区
    （`BOT_ROOT` 一律改指沙箱内的假只读区）。沙箱由本用例自建自删。

依据：`docs/开发/派工队列_20261223_脱离BOT依赖_W5-W7.md` W7 验收三条。
"""

from __future__ import annotations

import argparse
import ast
import builtins
import json
import os
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest

from stockgroup import config
from stockgroup.cli import k1, k1_ingest, report_run
from stockgroup.data import contracts, fetch
from stockgroup.pipeline import runner
from stockgroup.pipeline.progress import (
    STAGE_CHECK,
    STAGE_COLLECT,
    STAGE_GATES,
    STAGE_HUBBUILD,
    STAGE_INGEST_HUB,
    STAGE_REPORT,
    STAGE_SCREEN,
    STAGE_TRADERS,
)
from stockgroup.ui import sources as ui_sources

# 项目根：定位沙箱与待扫描源码目录
PROJECT_ROOT = Path(__file__).resolve().parents[2]
# 沙箱根：仓库内 data/tmp 下，不用系统临时目录（本机系统临时目录被 ACL 拦过）
SANDBOX_ROOT = PROJECT_ROOT / "data" / "tmp" / "test_no_bot_dependency"
# 跑批日：与种子夹具同一天，全部内容虚构，不依赖真实行情
AS_OF = date(2026, 12, 4)
AS_OF_COMPACT = "20261204"

# 只读区路径字面量只允许出现在这一个模块里（唯一事实源）
BOT_LITERAL_OWNER = "stockgroup/config.py"

# 允许引用只读区派生常量的模块（逐条归类见回执 W7 第二节）：
#   config.py        常量定义本身
#   commands.py      只读守卫 _reject_readonly_out + legacy 分支 _collect_legacy/_source_root
#   csvio.py         legacy 源目录 dataset_dir()，program 下由 _source_root 临时改写
#   port_impl.py / fetch.py / gates.py / wind.py / right.py   文档串
#   legacy_screen.py screen=legacy 分支
#   trader_run.py    trader=legacy 的旧产物路径模板
#   hubbuild/build.py                只读守卫
#   hubbuild/sources/moneyflow_a.py  回放缓存：仅 hub=legacy 才追加只读镜像为次候选
#   k1_source.py / k1.py / k1_ingest.py / parser.py / report_run.py  开关裁决与文案
BOT_CONSTANT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "stockgroup/config.py",
        "stockgroup/cli/commands.py",
        "stockgroup/cli/k1.py",
        "stockgroup/cli/k1_ingest.py",
        "stockgroup/cli/k1_source.py",
        "stockgroup/cli/legacy_screen.py",
        "stockgroup/cli/parser.py",
        "stockgroup/cli/report_run.py",
        "stockgroup/cli/trader_run.py",
        "stockgroup/data/csvio.py",
        "stockgroup/data/fetch.py",
        "stockgroup/data/hubbuild/build.py",
        "stockgroup/data/hubbuild/sources/moneyflow_a.py",
        "stockgroup/data/port_impl.py",
        "stockgroup/data/wind.py",
        "stockgroup/pipeline/gates.py",
        "stockgroup/traders/right.py",
    }
)


class BotProbe:
    """只读区访问探针：记账并把命中变成异常。

    功能：
        包装 `os.stat` / `os.lstat` / `os.open` / `os.listdir` / `os.scandir` /
        `builtins.open` / `Path.stat`，凡目标路径落在只读区根之下就记一条并抛
        `PermissionError`。`Path.is_file()`、`Path.read_text()`、`read_bytes()`
        最终都落到被包装的这几个函数上，所以不必逐个再包。
        用抛异常而不是只记账：命中即为缺陷，提前把调用栈打出来更省排查时间。

    参数：
        root: 只读区根目录（沙箱里的假 BOT 根）。

    返回：无。

    异常：无（构造时）。

    副作用：启用期间替换进程内的文件系统函数，退出时逐个还原。
    """

    def __init__(self, root: Path) -> None:
        """记录只读区根并准备记账容器。

        功能：把根规范成与比较侧同口径的字符串，避免大小写或短名造成漏判。
        参数：root: 只读区根目录。
        返回：无。
        异常：无。
        副作用：无。
        """
        # 只读区根的规范化文本（比较时两侧必须同口径）
        self.root_text = os.path.normcase(os.path.abspath(str(root)))
        # 命中记录（规范化后的绝对路径）
        self.touched: list[str] = []
        # 被包装项的三元组（模块/类, 属性名, 原函数），供反向还原
        self._originals: list[tuple[Any, str, Any]] = []

    def _hit(self, target: Any) -> None:
        """判定并记账一个目标路径。

        功能：目标在只读区内则记一条并抛 `PermissionError`；否则直接返回。
        参数：target: 任意 `os.PathLike`，或文件描述符（整数直接放过）。
        返回：无。
        异常：`PermissionError`: 命中只读区。
        副作用：向 `self.touched` 追加一条。
        """
        if isinstance(target, int):
            return
        try:
            text = os.path.normcase(os.path.abspath(os.fspath(target)))
        except TypeError:
            return
        if text == self.root_text or text.startswith(self.root_text + os.sep):
            self.touched.append(text)
            raise PermissionError(f"W7：运行期访问了只读区 {text}")

    def _wrap(self, module: Any, name: str) -> None:
        """包装模块属性 `name`，调用前先过探针。

        功能：按 `*args, **kwargs` 原样透传；首个位置参数交给 `_hit`。
        参数：module: 承载函数名的模块或类；name: 函数名。
        返回：无。
        异常：无（仅在被包装函数调用时由 `_hit` 抛出）。
        副作用：替换 `module.name` 并把原函数记进 `_originals`。
        """
        original = getattr(module, name)
        self._originals.append((module, name, original))

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            """透传调用，先过探针。"""
            if args:
                self._hit(args[0])
            return original(*args, **kwargs)

        setattr(module, name, wrapper)

    def __enter__(self) -> Self:
        """启用探针。

        功能：逐个包装六处文件系统入口与 `Path.stat`。
        返回：自身。
        异常：无。
        副作用：见 `_wrap`。
        """
        for name in ("stat", "lstat", "open", "listdir", "scandir"):
            self._wrap(os, name)
        self._wrap(builtins, "open")
        self._wrap(Path, "stat")
        return self

    def __exit__(self, *_exc: object) -> None:
        """还原所有被包装的函数。

        功能：按记录逐个写回原对象，异常照旧向外抛（本方法不吞异常）。
        返回：无。
        异常：无。
        副作用：还原进程内文件系统函数。
        """
        for module, name, original in reversed(self._originals):
            setattr(module, name, original)
        self._originals.clear()


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """建全隔离的目录与 `config` 路径补丁。

    功能：
        把会落盘/会读取的目录与开关文件全部改到沙箱下；只读区根指向沙箱内的
        `bot` 假目录，确保探针判的是假只读区、不碰真实 `D:\\AI文档\\BOT`。
        沙箱用 `data/tmp/test_no_bot_dependency/<uuid12>`，退出只删自建子目录。

    参数：
        monkeypatch: pytest 补丁器。

    返回：含各路径的命名空间。

    异常：无。

    副作用：建目录、改 `config` 常量、退出时删自建子目录。
    """
    root = SANDBOX_ROOT / uuid.uuid4().hex[:12]
    paths = SimpleNamespace(
        root=root,
        outputs=root / "outputs",
        collect=root / "collect",
        hub=root / "data_hub",
        built_hub=root / "hub",
        trade=root / "trade_data",
        bot=root / "bot",
        bot_group=root / "bot" / "groups" / "股票投资组",
        tmp=root / "tmp",
        switches=root / "switches.json",
        db=root / "stockgroup.db",
    )
    for directory in (
        paths.outputs,
        paths.collect,
        paths.hub,
        paths.built_hub,
        paths.trade,
        paths.bot,
        paths.tmp,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    # K 线三级子目录是源目录的固定结构，两个源都建齐
    for base in (paths.collect, paths.trade):
        for kind in ("daily", "etf", "index"):
            (base / kind).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "OUTPUTS_DIR", paths.outputs)
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", paths.collect)
    monkeypatch.setattr(config, "DATA_HUB_DIR", paths.hub)
    monkeypatch.setattr(config, "DATA_HUB_BUILT_DIR", paths.built_hub)
    monkeypatch.setattr(config, "TRADE_DATA_DIR", paths.trade)
    monkeypatch.setattr(config, "BOT_ROOT", paths.bot)
    monkeypatch.setattr(config, "BOT_READONLY_ROOT", paths.bot_group)
    monkeypatch.setattr(config, "TMP_DIR", paths.tmp)
    monkeypatch.setattr(config, "SWITCHES_FILE", paths.switches)
    monkeypatch.setattr(config, "DB_PATH", paths.db)
    _write_switches(paths)
    try:
        yield paths
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _write_switches(paths: SimpleNamespace, **overrides: str) -> None:
    """把 `switches.json` 写进沙箱，九键缺省全 `program`。

    功能：`default` 与九键一律 `program`，`overrides` 逐键覆盖（用于 legacy 对照）。
    参数：paths: 沙箱路径；overrides: 键名到 `program`/`legacy`。
    返回：无。
    异常：无。
    副作用：写一个 JSON 文件。
    """
    modules = {name: "program" for name in config.SWITCH_MODULES}
    modules.update(overrides)
    paths.switches.write_text(
        json.dumps({"default": "program", "modules": modules}, ensure_ascii=False),
        encoding="utf-8",
        newline="\n",
    )


def _write_meta(paths: SimpleNamespace, *, last_day: str, stocks: int) -> None:
    """在采集目录写一份 `meta.json`。

    功能：造 `trade_data_root()` 在 program 下要读的那份元信息。
    参数：paths: 沙箱；last_day: 最新日文本；stocks: 只数。
    返回：无。
    异常：无。
    副作用：写一个 JSON 文件。
    """
    payload = {"last_day": last_day, "stocks": stocks, "fail": 0}
    (paths.collect / "meta.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8", newline="\n"
    )


def _plant_bot_files(paths: SimpleNamespace) -> None:
    """在假只读区里摆好三份交易员复盘稿。

    功能：若某条路径真去读只读区，就一定会命中这些文件并被探针记下；
        同时作为 legacy 对照的「应当被读到」的靶子。
    参数：paths: 沙箱。
    返回：无。
    异常：无。
    副作用：建三个目录与三个文件。
    """
    for directory, file_name in (
        ("右侧长期持有", f"右侧长期持有_复盘与挂单_{AS_OF_COMPACT}.md"),
        ("左侧长期持有", f"左侧长期持有_复盘_{AS_OF_COMPACT}.md"),
        ("右侧交易员", f"右侧交易员_复盘与挂单_{AS_OF_COMPACT}.md"),
    ):
        target_dir = paths.bot_group / directory / "output"
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / file_name).write_text(
            "假复盘稿\n", encoding="utf-8", newline="\n"
        )


def test_read_paths_do_not_touch_bot_in_program(sandbox: SimpleNamespace) -> None:
    """program 下报告层/UI/K1/universe 的读取路径一次都不碰只读区。

    功能：
        只读区里摆好三份复盘稿（若被读就会命中），随后在九键全 `program` 下依次
        调用：报告的数据元信息、附件清单、UI 数据层元信息、K1 缺省源判定、
        universe 读取。全部跑完断言探针零命中，且各项取值来自本仓沙箱。

    参数：sandbox: 沙箱。

    返回：无。

    异常：探针命中的 `PermissionError` 会让用例失败。

    副作用：只读沙箱内文件。
    """
    _plant_bot_files(sandbox)
    _write_meta(sandbox, last_day="2026-12-03", stocks=4606)
    (sandbox.collect / "universe.csv").write_text(
        "code,name,market,board,st\n600519,贵州茅台,sh,沪主板,0\n",
        encoding="utf-8",
        newline="\n",
    )
    detail = sandbox.outputs / AS_OF_COMPACT / f"全量明细_{AS_OF_COMPACT}.csv"
    detail.parent.mkdir(parents=True, exist_ok=True)
    detail.write_text("code\n600519\n", encoding="utf-8", newline="\n")
    screen = sandbox.outputs / AS_OF_COMPACT / f"screen_{AS_OF_COMPACT}.json"
    screen.write_text("{}\n", encoding="utf-8", newline="\n")

    with BotProbe(sandbox.bot) as probe:
        meta = report_run._data_meta(AS_OF_COMPACT)
        attachments = report_run._attachments(screen, detail, AS_OF_COMPACT)
        ui_meta = ui_sources.read_trade_data_meta()
        src_default = k1._src_path(argparse.Namespace(src=None))
        is_default = k1_ingest.source_is_default(config.trade_data_root())
        universe = fetch.load_universe()

    assert probe.touched == [], f"program 下仍访问只读区：{probe.touched}"
    assert meta.last_day == "2026-12-03"
    assert meta.stocks == 4606
    # trader=program 只收两个前置件，不去只读区凑三份复盘稿
    assert [item.name for item in attachments] == ["全量明细", "筛选摘要"]
    assert ui_meta["ok"] is True
    assert ui_meta["meta"] == {"last_day": "2026-12-03", "stocks": 4606, "fail": 0}
    assert src_default == sandbox.collect
    assert is_default is True
    assert [row.code for row in universe] == ["600519"]


def test_moneyflow_replay_secondary_dir_only_under_legacy(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wind 缺失期口径（2026-12-31 裁定 #2）：回放已退役，program 与 legacy 都不读只读区。

    功能：
        旧用例验证的是「hub=program 零命中、hub=legacy 回落到只读镜像」。现行口径
        「不调东财 fflow、不回放 moneyflow 缓存」下模块已删 `_replay_dirs` /
        `_replay_candidates`，两种 hub 开关下都既不碰只读区、也不存在回放入口。
        在假只读镜像里放一份 `moneyflow_20261201.csv`、把 `config.DATA_HUB_DIR`
        指到假只读区下，分别切 program / legacy 跑 `load_moneyflow`，断言探针零
        命中、六列留空、缺口写明不回放缓存。

    参数：
        sandbox: 沙箱夹具。
        monkeypatch: pytest 补丁器（替掉两次网络调用）。

    返回：无。

    异常：无。

    副作用：写沙箱内一份 CSV、改 `config.DATA_HUB_DIR`、临时替换网络函数。
    """
    from stockgroup.data.hubbuild import sources

    moneyflow_mod = sources.moneyflow_a
    # 假只读镜像里的资金流目录（DATA_HUB_DIR 稍后也指到这里）
    replay_dir = sandbox.bot_group / "data_hub" / moneyflow_mod.MONEYFLOW_SUBDIR
    replay_dir.mkdir(parents=True, exist_ok=True)
    replay_file = replay_dir / f"{moneyflow_mod.MONEYFLOW_PREFIX}_20261201.csv"
    replay_file.write_text(
        "code,main_net_20d,main_net_60d,days_20d,days_60d,flow_last_date\n"
        "600519,123.45,678.90,12,48,20261201\n",
        encoding="utf-8",
        newline="\n",
    )
    monkeypatch.setattr(config, "DATA_HUB_DIR", sandbox.bot_group / "data_hub")
    monkeypatch.setattr(moneyflow_mod, "fetch_tx_rank", dict)
    monkeypatch.setattr(moneyflow_mod, "fetch_wind_flow", lambda codes: ({}, []))
    # universe + quotes_latest 夹具：load_moneyflow 第一步要读这两份
    (sandbox.collect / "universe.csv").write_text(
        "code,name,market,board,st\n600519,贵州茅台,sh,沪主板,0\n",
        encoding="utf-8",
        newline="\n",
    )
    (sandbox.collect / "quotes_latest.csv").write_text(
        ",".join(contracts.QUOTES_LATEST_COLUMNS)
        + "\n600519,贵州茅台,1600,1600,1600,1600,1600,100,0\n",
        encoding="utf-8",
        newline="\n",
    )
    # 回放入口函数已随缺失期口径删除
    assert not hasattr(moneyflow_mod, "_replay_dirs")
    assert not hasattr(moneyflow_mod, "_replay_candidates")
    for hub in ("program", "legacy"):
        _write_switches(sandbox, hub=hub)
        with BotProbe(sandbox.bot) as probe:
            rows, checks, gaps = moneyflow_mod.load_moneyflow(
                sandbox.collect, AS_OF, sandbox.built_hub
            )
        assert probe.touched == [], f"hub={hub} 下仍扫描只读区：{probe.touched}"
        assert checks["fallback_used"] is False
        assert all(
            row[col] == "" for row in rows for col in moneyflow_mod.REPLAY_SIX_COLUMNS
        )
        assert any("不回放 moneyflow 缓存" in gap["error"] for gap in gaps), gaps


def test_legacy_control_reads_bot_so_probe_is_not_blind(
    sandbox: SimpleNamespace,
) -> None:
    """反向对照：trader=legacy 时探针必须能记到只读区那三份复盘稿。

    功能：
        同一条 `_attachments` 路径在 `trader=legacy` 下会去只读区取稿，此时探针
        必须命中并抛异常——证明上一条用例的「零命中」不是因为探针根本没生效。

    参数：sandbox: 沙箱。

    返回：无。

    异常：无（异常在本用例里被断言捕到）。

    副作用：只读沙箱内文件。
    """
    _plant_bot_files(sandbox)
    _write_switches(sandbox, trader="legacy")
    detail = sandbox.outputs / AS_OF_COMPACT / f"全量明细_{AS_OF_COMPACT}.csv"
    detail.parent.mkdir(parents=True, exist_ok=True)
    detail.write_text("code\n600519\n", encoding="utf-8", newline="\n")
    screen = sandbox.outputs / AS_OF_COMPACT / f"screen_{AS_OF_COMPACT}.json"
    screen.write_text("{}\n", encoding="utf-8", newline="\n")

    with (
        BotProbe(sandbox.bot) as probe,
        pytest.raises(PermissionError, match="只读区"),
    ):
        report_run._attachments(screen, detail, AS_OF_COMPACT)

    assert probe.touched, "探针没有记到只读区访问，反向对照失效"
    bot_text = os.path.normcase(os.path.abspath(str(sandbox.bot_group)))
    assert all(item.startswith(bot_text) for item in probe.touched)


def test_run_pipeline_program_wiring_does_not_touch_bot(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全 program 下 `run` 的取锁/进度/八阶段编排/收尾不碰只读区。

    功能：
        九个阶段函数换成记账替身（八阶段 + 阶段 8 后复核；各阶段内部行为已由
        `test_run_commit` 等用例覆盖），
        其余全部走 `runner.run_pipeline` 的真实代码：跑批日检查、取锁、进度文件、
        阶段顺序、skip flag、`--json` 收尾。断言阶段按序推进、退出码 0、探针零命中。

    参数：
        sandbox: 沙箱。
        monkeypatch: 阶段替身用的补丁器（退出自动还原）。

    返回：无。

    异常：无。

    副作用：在沙箱里写进度文件与 skip flag。
    """
    called: list[str] = []
    # 阶段函数名 → 进度文件里的阶段名
    stage_to_flag = {
        "_stage_collect": STAGE_COLLECT,
        "_stage_hubbuild": STAGE_HUBBUILD,
        "_stage_ingest_hub": STAGE_INGEST_HUB,
        "_stage_check": STAGE_CHECK,
        "_stage_screen": STAGE_SCREEN,
        "_stage_traders": STAGE_TRADERS,
        "_stage_gates": STAGE_GATES,
        "_stage_report": STAGE_REPORT,
        "_stage_gates_recheck": STAGE_GATES,
    }

    def make_stub(name: str, flag: str) -> Any:
        """造一个阶段替身，记账并写 OK 摘要。

        功能：按 `(progress, outcome, *rest)` 取参，写入 `outcome.messages[flag]`。
        参数：name: 阶段函数名；flag: 进度里的阶段名。
        返回：替身函数。
        异常：无。
        副作用：向 `called` 追加阶段名。
        """

        def stub(_progress: Any, outcome: Any, *_rest: Any, **_kwargs: Any) -> bool:
            """替身阶段：成功返回 True。"""
            called.append(name)
            outcome.messages[flag] = "OK（替身）"
            return True

        return stub

    for name, flag in stage_to_flag.items():
        monkeypatch.setattr(runner, name, make_stub(name, flag))

    args = argparse.Namespace(
        as_of=AS_OF,
        send_mail=False,
        force=False,
        db=str(sandbox.db),
        json_output=True,
    )
    with BotProbe(sandbox.bot) as probe:
        exit_code = runner.run_pipeline(args)

    assert probe.touched == [], f"run 编排访问了只读区：{probe.touched}"
    assert exit_code == 0
    assert called == [
        "_stage_collect",
        "_stage_hubbuild",
        "_stage_ingest_hub",
        "_stage_check",
        "_stage_screen",
        "_stage_traders",
        "_stage_gates",
        "_stage_report",
        "_stage_gates_recheck",
    ]


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """收集语法树里所有文档串常量节点的对象 id。

    功能：
        模块/函数/类的首个表达式若是常量，就是文档串；它们只是口径说明文字，
        不算「把只读区路径写进代码」，要在占位符扫描里排除。

    参数：
        tree: `ast.parse()` 的结果。

    返回：文档串常量节点的 id 集合。

    异常：无。

    副作用：无。
    """
    holders = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, holders):
            continue
        body = node.body
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            found.add(id(first.value))
    return found


def test_bot_path_literal_is_confined_to_config() -> None:
    """只读区路径字面量只在 `config.py` 里作为代码出现，引用者须在白名单内。

    功能：
        静态扫描 `stockgroup/**/*.py` 并解析成语法树：**文档串之外**的字符串常量
        里出现 `AI文档` 的文件必须只有 `config.py`（其余模块只是在注释/文档串里
        引用口径，不算路径依赖）；引用只读区派生常量（`BOT_ROOT`/`BOT_READONLY_ROOT`/
        `TRADE_DATA_DIR`/`DATA_HUB_DIR`）的文件必须全部落在 `BOT_CONSTANT_ALLOWLIST`
        内。新增的只读区依赖会让本用例失败并被点名。

    参数：无。

    返回：无。

    异常：无（断言失败由 pytest 报）。

    副作用：只读源码文件。
    """
    literal_files: set[str] = set()
    constant_files: set[str] = set()
    for path in sorted((PROJECT_ROOT / "stockgroup").rglob("*.py")):
        relative = path.relative_to(PROJECT_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        skip = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "AI文档" in node.value
                and id(node) not in skip
            ):
                literal_files.add(relative)
        for line in text.splitlines():
            if any(
                token in line
                for token in (
                    "BOT_ROOT",
                    "BOT_READONLY_ROOT",
                    "TRADE_DATA_DIR",
                    "DATA_HUB_DIR",
                )
            ):
                constant_files.add(relative)

    assert literal_files == {BOT_LITERAL_OWNER}, (
        f"只读区字面量外泄：{sorted(literal_files)}"
    )
    unexpected = sorted(constant_files - BOT_CONSTANT_ALLOWLIST)
    assert unexpected == [], f"新增了只读区常量引用：{unexpected}"

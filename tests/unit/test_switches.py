"""`switches` 子命令与 `config` 开关读入口的契约回归（W238）。

功能：
    把 `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 14
    （§14.1~§14.8）与 `docs/决策/ADR_20261210_模块开关G-03.md` §5.1/§5.2/§5.4
    逐条钉成断言，并覆盖命令 13 `ui` 子命令的注册与参数约束：

    ① 九行文本固定顺序、固定列值（列 3 为常量表，不随 switches.json 变化）；
    ② 九个模块的 `source_of` 与 `switch_report` 在 `legacy`/`program`
       两个取值各判一次（ADR §5.2「只测 program 不算测过」）；
    ③ 文件不存在 → 全 `program` + `default_missing`/末尾说明行（唯一降级路径）；
    ④ `default` 缺失 → 用 `program` 并标注，不报错；
    ⑤ 九模块外键名（`scren`）、取值非法（`Program`/`true`/`1`）、JSON 损坏
       → `ContractError`，命令退出码 2（文本与 `--json` 两态）；
    ⑥ `--set`/`--write` 等写参数被拒、退出码 1；
    ⑦ `ui` 只暴露 `--port`/`--quiet`，`--host`/`--bind` 被拒；内部转调
       `stockgroup.ui.server.main` 而非另写启动逻辑；端口占用退 2。

除一条只读校验仓库真实 `switches.json` 的用例外，其余用例都用 `monkeypatch`
把 `config.SWITCHES_FILE` 指向 pytest 的 `tmp_path` 下临时文件，不写仓库真实
`switches.json`，不写 `data/outputs` 或 `data/collect`。

依据：契约命令 14 §14.1~§14.8、附录 D.2/D.3；ADR §3.1/§3.2/§5.1~§5.4；
      `cli/parser.py`、`cli/commands.py`、`stockgroup/ui/server.py`。
副作用：在 `tmp_path` 下建临时 switches.json；子进程用例启动 127.0.0.1
        临时端口后立即关闭，不写库。
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from stockgroup import config
from stockgroup.cli import parser
from stockgroup.cli.switches import SWITCH_LABELS, render_text, run_switches
from stockgroup.errors import ContractError, UsageError

# 仓库根：本文件在 tests/unit/ 下，向上两级
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 项目解释器（3.12.14）。不能只用 sys.executable：裸 python 是 3.15.2，
# vendor 里的轮子是 cp312，版本不同会让行为漂移（团队规范明文规定）
PY_EXE: str = (
    "D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
)

# 九模块固定顺序（契约 §14.2：序 1 ingest 到序 9 run）
EXPECTED_ORDER: tuple[str, ...] = (
    "ingest",
    "collect",
    "hub",
    "gate",
    "screen",
    "trader",
    "ledger",
    "report",
    "run",
)

# 第三列常量表（契约 §14.4）
EXPECTED_KIND: dict[str, str] = {
    "ingest": "module",
    "collect": "module",
    "hub": "module",
    "gate": "module",
    "screen": "artifact",
    "trader": "artifact",
    "ledger": "module",
    "report": "module",
    "run": "module",
}


def _cli_env() -> dict[str, str]:
    """构造子进程环境变量。

    功能：复制当前环境并把 `PYTHONPATH` 设为仓库 vendor 目录，
        同时强制 `PYTHONIOENCODING=utf-8`，避免 GBK 控制台把中文行尾注释
        变成替换符导致解析断言失真。
    参数：无。
    返回：可直接传给 `subprocess.run(env=...)` 的字典。
    异常：无。
    副作用：无（只构造新字典，不改 os.environ）。
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "vendor")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_cli(*argv: str) -> subprocess.CompletedProcess[str]:
    """以项目解释器起子进程跑 `python -m stockgroup <argv>`。

    功能：真实复现进程退出码与 stdout/stderr 形态（退出码是进程属性，
        进程内调 `main()` 只能拿到返回值，拿不到「真的退了几」）。
    参数：
        argv: 传给 `python -m stockgroup` 的参数序列。
    返回：`CompletedProcess`，`text=True`、`encoding="utf-8"`。
    异常：无（超时由 subprocess.run 抛 TimeoutExpired）。
    副作用：起一个短命子进程，只读仓库文件。
    """
    return subprocess.run(
        [PY_EXE, "-m", "stockgroup", *argv],
        cwd=REPO_ROOT,
        env=_cli_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def _write_switches(path: Path, payload: object) -> Path:
    """把给定对象写成 JSON 到临时 switches.json。

    功能：给每个用例单独造配置，不碰仓库真实文件。
    参数：
        path: 目标文件路径（位于 tmp_path 下）。
        payload: 可 JSON 序列化的对象。
    返回：写入后的路径。
    异常：无（IO 失败由 write_text 抛出）。
    副作用：写 tmp_path 下文件。
    """
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _point_to(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """把 `config.SWITCHES_FILE` 临时改到测试路径。

    功能：让 `_load_switch_config`、`source_of` 与 `switch_report` 都读测试
        文件，不读仓库根真实 `switches.json`。
    参数：
        monkeypatch: pytest 补丁夹具。
        path: 测试用 switches.json 路径。
    返回：无。
    异常：无。
    副作用：用例结束自动恢复原值。
    """
    monkeypatch.setattr(config, "SWITCHES_FILE", path)


@pytest.fixture(autouse=True)
def _guard_real_switches_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """每条用例默认把开关文件指向 tmp_path 下不存在的路径。

    功能：除显式给出测试文件的用例外，所有命令都走「文件不存在 → 全 program」
        路径，不会误读仓库真实 `switches.json`；
        真实文件形态由 `test_real_switches_json_shape` 单独只读校验。
    参数：
        monkeypatch: pytest 补丁夹具。
        tmp_path: pytest 临时目录夹具。
    返回：无。
    异常：无。
    副作用：用例结束自动恢复 `config.SWITCHES_FILE`。
    """
    monkeypatch.setattr(config, "SWITCHES_FILE", tmp_path / "absent_switches.json")


class _Args(argparse.Namespace):
    """替身命令行参数对象：只带 `run_switches` 会读的 `json_output` 属性。"""

    def __init__(self, json_output: bool) -> None:
        super().__init__()
        self.json_output = json_output


def _report_dict() -> dict[str, Any]:
    """把 `config.switch_report()` 窄化成可下标字典。

    功能：
        生产侧返回类型是 `dict[str, object]`，逐键访问需先窄化；
        本函数只做类型收窄，不改任何取值逻辑。

    参数：无。

    返回：`switch_report()` 的同一份字典。

    异常：无（透传 switch_report 的异常）。

    副作用：无（复用同一次读取）。
    """
    return cast("dict[str, Any]", config.switch_report())


# ---------- 一、九行文本与列值 ----------


def test_switches_text_nine_lines_fixed_order_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """文本模式必须恰好九行，首行 ingest、末行 run，三列值全合法。

    功能：覆盖契约 §14.8 验收第 1~4 条（行数、首尾、列 2 取值集合、
        列 3 取值集合、退出码 0）；`default` 齐全时才是九行（缺省时
        末尾多一行说明，另见 `test_missing_file_falls_back_to_program_and_marks_missing`）。
    参数：
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(
        tmp_path / "switches.json", {"default": "legacy", "modules": {}}
    )
    _point_to(monkeypatch, switches_file)
    report = _report_dict()
    text = render_text(report)
    lines = text.splitlines()
    assert len(lines) == 9
    modules = [line.split()[0] for line in lines]
    assert tuple(modules) == EXPECTED_ORDER
    assert lines[0].startswith("ingest ")
    assert lines[-1].startswith("run ")
    col2 = {line.split()[1] for line in lines}
    col3 = {line.split()[2] for line in lines}
    assert col2 <= {"legacy", "program"}
    assert col3 <= {"module", "artifact", "dead-key"}
    # 列 3 是常量表，不随 default 变化
    for line in lines:
        parts = line.split()
        assert EXPECTED_KIND[parts[0]] == parts[2]
    assert lines[-1].endswith("# 序9 编排")


def test_switches_text_has_row_comments_for_each_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每行末尾必须有 `# 序N <中文名>` 展示注释。

    功能：覆盖契约 §14.2 列 4 与 §14.7（grep 只解析前三列，注释属展示）。
    参数：
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(
        tmp_path / "switches.json", {"default": "legacy", "modules": {}}
    )
    _point_to(monkeypatch, switches_file)
    lines = render_text(config.switch_report()).splitlines()
    for index, line in enumerate(lines, start=1):
        assert "# " in line
        assert SWITCH_LABELS[EXPECTED_ORDER[index - 1]] in line


def test_switches_json_shape_and_key_order() -> None:
    """`switch_report` 输出字段与键序必须逐字符合契约 §14.3。

    功能：三字段齐全、九键顺序同文本、每项只有 `source`/`kind`、
        `switches_file` 恒为 `switches.json`。
    参数：无。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：无。
    """
    report = _report_dict()
    payload = json.dumps(report, ensure_ascii=False)
    parsed: dict[str, Any] = json.loads(payload)
    assert set(parsed) == {"switches", "default_missing", "switches_file"}
    assert list(parsed["switches"]) == list(EXPECTED_ORDER)
    assert parsed["switches_file"] == "switches.json"
    assert parsed["default_missing"] is True  # 夹具让文件不存在
    for name, item in parsed["switches"].items():
        assert set(item) == {"source", "kind"}
        assert item["kind"] == EXPECTED_KIND[name]


# ---------- 二、每个开关两个取值各判一次（ADR §5.2） ----------


@pytest.mark.parametrize("module", EXPECTED_ORDER)
@pytest.mark.parametrize("value", ("legacy", "program"))
def test_source_of_both_values_per_module(
    module: str, value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """九个模块的 `source_of` 在两个取值下各判一次，证明不是写死字符串。

    功能：ADR §5.2「每个开关的两个取值各配一条测试，只测 program 不算测过」；
        本用例对每个模块分别造一份 `modules[module]=value` 的配置，
        断言 `source_of` 返回该值且 `switch_report` 的对应 source 同步变化、
        kind 不变。
    参数：
        module: 参数化的模块名。
        value: 参数化的开关取值。
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(
        tmp_path / "switches.json",
        {"default": "legacy", "modules": {module: value}},
    )
    _point_to(monkeypatch, switches_file)
    assert config.source_of(module) == value
    report = _report_dict()
    item = report["switches"][module]
    assert item == {"source": value, "kind": EXPECTED_KIND[module]}
    for other in EXPECTED_ORDER:
        assert report["switches"][other]["kind"] == EXPECTED_KIND[other]


@pytest.mark.parametrize(
    ("default_value", "expected"),
    (("program", "program"), ("legacy", "legacy")),
)
def test_source_of_uses_file_default_when_module_missing(
    default_value: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模块键缺失时取文件 `default`；两取值各判一次。

    功能：覆盖 ADR §3.2「文件不存在时取 default」与 `default` 两种取值。
    参数：
        default_value: 文件里的 default 取值。
        expected: 期望的生效来源。
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(
        tmp_path / "switches.json", {"default": default_value, "modules": {}}
    )
    _point_to(monkeypatch, switches_file)
    assert config.source_of("gate") == expected
    report = _report_dict()
    assert report["default_missing"] is False
    assert {item["source"] for item in report["switches"].values()} == {expected}


# ---------- 三、缺省路径与标注（契约 §14.5） ----------


def test_missing_file_falls_back_to_program_and_marks_missing() -> None:
    """文件不存在 → 全 program + default_missing=true + 文本末尾说明行。

    功能：覆盖契约 §14.5 第 4 行「唯一允许的缺省路径」与 §14.6 退 0。
    参数：无（autouse 夹具已让文件不存在）。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：只读不存在的路径。
    """
    report = _report_dict()
    assert report["default_missing"] is True
    assert {item["source"] for item in report["switches"].values()} == {"program"}
    text = render_text(report)
    assert text.splitlines()[-1].startswith("# default 缺省")


def test_missing_default_key_falls_back_to_program_and_marks_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`default` 缺失 → 用 program 兜底且必须标注，不报错。

    功能：覆盖契约 §14.5 第 3 行与 ADR §5.4。
    参数：
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(
        tmp_path / "switches.json", {"modules": {"gate": "legacy"}}
    )
    _point_to(monkeypatch, switches_file)
    report = _report_dict()
    assert report["default_missing"] is True
    assert report["switches"]["gate"]["source"] == "legacy"
    assert report["switches"]["ingest"]["source"] == "program"


# ---------- 四、配置非法（契约 §14.5 / §14.6 退 2） ----------


@pytest.mark.parametrize(
    "payload",
    (
        {"modules": {"scren": "legacy"}},  # 键名拼错（契约 §14.8 第 6 条样例）
        {"modules": {"gate": "Program"}},  # 大小写敏感
        {"modules": {"gate": "true"}},  # 非枚举值
        {"modules": {"gate": 1}},  # 数字不是字符串
        {"default": "Program", "modules": {}},  # default 也须合法
        ["not", "an", "object"],  # 顶层不是对象
        {"modules": ["gate"]},  # modules 不是对象
    ),
)
def test_invalid_config_raises_contract_error(
    payload: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """坏配置在 `source_of` 与 `switch_report` 两处都必须抛 ContractError。

    功能：覆盖契约 §14.5 第 1、2 行「不许静默忽略/降级」。
    参数：
        payload: 参数化的坏配置内容。
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(tmp_path / "switches.json", payload)
    _point_to(monkeypatch, switches_file)
    with pytest.raises(ContractError):
        config.source_of("gate")
    with pytest.raises(ContractError):
        config.switch_report()


def test_broken_json_raises_contract_error_not_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JSON 损坏必须抛 ContractError，不许当「文件不存在」降级。

    功能：覆盖契约 §14.5 第 5 行末。
    参数：
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下损坏的 switches.json。
    """
    switches_file = tmp_path / "switches.json"
    switches_file.write_text('{"modules": ', encoding="utf-8")
    _point_to(monkeypatch, switches_file)
    with pytest.raises(ContractError):
        config.switch_report()


def test_source_of_unknown_module_name_raises() -> None:
    """`source_of('ingets')` 这类拼错模块名必须直接抛 ContractError。

    功能：覆盖 ADR §3.2「键名不在九模块清单直接抛 ContractError」。
    参数：无。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：无（在查文件前就抛）。
    """
    with pytest.raises(ContractError):
        config.source_of("ingets")


# ---------- 五、命令参数与退出码（契约 §14.1 / §14.6） ----------


def test_switches_accepts_only_json_option() -> None:
    """解析器层面：`switches` 只认 `--json`，其它写参数一律拒。

    功能：覆盖契约 §14.1「只接受这一个参数」与 §14.6 退 1。
    参数：无。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：无（只解析不执行）。
    """
    parsed = parser.build_parser().parse_args(["switches"])
    assert parsed.json_output is False
    assert parsed.handler is not None
    parsed_json = parser.build_parser().parse_args(["switches", "--json"])
    assert parsed_json.json_output is True
    for bad_argv in (
        ["switches", "--set", "gate", "legacy"],
        ["switches", "--write", "gate=legacy"],
        ["switches", "--module", "gate"],
        ["switches", "--force"],
    ):
        with pytest.raises(UsageError):
            parser.build_parser().parse_args(bad_argv)


def test_switches_cli_exit_codes_subprocess() -> None:
    """子进程真跑：正常退 0，`--set` 退 1。

    功能：覆盖契约 §14.8 验收第 4、5 条；坏配置退 2 在进程内由
        `test_switches_bad_config_returns_exit_2` 覆盖（子进程无法继承
        monkeypatch，不能改仓库真实 switches.json）。
    参数：无。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：起短命子进程（只读仓库真实 switches.json）。
    """
    normal = _run_cli("switches")
    assert normal.returncode == 0
    lines = normal.stdout.splitlines()
    assert len(lines) == 9
    assert lines[0].startswith("ingest ")
    assert lines[-1].startswith("run ")

    bad_arg = _run_cli("switches", "--set", "gate", "legacy")
    assert bad_arg.returncode == 1


def test_switches_bad_config_returns_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """坏配置在 `run_switches` 下退 2（文本与 `--json` 两态）。

    功能：覆盖契约 §14.8 第 6 条（`{"modules": {"scren": "legacy"}}`
        → ContractError + 退出码 2）。
    参数：
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(
        tmp_path / "switches.json", {"modules": {"scren": "legacy"}}
    )
    _point_to(monkeypatch, switches_file)
    assert run_switches(_Args(False)) == 2
    assert run_switches(_Args(True)) == 2


def test_switches_contract_error_json_four_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """坏配置在 `--json` 下必须打四字段失败 JSON 且 exit_code=2。

    功能：覆盖契约附录 D.2 失败 JSON 与 §14.6 退 2 的对应关系。
    参数：
        tmp_path: pytest 临时目录夹具。
        monkeypatch: pytest 补丁夹具。
        capsys: pytest 输出捕获夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：写 tmp_path 下 switches.json。
    """
    switches_file = _write_switches(
        tmp_path / "switches.json", {"modules": {"ingest": "true"}}
    )
    _point_to(monkeypatch, switches_file)
    assert run_switches(_Args(True)) == 2
    out = capsys.readouterr().out.strip()
    payload = json.loads(out)
    assert set(payload) == {"ok", "code", "message", "exit_code"}
    assert payload["ok"] is False
    assert payload["code"] == "gate_failure"
    assert payload["exit_code"] == 2


# ---------- 六、真实 switches.json 的形态（只读） ----------


def test_real_switches_json_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """仓库根真实 `switches.json` 必须九模块齐全、取值合法、无自造键。

    功能：覆盖 W230（W5 脱离 BOT）拍板后的真实取值：default=legacy，
        ingest/collect/gate/screen/trader/ledger/report/run 恒为 program；
        `hub` 只允许 program 或 legacy，且必须与 `config.source_of("hub")`
        读到的一致（访问器与文件不许分叉）。仓库现值是 program：W1~W9 已把
        派生层全部改由程序自产（`build-hub` 落到 `data/hub`），`data/hub/20261223`
        已全量产出，W10 由开发经理把 `hub` 一并切到 program（提交 81fc582）——
        引擎与数据都已就绪，再留 legacy 只会让运行期继续读只读区。

        `hub` 为何不字面钉死 program：W10 验收要求「hub=program」与
        「临时切回 hub=legacy」两种状态下全量都绿，而本用例断言的是仓库里
        那份真实文件；字面钉死任一取值，另一种状态必红。故改钉不变量
        （值域 ∈ {legacy, program} 且访问器与文件一致），取值现状写进注释。
    参数：`monkeypatch`：把 `config.SWITCHES_FILE` 指回仓库真实文件（本文件有
        autouse 夹具默认把它指向不存在的 tmp 路径，不指回来访问器读不到真实值）。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：只读项目根 switches.json。
    """
    path = REPO_ROOT / "switches.json"
    assert path.is_file()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert set(payload) == {"default", "modules"}
    assert payload["default"] == "legacy"
    modules = payload["modules"]
    assert list(modules) == list(EXPECTED_ORDER)
    assert {name: value for name, value in modules.items() if name != "hub"} == {
        "ingest": "program",
        "collect": "program",
        "gate": "program",
        "screen": "program",
        "trader": "program",
        "ledger": "program",
        "report": "program",
        "run": "program",
    }
    assert modules["hub"] in {"legacy", "program"}
    monkeypatch.setattr(config, "SWITCHES_FILE", path)
    assert config.source_of("hub") == modules["hub"]


# ---------- 七、`ui` 子命令（契约命令 13 §13.1） ----------


def test_ui_subcommand_registered_with_only_port_and_quiet() -> None:
    """`ui` 子命令只暴露 `--port` 与 `--quiet`。

    功能：覆盖契约 §13.1 硬性设计约束（宪章第五条：只绑 127.0.0.1）；
        检查 `build_parser()` 的 `ui` 子命令选项名只有 `--port`/`--quiet`。
    参数：无。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：无（只检查解析器选项表）。
    """
    top = parser.build_parser()
    subparsers_action = next(
        action for action in top._actions if action.dest == "command"
    )  # type: ignore[attr-defined]
    ui_choice = cast("Any", subparsers_action).choices["ui"]
    option_strings = {
        option
        for action in ui_choice._actions  # type: ignore[attr-defined]
        for option in action.option_strings
        if option not in ("-h", "--help")
    }
    assert option_strings == {"--port", "--quiet"}
    parsed = top.parse_args(["ui", "--port", "0", "--quiet"])
    assert parsed.port == 0
    assert parsed.quiet is True
    assert parsed.handler is not None


def test_ui_rejects_host_and_bind_options() -> None:
    """`ui --host 0.0.0.0` / `--bind` / `--allow-remote` 必须被拒。

    功能：覆盖契约 §13.1「不许加 --host/--bind/--allow-remote」。
    参数：无。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：无（解析期即失败）。
    """
    for argv in (
        ["ui", "--host", "0.0.0.0"],
        ["ui", "--bind", "0.0.0.0"],
        ["ui", "--allow-remote"],
    ):
        with pytest.raises(UsageError):
            parser.build_parser().parse_args(argv)


def test_ui_calls_server_main_instead_of_own_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`cmd_ui` 必须转调 `stockgroup.ui.server.main`，不得另写启动逻辑。

    功能：覆盖契约 §13.1「内部转调 stockgroup.ui.server.main(port=..., quiet=...)
        不得另写一套启动逻辑」；用替身记录传参并返回 0。
    参数：
        monkeypatch: pytest 补丁夹具。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：无（替身不真起服务）。
    """
    import stockgroup.ui.server as ui_server
    from stockgroup.cli import commands

    calls: list[tuple[int, bool]] = []

    def _fake_main(port: int = 8765, quiet: bool = False) -> int:
        """替身：记录被子命令转调时的参数。"""
        calls.append((port, quiet))
        return 0

    monkeypatch.setattr(ui_server, "main", _fake_main)

    class _UiArgs:
        port = 0
        quiet = True

    assert commands.cmd_ui(_UiArgs()) == 0  # type: ignore[arg-type]
    assert calls == [(0, True)]


def test_ui_port_in_use_returns_exit_2() -> None:
    """端口被占用时 `ui` 必须以退出码 2 结束并输出可读原因。

    功能：覆盖契约 §13.2；先占住一个 127.0.0.1 端口，再起子进程
        `python -m stockgroup ui --port <占住端口> --quiet`，断言退出码 2。
    参数：无。
    返回：无。
    异常：断言失败即不符合契约。
    副作用：临时占用本机回环端口，用例结束即关闭。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        result = _run_cli("ui", "--port", str(port), "--quiet")
        assert result.returncode == 2
        assert "启动失败" in result.stderr or "启动失败" in result.stdout
    finally:
        sock.close()

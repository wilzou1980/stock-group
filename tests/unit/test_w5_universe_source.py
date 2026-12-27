"""W5 采集标的清单来源测试：universe 只认本仓 CSV，不再读 BOT。

覆盖四项行为：
1. 默认候选指向本仓 `data/collect/universe.csv` 与种子 `stockgroup/data/universe_seed.csv`，
   不含 `D:\\AI文档\\BOT` 下的 universe 路径；旧常量 `UNIVERSE_CANDIDATES` 已删除。
2. 自采 `COLLECT_OUT_DIR/universe.csv` 存在时优先于种子；不存在时回退种子（4,606 行）。
3. CSV 清洗逻辑（剔除科创/北交所、名称去空格、ST 判定、按 code 排序去重）仍生效且幂等。
4. 两个候选都不存在时抛 `DataMissingError`。

全部用例把 `config.COLLECT_OUT_DIR` 指到仓库内临时目录，不读真 `data/collect`、
不写真实产物；`tmp_path` 在本机沙箱 ACL 下可能不可写，沿用仓库内 `data/tmp/`。
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.data import fetch
from stockgroup.errors import DataMissingError

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HEADER = "code,name,market,board,st\n"
_SEED_ROWS = 4606


@pytest.fixture()
def tmp_collect(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """在仓库内建独立临时采集目录并指到 `config.COLLECT_OUT_DIR`，用完清掉。"""
    base = _REPO_ROOT / "data" / "tmp" / "w5_universe" / uuid.uuid4().hex[:12]
    base.mkdir(parents=True, exist_ok=False)
    monkeypatch.setattr(config, "COLLECT_OUT_DIR", base)
    try:
        yield base
    finally:
        for child in sorted(base.rglob("*"), reverse=True):
            if child.is_file():
                child.unlink()
            elif child.is_dir():
                child.rmdir()
        base.rmdir()


def test_candidates_are_repo_local_and_old_bot_constant_removed() -> None:
    """候选源只剩本仓两处，不再出现 BOT 的 universe 路径。"""
    assert not hasattr(fetch, "UNIVERSE_CANDIDATES"), "旧的 BOT 候选常量必须已删除"
    candidates = fetch.universe_candidates()
    assert len(candidates) == 2, f"应只有两个候选源，实得 {len(candidates)}"
    for path in candidates:
        text = str(path)
        assert "BOT" not in text, f"候选源不得指向 BOT：{text}"
        assert "universe.json" not in text, f"候选源不得再读 JSON：{text}"
    assert candidates[0] == config.COLLECT_OUT_DIR / "universe.csv", (
        "首选应为自采 universe.csv"
    )
    assert candidates[1] == fetch.UNIVERSE_SEED, "兜底应为仓库内种子"
    assert fetch.UNIVERSE_SEED.is_file(), "种子文件必须随仓库跟踪存在"
    source = inspect.getsource(fetch)
    assert "universe.json" not in source, "fetch.py 中不应再有 universe.json 引用"


def test_seed_has_contract_header_and_4606_clean_rows(tmp_collect: Path) -> None:
    """自采目录为空时回退种子，清洗后正好 4,606 行且格式合规。"""
    output = tmp_collect / "universe.csv"
    assert not output.exists(), "前置：临时采集目录不应有 universe.csv"
    rows = fetch.load_universe()
    assert len(rows) == _SEED_ROWS, f"种子清洗后应为 {_SEED_ROWS} 行，实得 {len(rows)}"
    first_line = fetch.UNIVERSE_SEED.read_text(encoding="utf-8").splitlines()[0]
    assert first_line == _HEADER.strip(), (
        f"种子表头应为 {_HEADER.strip()!r}，实得 {first_line!r}"
    )
    assert rows == sorted(rows, key=lambda row: row.code), "结果必须按 code 升序"
    assert len({row.code for row in rows}) == len(rows), "结果不得有重复 code"


def test_self_collected_universe_takes_priority(tmp_collect: Path) -> None:
    """自采 universe.csv 存在时优先于种子，不被种子内容覆盖。"""
    output = tmp_collect / "universe.csv"
    output.write_text(_HEADER + "600000,浦发银行,sh,沪主板,0\n", encoding="utf-8")
    rows = fetch.load_universe()
    assert [row.code for row in rows] == ["600000"], "应读自采的两行文件而非种子"


def test_cleaning_filters_and_recomputes_columns(tmp_collect: Path) -> None:
    """脏 CSV 经清洗后：剔除 688/920、去空格、重算 market/board/st、排序去重。"""
    body = (
        "300001,特锐德,sz,创业板,9\n"
        "688001,华兴源创,sh,科创板,9\n"
        "920001,北交测试,bj,北交所,0\n"
        "600000,浦发 银行,sz,创业板,0\n"
        "300001,特锐德,sz,创业板,0\n"
        "600001,ST 测试,sz,深主板,0\n"
    )
    (tmp_collect / "universe.csv").write_text(_HEADER + body, encoding="utf-8")
    rows = fetch.load_universe()
    by_code = {row.code: row for row in rows}
    assert [row.code for row in rows] == ["300001", "600000", "600001"], (
        "应按 code 排序去重"
    )
    assert "688001" not in by_code and "920001" not in by_code, "科创与北交所必须剔除"
    assert by_code["600000"].name == "浦发银行", "名称中的空格必须去掉"
    assert by_code["600000"].market == "sh" and by_code["600000"].board == "沪主板"
    assert by_code["600001"].st == 1, "名称含 ST 应记 st=1"
    assert by_code["300001"].st == 0, "非 ST 应记 st=0"


def test_missing_all_sources_raises_data_missing_error(
    tmp_collect: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """自采与种子都不存在时必须抛 DataMissingError。"""
    const = Path(fetch.UNIVERSE_SEED.parent) / "not_exist_seed.csv"
    monkeypatch.setattr(fetch, "UNIVERSE_SEED", const)
    with pytest.raises(DataMissingError):
        fetch.load_universe()

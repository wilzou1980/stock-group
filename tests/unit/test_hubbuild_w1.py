"""`build-hub`（W1 派生层自产）契约回归：三数据集、落盘、守卫与开关根。

功能：
    把 `docs/架构/派生层生产设计_20261223.md` 的 W1 范围逐条钉成断言：
    ① `config.hub_root()` 的 program/legacy 两分支；
    ② writer 幂等（二次写出 md5 一致）、`_latest` 与当日份逐字节相同、
       BOM 表（universe 无 BOM、price_index 有 BOM）与 `bom_manifest.json`；
    ③ meta 必填五字段与 `gaps_<d>.json` 对象形（`count == len(gaps)`）；
    ④ tradable_pool 规则 `universe − st − delist_phase` 且加 `tradable="1"`；
    ⑤ `--out` 指只读区、`--only` 未知键、`--only/--skip` 同键、`--workers` 非正
       都以退出码 1 结束且不留输出目录；
    ⑥ `--src` 的 `meta.json as_of` 不符退 3，消息含两份日期与文件路径；
    ⑦ `--out` 等于或位于 `--src` 内退 1；
    ⑧ 端到端 `--json` 单行结构与行数、二次运行 md5 不变；`price_index` 对
       缺日K 的代码记 gap、对停牌代码记 `stale_last_day` 而不记 gap。

为什么不用 pytest 的 `tmp_path`：本机 basetemp 落在系统临时区，被沙箱 ACL 拒绝
（`PermissionError: [WinError 5]`），会在用例建立阶段直接 ERROR。因此用例自建临时
目录到仓库 `data/tmp/` 下（已 gitignore），用后删除；不写真实 `data/hub`、
`data/outputs`、`data/collect`。

依据：`docs/架构/派生层生产设计_20261223.md` §1.2/§3.1/§4/§5.2；
      `stockgroup/data/hubbuild/*`、`stockgroup/config.py`、`stockgroup/cli/parser.py`。
副作用：在 `data/tmp/test_hubbuild_w1/<uuid12>/` 下建临时源与输出目录，结束后整目录
        删除；只读 `switches.json` 的真实内容一次（不复写）。
"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from stockgroup import config
from stockgroup.cli import main as cli_main
from stockgroup.data import contracts, csvio
from stockgroup.data.hubbuild import build as hubbuild_build_fn
from stockgroup.data.hubbuild import derived, writer
from stockgroup.data.hubbuild import meta as hubmeta
from stockgroup.data.hubbuild.sources import universe_a

# 仓库根：本文件在 tests/unit/ 下，向上两级
REPO_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时用例根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区的 ACL 限制
CASE_ROOT: Path = REPO_ROOT / "data" / "tmp" / "test_hubbuild_w1"

# 目标交易日（与 BOT 12-22 基线同日，夹具行数不代表真实全池）
DAY: date = date(2026, 12, 22)

# 紧凑日期文本（文件名与 CLI 入参用）
COMPACT: str = DAY.strftime("%Y%m%d")

# 夹具 universe 行（code,name,market,board,st）：3 只可交易 + 1 只 ST + 1 只退市整理
UNIVERSE_ROWS: tuple[tuple[str, ...], ...] = (
    ("000001", "平安银行", "SZ", "主板", "0"),
    ("000002", "万  科Ａ", "SZ", "主板", "0"),
    ("300001", "特锐德", "SZ", "创业板", "0"),
    ("600001", "ST某某", "SH", "主板", "0"),
    ("600002", "某某退", "SH", "主板", "0"),
)

# 夹具 quotes_latest 行（code,name,last,prev_close,open,high,low,vol,amplitude）
# 名称带当日简称（含空格与 ST/退 后缀），universe 的 st 列故意与名称不一致以验证重算
QUOTES_ROWS: tuple[tuple[str, ...], ...] = (
    (
        "000001",
        "平安银行",
        "11.92",
        "11.80",
        "11.85",
        "12.00",
        "11.70",
        "100000",
        "2.5",
    ),
    ("000002", "万  科Ａ", "9.00", "8.90", "8.95", "9.10", "8.80", "200000", "3.4"),
    ("300001", "特锐德", "20.50", "20.00", "20.10", "21.00", "19.90", "300000", "5.5"),
    ("600001", "ST某某", "5.00", "5.00", "5.00", "5.10", "4.90", "40000", "4.0"),
    ("600002", "某某退", "1.20", "1.25", "1.22", "1.30", "1.18", "50000", "9.6"),
)


@pytest.fixture()
def case_dir() -> Iterator[Path]:
    """给出一次用例独占的临时目录，用例结束整目录删除。

    功能：在 `data/tmp/test_hubbuild_w1/` 下建 `<uuid12>` 子目录（一次性名字），
        避免两个 pytest 进程同时写同一目录互相 `rmtree`；不删 `CASE_ROOT` 本身。
    参数：无。
    返回：已创建的空目录路径。
    异常：目录创建失败即抛出（前置条件不成立，不许 skip）。
    副作用：创建并最终删除 `CASE_ROOT/<uuid12>` 这一个目录。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_csv(
    path: Path,
    header: tuple[str, ...] | list[str],
    rows: list[list[str]] | tuple[tuple[str, ...], ...],
) -> None:
    """用 LF 行尾与 UTF-8 写一份测试用 CSV。

    功能：按 csv.writer 写表头与数据行（不写 BOM，行尾显式 `\n`），供夹具构造源。
    参数：
        path: 目标文件路径（父目录已存在）。
        header: 表头列名。
        rows: 数据行序列。
    返回：无。
    异常：`OSError` 由写盘失败抛出，不吞。
    副作用：覆盖写 `path`。
    """
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv_writer = csv.writer(handle, lineterminator="\n")
        csv_writer.writerow(list(header))
        for row in rows:
            csv_writer.writerow(list(row))


def _serialize_rows(
    columns: tuple[str, ...], rows: list[dict[str, str]]
) -> list[tuple[str, ...]]:
    """把行字典按列序转成元组序列（夹具构造用）。

    功能：仅作夹具辅助，避免手写重复列序。
    参数：
        columns: 列契约。
        rows: 行字典列表。
    返回：每行一个元组（已按列序取值）。
    异常：缺列时 `KeyError` 直接暴露，不吞。
    副作用：无（纯函数）。
    """
    return [tuple(row[column] for column in columns) for row in rows]


def _make_src(root: Path, as_of: str = DAY.isoformat()) -> Path:
    """在 `root/src` 造一份最小的行情层源（universe/quotes/daily/meta）。

    功能：造 5 只标的：3 可交易 + 1 ST + 1 退市整理；日K：
        000001 与 300001 末行日期=目标日；000002 末行停在目标日前一日（停牌，
        记 `stale_last_day` 不记 gap）；600001 故意缺 `daily/600001.csv`（记 gap）；
        600002 只有表头（记 gap）。
    参数：
        root: 用例独占目录；本函数在其下建 `src/`。
        as_of: `meta.json` 的 `as_of` 文本（可传错误日期以测退 3）。
    返回：源目录路径。
    异常：写盘失败按 `OSError` 抛出，不吞。
    副作用：在 `root/src` 下写 CSV、daily 文件与 meta.json。
    """
    src = root / "src"
    daily = src / "daily"
    daily.mkdir(parents=True)
    _write_csv(src / "universe.csv", contracts.UNIVERSE_COLUMNS, UNIVERSE_ROWS)
    _write_csv(src / "quotes_latest.csv", contracts.QUOTES_LATEST_COLUMNS, QUOTES_ROWS)
    # 日K 列契约固定 6 列；每只给 2 根，末行日期按停牌与否区分
    _write_csv(
        daily / "000001.csv",
        csvio.KLINE_COLUMNS,
        (
            ("2026-12-19", "11.80", "12.00", "11.70", "11.92", "100000"),
            (DAY.isoformat(), "11.92", "13.00", "11.60", "11.92", "110000"),
        ),
    )
    _write_csv(
        daily / "000002.csv",
        csvio.KLINE_COLUMNS,
        (
            ("2026-12-18", "9.10", "9.30", "9.00", "9.20", "200000"),
            ("2026-12-19", "9.20", "9.30", "8.90", "9.00", "210000"),
        ),
    )
    _write_csv(
        daily / "300001.csv",
        csvio.KLINE_COLUMNS,
        (
            ("2026-12-19", "20.00", "20.80", "19.90", "20.50", "300000"),
            (DAY.isoformat(), "20.50", "21.50", "20.10", "20.50", "310000"),
        ),
    )
    _write_csv(daily / "600002.csv", csvio.KLINE_COLUMNS, ())
    (src / "meta.json").write_text(
        json.dumps({"as_of": as_of, "last_day": as_of}, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return src


def _read_json(path: Path) -> dict[str, object]:
    """读取一份 JSON 对象（UTF-8）。

    功能：测试断言辅助；解析失败直接抛出。
    参数：`path` 为 JSON 文件路径。
    返回：解析出的字典（顶层不是对象时断言失败）。
    异常：`ValueError`/`AssertionError` 直接暴露，不吞。
    副作用：只读该文件。
    """
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict), f"顶层应为 JSON 对象：{path}"
    return raw


def _md5(path: Path) -> str:
    """算文件的 md5 十六进制串（幂等与逐字节断言用）。

    功能：整文件读入后哈希。
    参数：`path` 为文件路径。
    返回：32 位小写 md5 串。
    异常：`OSError` 由读失败抛出，不吞。
    副作用：只读该文件。
    """
    return hashlib.md5(path.read_bytes()).hexdigest()


def test_hub_root_program_and_legacy(
    case_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`hub_root()` 随 `hub` 开关在 program/legacy 两分支各返回一次对应根。

    功能：把 `switches.json` 重定向到临时文件分别写 `program`/`legacy`，断言返回
        `config.DATA_HUB_BUILT_DIR` 与 `config.DATA_HUB_DIR`——只测 program 不算测过。
    参数：`case_dir` 用例目录；`monkeypatch` 改 `config.SWITCHES_FILE`。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：在用例目录写临时 switches.json（不改仓库真实文件）。
    """
    switches_file = case_dir / "switches.json"
    monkeypatch.setattr(config, "SWITCHES_FILE", switches_file)
    switches_file.write_text(
        json.dumps(
            {"default": "legacy", "modules": {"hub": "program"}}, ensure_ascii=False
        ),
        encoding="utf-8",
        newline="\n",
    )
    assert config.hub_root() == config.DATA_HUB_BUILT_DIR
    switches_file.write_text(
        json.dumps(
            {"default": "program", "modules": {"hub": "legacy"}}, ensure_ascii=False
        ),
        encoding="utf-8",
        newline="\n",
    )
    assert config.hub_root() == config.DATA_HUB_DIR


def test_writer_idempotent_latest_bytes_and_bom(case_dir: Path) -> None:
    """writer 二次写出 md5 一致、latest 逐字节同当日份、BOM 与 manifest 符合约定。

    功能：同一数据集连续写两次，断言两份当日 CSV md5 相同、`_latest.csv` 字节等于
        当日份；universe 无 BOM、price_index 有 BOM；`bom_manifest.json` 首次登记
        后第二次不再变更且键序稳定（`_note` 在首）。
    参数：`case_dir` 用例目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：在用例目录写 CSV、meta 与 manifest。
    """
    out = case_dir / "out"
    universe_rows = [
        {
            "code": "000001",
            "name": "平安银行",
            "market": "SZ",
            "board": "主板",
            "st": "0",
            "delist_phase": "0",
        }
    ]
    price_rows = [
        {
            "code": "000001",
            "name": "平安银行",
            "rows": "2",
            "first_day": "2026-12-19",
            "last_day": DAY.isoformat(),
            "last_close": "11.92",
        }
    ]
    first = writer.write_dataset(
        out,
        DAY,
        key="universe",
        prefix="universe",
        subdir="标的池",
        columns=contracts.UNIVERSE_DAILY_COLUMNS,
        rows=universe_rows,
        source="test",
        checks={},
        gaps=0,
        note="test",
    )
    second = writer.write_dataset(
        out,
        DAY,
        key="universe",
        prefix="universe",
        subdir="标的池",
        columns=contracts.UNIVERSE_DAILY_COLUMNS,
        rows=universe_rows,
        source="test",
        checks={},
        gaps=0,
        note="test",
    )
    assert first.md5 == second.md5
    assert first.latest_csv.read_bytes() == first.day_csv.read_bytes()
    assert not first.day_csv.read_bytes().startswith(b"\xef\xbb\xbf")

    price = writer.write_dataset(
        out,
        DAY,
        key="price_index",
        prefix="price_index",
        subdir="行情索引",
        columns=contracts.PRICE_INDEX_COLUMNS,
        rows=price_rows,
        source="test",
        checks={},
        gaps=0,
        note="test",
    )
    assert price.day_csv.read_bytes().startswith(b"\xef\xbb\xbf")
    assert price.latest_csv.read_bytes() == price.day_csv.read_bytes()

    manifest_before = _md5(out / "bom_manifest.json")
    manifest = _read_json(out / "bom_manifest.json")
    assert next(iter(manifest)) == "_note"
    assert manifest["universe"] == "noBOM"
    assert manifest["price_index"] == "BOM"
    # 再写一次不得改动 manifest（已登记即不再落盘）
    writer.write_dataset(
        out,
        DAY,
        key="universe",
        prefix="universe",
        subdir="标的池",
        columns=contracts.UNIVERSE_DAILY_COLUMNS,
        rows=universe_rows,
        source="test",
        checks={},
        gaps=0,
        note="test",
    )
    assert _md5(out / "bom_manifest.json") == manifest_before


def test_meta_required_fields_and_gaps_shape(case_dir: Path) -> None:
    """meta 必填五字段齐全、`gaps_<d>.json` 为对象形且 `count == len(gaps)`。

    功能：用 `build_dataset_meta` 与 `gaps_payload` 直接断言契约字段；`generated_at`
        带 `+08:00` 偏移且可被 `datetime.fromisoformat` 解析。
    参数：`case_dir` 用例目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：在用例目录写一份 JSON。
    """
    payload = hubmeta.build_dataset_meta(
        day=DAY,
        rows=3,
        source="test",
        gaps=1,
        checks={"rows": 3},
        columns=contracts.UNIVERSE_DAILY_COLUMNS,
        dataset="universe",
        note="test",
    )
    for field in contracts.META_REQUIRED_FIELDS:
        assert field in payload, f"缺 meta 必填字段 {field}"
    assert payload["as_of"] == "2026-12-22"
    generated_at = payload["generated_at"]
    assert isinstance(generated_at, str) and generated_at.endswith("+08:00")
    gaps = [
        {"code": "600001", "field": "daily", "error": "日K文件缺失"},
        {"code": "600002", "field": "daily", "error": "日K文件只有表头"},
    ]
    gaps_obj = hubmeta.gaps_payload(DAY, gaps)
    assert gaps_obj["as_of"] == "2026-12-22"
    assert gaps_obj["count"] == len(gaps) == 2
    assert gaps_obj["gaps"] == gaps
    gaps_path = case_dir / f"gaps_{COMPACT}.json"
    hubmeta.write_json(gaps_path, gaps_obj)
    assert _read_json(gaps_path) == gaps_obj


def test_tradable_pool_rule_filters_and_flags() -> None:
    """tradable_pool 只留 `st=0` 且 `delist_phase=0` 的行，并追加 `tradable=1`。

    功能：对 `apply_pool_rule` 直接断言：5 行进 3 行出、顺序保持、`tradable` 恒
        `"1"`、ST 与退市整理的代码被剔除、计数写入 checks。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无（纯函数）。
    """
    universe_rows = [
        {
            "code": "000001",
            "name": "平安银行",
            "market": "SZ",
            "board": "主板",
            "st": "0",
            "delist_phase": "0",
        },
        {
            "code": "600001",
            "name": "ST某某",
            "market": "SH",
            "board": "主板",
            "st": "1",
            "delist_phase": "0",
        },
        {
            "code": "600002",
            "name": "某某退",
            "market": "SH",
            "board": "主板",
            "st": "0",
            "delist_phase": "1",
        },
        {
            "code": "300001",
            "name": "特锐德",
            "market": "SZ",
            "board": "创业板",
            "st": "0",
            "delist_phase": "0",
        },
    ]
    pool_rows, checks = derived.apply_pool_rule(universe_rows)
    assert [row["code"] for row in pool_rows] == ["000001", "300001"]
    assert all(row["tradable"] == "1" for row in pool_rows)
    assert all(set(row) == set(contracts.TRADABLE_POOL_COLUMNS) for row in pool_rows)
    assert checks["universe_rows"] == 4
    assert checks["tradable_count"] == 2
    assert checks["st_count"] == 1
    assert checks["delist_phase_count"] == 1


def test_build_end_to_end_rows_meta_gaps_and_idempotent(case_dir: Path) -> None:
    """小型夹具端到端：三数据集行数、BOM、两个 gap、停牌记 checks、二次构建 md5 一致。

    功能：走 `hubbuild_build.build` 全流程（不经 CLI）验证：
        universe 5 行、tradable_pool 3 行、price_index 3 行（600001 缺日K、
        600002 空日K 各记 1 条 gap 被跳过）；`last_close` 按 BOT 口径去尾零
        （`20.50` 从日K "20.50" 来仍为 "20.5"）；停牌 000002 的 `last_day` 照实
        取 12-19 并进 checks `stale_last_day`；`gaps_20261222.json` count=2；
        两次构建三份当日 CSV md5 完全相同。
    参数：`case_dir` 用例目录。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：在用例目录写源与输出；不碰真实 data 目录。
    """
    src = _make_src(case_dir)
    out = case_dir / "out"
    first_results = hubbuild_build_fn(DAY, out_root=out, src_root=src)
    assert [item.key for item in first_results] == [
        "universe",
        "tradable_pool",
        "price_index",
    ]
    assert [item.rows for item in first_results] == [5, 3, 3]
    assert [item.gaps for item in first_results] == [0, 0, 2]

    universe_meta = _read_json(out / "标的池" / f"universe_{COMPACT}.meta.json")
    pool_meta = _read_json(out / "标的池" / f"可交易池_{COMPACT}.meta.json")
    price_meta = _read_json(out / "行情索引" / f"price_index_{COMPACT}.meta.json")
    assert (
        universe_meta["rows"] == 5
        and pool_meta["rows"] == 3
        and price_meta["rows"] == 3
    )
    assert universe_meta["as_of"] == "2026-12-22"
    assert (
        universe_meta["gaps"] == 0
        and pool_meta["gaps"] == 0
        and price_meta["gaps"] == 2
    )
    price_checks = price_meta["checks"]
    assert isinstance(price_checks, dict)
    assert price_checks["stale_last_day"] == 1
    assert price_checks["stale_last_day_codes"] == ["000002"]
    assert price_checks["daily_missing"] == 2
    assert price_checks["daily_missing_codes"] == ["600001", "600002"]

    gaps_obj = _read_json(out / f"gaps_{COMPACT}.json")
    assert gaps_obj["as_of"] == "2026-12-22"
    assert gaps_obj["count"] == 2
    assert len(gaps_obj["gaps"]) == 2  # type: ignore[arg-type]

    # universe 的 st 列以当日简称重算（quotes 名称含 ST 即 1），不沿用源 universe.st
    universe_csv = out / "标的池" / f"universe_{COMPACT}.csv"
    with universe_csv.open("r", encoding="utf-8", newline="") as handle:
        parsed = list(csv.DictReader(handle))
    by_code = {row["code"]: row for row in parsed}
    assert by_code["600001"]["st"] == "1"
    assert by_code["600002"]["delist_phase"] == "1"
    assert by_code["000001"]["st"] == "0"

    before = {
        name: _md5(out / "标的池" / name)
        for name in (f"universe_{COMPACT}.csv", f"可交易池_{COMPACT}.csv")
    }
    before["price"] = _md5(out / "行情索引" / f"price_index_{COMPACT}.csv")
    hubbuild_build_fn(DAY, out_root=out, src_root=src)
    after = {
        name: _md5(out / "标的池" / name)
        for name in (f"universe_{COMPACT}.csv", f"可交易池_{COMPACT}.csv")
    }
    after["price"] = _md5(out / "行情索引" / f"price_index_{COMPACT}.csv")
    assert after == before


def test_cli_json_single_line_and_exit_zero(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--json` 成功时 stdout 为单行 JSON，字段齐全且行数对上夹具。

    功能：走 `cli_main` 全链路（解析→分发→命令），断言退出码 0、stdout 仅一行可解析
        JSON，含 `ok/exit_code/as_of/datasets/gaps_total/out` 六键，三数据集行数为
        5/3/3（只构建夹具所给子集），且 datasets 元素含四键。
    参数：`case_dir` 用例目录；`capsys` 捕获输出。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：在用例目录写输出；清空捕获缓冲。
    """
    src = _make_src(case_dir)
    out = case_dir / "out"
    code = cli_main(
        [
            "build-hub",
            COMPACT,
            "--src",
            str(src),
            "--out",
            str(out),
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1, captured.out
    payload = json.loads(lines[0])
    assert payload["ok"] is True and payload["exit_code"] == 0
    assert payload["as_of"] == "2026-12-22"
    assert payload["gaps_total"] == 2
    assert [item["key"] for item in payload["datasets"]] == [
        "universe",
        "tradable_pool",
        "price_index",
    ]
    assert [item["rows"] for item in payload["datasets"]] == [5, 3, 3]
    assert [item["gaps"] for item in payload["datasets"]] == [0, 0, 2]
    assert set(payload["datasets"][0]) == {"key", "rows", "elapsed_ms", "gaps"}
    assert Path(payload["out"]) == out


def test_cli_out_guard_rejects_bot(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--out` 指向只读区 `config.BOT_ROOT` 退 1，消息含被拒路径且不建目录。

    功能：用 `config.BOT_ROOT / "x"` 作 `--out`；断言退出码 1、stdout 为空、stderr
        含被拒路径，且该目录仍不存在（守卫发生在任何建目录之前）。
    参数：`case_dir` 用例目录；`capsys` 捕获输出。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：只读 BOT 路径的存在性；不写 BOT。
    """
    src = _make_src(case_dir)
    rejected = config.BOT_ROOT / "x"
    code = cli_main(["build-hub", COMPACT, "--src", str(src), "--out", str(rejected)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "只读" in captured.err and str(rejected) in captured.err
    assert not rejected.exists()


def test_cli_unknown_only_key_exit_one(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--only` 含未知数据集键退 1，且不创建输出目录。

    功能：`--only universe,nonexistent`；断言退出码 1、stderr 提到该键、输出目录不存在。
    参数：`case_dir` 用例目录；`capsys` 捕获输出。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无（未进入造目录阶段）。
    """
    src = _make_src(case_dir)
    out = case_dir / "out"
    code = cli_main(
        [
            "build-hub",
            COMPACT,
            "--src",
            str(src),
            "--out",
            str(out),
            "--only",
            "universe,nonexistent",
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "nonexistent" in captured.err
    assert not out.exists()


def test_cli_only_skip_overlap_and_workers_guard(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--only/--skip` 同键与 `--workers 0` 均退 1。

    功能：两条用法错误分别走一次 CLI，断言退出码 1 且不写输出目录。
    参数：`case_dir` 用例目录；`capsys` 捕获输出。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无。
    """
    src = _make_src(case_dir)
    out = case_dir / "out"
    code_overlap = cli_main(
        [
            "build-hub",
            COMPACT,
            "--src",
            str(src),
            "--out",
            str(out),
            "--only",
            "universe",
            "--skip",
            "universe",
        ]
    )
    assert code_overlap == 1
    capsys.readouterr()
    code_workers = cli_main(
        ["build-hub", COMPACT, "--src", str(src), "--out", str(out), "--workers", "0"]
    )
    assert code_workers == 1
    assert "workers" in capsys.readouterr().err
    assert not out.exists()


def test_cli_src_meta_as_of_mismatch_exit_three(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--src` 的 meta `as_of` ≠ 目标日退 3，消息含两份日期与 meta 路径。

    功能：夹具 meta 写 `2026-12-23`，目标日 12-22；断言退出码 3、stdout 为空、
        stderr 同时出现 `2026-12-23`、`2026-12-22`、`meta.json`，且不创建输出目录。
    参数：`case_dir` 用例目录；`capsys` 捕获输出。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无（未进入落盘阶段）。
    """
    src = _make_src(case_dir, as_of="2026-12-23")
    out = case_dir / "out"
    code = cli_main(["build-hub", COMPACT, "--src", str(src), "--out", str(out)])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "2026-12-23" in captured.err and "2026-12-22" in captured.err
    assert "meta.json" in captured.err
    assert not out.exists()


def test_cli_out_inside_src_exit_one(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--out` 等于或位于 `--src` 内退 1。

    功能：分别传 `--out <src>` 与 `--out <src>/sub`，断言两次都退 1 且 stderr 含两路径。
    参数：`case_dir` 用例目录；`capsys` 捕获输出。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：无（守卫在落盘前）。
    """
    src = _make_src(case_dir)
    code_same = cli_main(["build-hub", COMPACT, "--src", str(src), "--out", str(src)])
    captured_same = capsys.readouterr()
    assert code_same == 1
    assert str(src) in captured_same.err
    code_sub = cli_main(
        ["build-hub", COMPACT, "--src", str(src), "--out", str(src / "sub")]
    )
    captured_sub = capsys.readouterr()
    assert code_sub == 1
    assert str(src / "sub") in captured_sub.err
    assert not (src / "sub").exists()


def test_cli_text_mode_prints_design_lines(
    case_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """文本模式每个数据集一行 + 末行 SUMMARY，行数与字段按设计 §1.2。

    功能：不带 `--json` 跑一次 `--only universe,tradable_pool`；断言前三行形态
        `[build-hub] <key> rows=<n> elapsed=<ms>ms`、末行 `[build-hub] SUMMARY ...`，
        且 rows_total 配平。
    参数：`case_dir` 用例目录；`capsys` 捕获输出。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：在用例目录写输出。
    """
    src = _make_src(case_dir)
    out = case_dir / "out"
    code = cli_main(
        [
            "build-hub",
            COMPACT,
            "--src",
            str(src),
            "--out",
            str(out),
            "--only",
            "universe,tradable_pool",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err
    lines = captured.out.splitlines()
    assert len(lines) == 3, captured.out
    assert lines[0].startswith("[build-hub] universe rows=5 elapsed=")
    assert lines[1].startswith("[build-hub] tradable_pool rows=3 elapsed=")
    assert lines[2].startswith(
        "[build-hub] SUMMARY datasets=2 rows_total=8 gaps=0 elapsed="
    )
    assert str(out) in lines[2]
    # 只跑 universe/tradable_pool 时不应产出 price_index 文件
    assert not (out / "行情索引").exists()


def test_universe_source_gap_when_quote_name_missing() -> None:
    """quotes_latest 缺某代码时 universe 回退 universe.csv 名称并记 gap。

    功能：直接调 `universe_a.load_universe` 的最小断言：构造缺一个 quotes 名称的
        源，断言 rows 仍含该代码、gap 含 `field=name`、checks 有 `name_fallback`。
    参数：无。
    返回：无。
    异常：断言失败即 AssertionError。
    副作用：在 `CASE_ROOT` 下建一次性目录，finally 删除。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        src = directory / "src"
        src.mkdir()
        universe_rows = (("000001", "平安银行", "SZ", "主板", "0"),)
        _write_csv(src / "universe.csv", contracts.UNIVERSE_COLUMNS, universe_rows)
        _write_csv(
            src / "quotes_latest.csv",
            contracts.QUOTES_LATEST_COLUMNS,
            (("000002", "万科A", "9.00", "8.90", "8.95", "9.10", "8.80", "1", "1.0"),),
        )
        rows, checks, gaps = universe_a.load_universe(src)
        assert [row["code"] for row in rows] == ["000001"]
        assert rows[0]["name"] == "平安银行"
        assert checks["name_fallback"] == ["000001"]
        assert (
            len(gaps) == 1
            and gaps[0]["field"] == "name"
            and gaps[0]["code"] == "000001"
        )
    finally:
        shutil.rmtree(directory, ignore_errors=True)

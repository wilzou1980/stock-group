"""派生层数据门禁（`check`）的十项校验：逐项造故障、逐项断言被抓住。

功能：
    用**自造的派生层夹具**（不是真实 data_hub）把 `check.run_check` 的十项
    判据各打一条测试。每条测试只破坏一项、其余保持健康，这样「测试失败」能直接
    指向某一项判据，而不是「一堆数据不对」。

    为什么不用真实 data_hub 做断言：
        真实目录每天在变（12-04 今天 FAIL=32、12-11 是 FAIL=0），拿它当基准
        会造出「今天过明天红」的假失败。真实目录只用于一条等价性对照
        （`test_cli_accepts_both_date_formats`），且只比「两种日期写法输出相同」，
        不比具体数值。

为什么不用 pytest 的 `tmp_path`：
    本机 pytest 的 basetemp 落在系统临时区，该目录被当前沙箱 ACL 拒绝访问
    （`PermissionError: [WinError 5]`），用例会在建立阶段直接 ERROR
    （`tests/unit/test_ingest_store.py:12` 已记录同一坑）。故本用例自建目录到
    仓库 `data/tmp/check/` 下（已 gitignore），每个用例用完即删。

参数：无。
返回：无（pytest 收集）。
异常：断言失败即 AssertionError。
副作用：在 `data/tmp/check/<用例名>/` 下建临时夹具，用例结束即删除；
        不碰 `data/stockgroup.db` 与只读区。

依据：
    `specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 5（校验 10 项、
    验收口径 FAIL=0 且 mismatch=0、gaps 不设上限）、附录 A（日期归一化）、
    附录 D.5.2（`len(details) == fail + gaps` 硬判据）。
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from stockgroup.data import check, contracts

# 项目根目录：本文件位于 tests/unit 之下
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

# 临时夹具根目录：放仓库 data/tmp 下（已 gitignore），避开系统临时区的 ACL 限制
CASE_ROOT: Path = PROJECT_ROOT / "data" / "tmp" / "check"

# 夹具用的校验日（与契约示例同日，便于人工对照契约正文里的数字）
AS_OF: date = date(2026, 12, 4)

# 夹具里的两只标的代码
CODES: tuple[str, ...] = ("000001", "600519")

# 夹具里的收盘价（快照 last 与索引 last_close 取同值，默认对账通过）
LAST_PRICE: str = "10.00"


@pytest.fixture
def hub_root() -> Iterator[Path]:
    """给每个用例一个独立的空目录，用例结束即删。

    功能：替代 `tmp_path`（原因见模块 docstring）。目录名带 uuid 后缀，
        并行跑或上次异常退出残留都不会互相干扰。

    参数：无。

    返回：
        新建的空目录路径。

    异常：
        OSError: 目录不可创建时抛出（说明 `data/tmp` 权限有问题，应当暴露）。

    副作用：创建并最终删除 `CASE_ROOT/<uuid>`。
    """
    directory = CASE_ROOT / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _now_text() -> str:
    """给出当前本机时间，带 `+08:00` 偏移。

    功能：meta 的 `generated_at` 必须「不晚于 CSV mtime、不是未来时间」，
        夹具写盘后立刻取当前时间即可同时满足两条。

    参数：无。

    返回：
        ISO 8601 文本。

    异常：无。

    副作用：无。
    """
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _write_csv(
    path: Path, header: tuple[str, ...], rows: list[dict[str, str]]
) -> bytes:
    """按给定表头写一份 CSV，返回写下的字节。

    功能：固定 LF 行尾、不带 BOM，与夹具里的 `bom_manifest.json` 约定一致；
        返回字节供「latest 与当日份逐字节相等」的构造直接复用。

    参数：
        path: 目标文件路径。
        header: 表头列名元组。
        rows: 每行一个字典。

    返回：
        写盘的原始字节。

    异常：
        OSError: 目录不存在或不可写时抛出。

    副作用：创建/覆盖文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(header), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path.read_bytes()


def _dataset_rows(prefix: str) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    """按数据集前缀给出夹具的表头与两行数据。

    功能：列名一律取自 `contracts.CSV_COLUMNS`（唯一真源），不手写列名——
        契约加列时这里自动跟上，不会造出「夹具列数与契约不符」的假失败。

    参数：
        prefix: 数据集前缀（`universe` / `snapshot` / …）。

    返回：
        (表头元组, 两行数据)。

    异常：
        KeyError: 前缀不在契约里时抛出（说明夹具与契约脱节，应立刻发现）。

    副作用：无（纯构造）。
    """
    header = contracts.CSV_COLUMNS[prefix]
    rows: list[dict[str, str]] = []
    for code in CODES:
        row = dict.fromkeys(header, "")
        row["code"] = code
        row["name"] = f"标的{code}"
        if prefix == "snapshot":
            row["last"] = LAST_PRICE
        if prefix == "price_index":
            row["last_close"] = LAST_PRICE
        if prefix == "moneyflow":
            # 六个窗口列必须填值：整列空而不登记 gaps 会被 5.12 判 FAIL
            row["main_net"] = "1000"
            row["main_net_5d"] = "2000"
            row["main_net_20d"] = "3000"
            row["main_net_20d_pct"] = "1.5"
            row["days_20d"] = "20"
            row["main_net_60d"] = "4000"
            row["main_net_60d_pct"] = "2.5"
            row["days_60d"] = "60"
            # 两个状态列只允许 real / zero_unverified / missing 三值
            row["main_net_status"] = "real"
            row["main_net_5d_status"] = "real"
        if prefix == "indicators":
            # close 故意与快照末价不同：让 5.6 的命中率低于 95%，该份被跳过，
            # 避免「财务表 close 与快照 last 天然不同」被误判成不同源
            row["close"] = "1.00"
        rows.append(row)
    return header, rows


def _build_hub(root: Path, *, gap_records: int = 0) -> Path:
    """造一个「十项全绿」的派生层夹具。

    功能：按 `check.REQUIRED_TABLE_SPECS` 逐类造当日份、latest、meta，
        再补 gaps、BOM manifest 与可选的快照 latest。默认产出应当 `is_ok=True`，
        各测试在它之上破坏单项。

    参数：
        root: 夹具根目录。
        gap_records: 当日 gaps 条数；写进 gaps 文件与每份 meta 的 `total_in_file`。

    返回：
        夹具根目录。

    异常：
        OSError: 目录不可写时抛出。

    副作用：在 `root` 下创建目录与文件。
    """
    compact = AS_OF.strftime("%Y%m%d")
    iso = AS_OF.isoformat()
    manifest: dict[str, str] = {}  # BOM 约定：数据集名 → 是否带 BOM

    for _label, subdir, prefix in check.REQUIRED_TABLE_SPECS:
        header, rows = _dataset_rows(prefix)
        directory = root / subdir
        day_path = directory / f"{prefix}_{compact}.csv"
        payload = _write_csv(day_path, header, rows)
        # latest 必须与当日份逐字节相同（5.8），故直接写同一份字节
        (directory / f"{prefix}_latest.csv").write_bytes(payload)
        meta = {
            "as_of": iso,
            "generated_at": _now_text(),
            "rows": len(rows),
            "source": "fixture",
            "gaps": {
                "total_in_file": gap_records,
                "file": f"gaps_{compact}.json",
            },
        }
        (directory / f"{prefix}_{compact}.meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        (directory / f"{prefix}_latest.meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        manifest[prefix] = "noBOM"

    (root / "bom_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    gaps: list[dict[str, Any]] = [
        {
            "code": f"00000{index}",
            "field": "pe_pct",
            "dataset": "valuation",
            "error": "夹具缺口",
            "missing_reason": "no_source",
        }
        for index in range(gap_records)
    ]
    (root / f"gaps_{compact}.json").write_text(
        json.dumps({"count": len(gaps), "gaps": gaps}, ensure_ascii=False),
        encoding="utf-8",
    )
    return root


def _failures_text(result: check.CheckResult) -> str:
    """把全部 FAIL 消息拼成一段，供「含某关键词」断言。

    功能：避免测试逐条比对消息全文（消息里带绝对路径与时间，写死就会跨机器红）。

    参数：
        result: 校验结果。

    返回：
        以换行连接的全部 FAIL 消息。

    异常：无。

    副作用：无。
    """
    return "\n".join(result.failures)


# ===== 基线：健康夹具必须全绿 =====


def test_healthy_fixture_passes_all_ten_checks(hub_root: Path) -> None:
    """十项全绿的夹具必须 `is_ok=True`、FAIL=0、mismatch=0。

    功能：先立基线——否则下面每条「破坏一项」的测试都可能因为夹具本身不健康而
        假通过。同时断言 rows 取自 universe 当日份行数（契约摘要行的 rows 口径）。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：任一判据不符即断言失败。
    副作用：只在夹具目录下建文件。
    """
    result = check.run_check(AS_OF, _build_hub(hub_root))

    assert result.failures == [], f"健康夹具不应有 FAIL：{_failures_text(result)}"
    assert result.mismatch == 0
    assert result.is_ok is True
    assert result.rows == len(CODES), (
        f"rows 应等于 universe 行数 {len(CODES)}，实得 {result.rows}"
    )
    assert result.summary_line() == (
        f"SUMMARY as_of=2026-12-04 rows={len(CODES)} mismatch=0 gaps=0 FAIL=0"
    )


# ===== ① 文件存在 =====


def test_missing_day_file_is_reported_and_never_falls_back_to_latest(
    hub_root: Path,
) -> None:
    """缺当日份必须 FAIL，且不许退回 latest 顶上。

    功能：2026-12-03 的开关让 `pct_local` 断档两天而三轮验收全过，此后该开关被删。
        本测试守住「不许重新引入退回 latest」。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报 FAIL 或未提到「缺当日份」即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    (hub / "估值" / f"pct_local_{compact}.csv").unlink()

    result = check.run_check(AS_OF, hub)

    text = _failures_text(result)
    assert "估值本地分位 缺当日份" in text, f"应报缺当日份，实得：{text}"
    assert "不允许退回 latest" in text
    assert result.is_ok is False


# ===== ③ latest md5 =====


def test_latest_byte_difference_is_reported(hub_root: Path) -> None:
    """latest 与当日份字节不等必须 FAIL（5.8）。

    功能：防「文本重写把 CRLF 折成 LF」——内容一样但 md5 不等，会毁掉「md5 全等」
        这条验收口径。这里只改 latest 的一个字节，模拟那种重写。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报字节不一致即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    latest = hub / "标的池" / "universe_latest.csv"
    latest.write_bytes(latest.read_bytes() + b"\n")

    result = check.run_check(AS_OF, hub)

    text = _failures_text(result)
    assert "latest 与当日份不是同一份字节 universe_" in text, (
        f"应报字节不一致，实得：{text}"
    )
    assert result.is_ok is False


def test_latest_md5_difference_is_reported(hub_root: Path) -> None:
    """latest md5 与当日份不等必须 FAIL（第三项）。

    功能：与逐字节比对是两条独立判据（一条比 md5、一条比字节），md5 那条单独可触发。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报 md5 不一致即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    (hub / "标的池" / "universe_latest.csv").write_text(
        "code,name,market,board,st\n999999,别的,SH,主板,0\n", encoding="utf-8"
    )

    result = check.run_check(AS_OF, hub)

    assert "标的池 latest md5 不一致" in _failures_text(result)
    assert result.is_ok is False


# ===== ② 代码不重 =====


def test_duplicate_code_in_day_file_is_reported(hub_root: Path) -> None:
    """当日份代码重复必须 FAIL。

    功能：池内重复会让下游按代码聚合时双计（持仓市值、筛选只数都会翻倍）。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报代码重复即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "标的池" / f"universe_{compact}.csv"
    header, rows = _dataset_rows("universe")
    duplicated = [rows[0], rows[0]]
    payload = _write_csv(day, header, duplicated)
    (hub / "标的池" / "universe_latest.csv").write_bytes(payload)

    result = check.run_check(AS_OF, hub)

    assert "标的池 代码重复" in _failures_text(result)
    assert result.is_ok is False


# ===== ④ meta as_of =====


def test_meta_as_of_mismatch_is_reported(hub_root: Path) -> None:
    """meta 的 as_of 与校验日不符必须 FAIL。

    功能：meta.as_of 是「这份数据属于哪一天」的唯一自报口径，写错会让整条流水线
        在错的日期上对账。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报 as_of 不符即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    meta_path = hub / "标的池" / f"universe_{compact}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["as_of"] = "2026-12-11"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    result = check.run_check(AS_OF, hub)

    assert "标的池 meta as_of=2026-12-11 ≠ 2026-12-04" in _failures_text(result)
    assert result.is_ok is False


# ===== ⑤ generated_at 不晚于 CSV mtime =====


def test_meta_generated_at_earlier_than_csv_is_reported(hub_root: Path) -> None:
    """meta.generated_at 早于 CSV mtime 超过容差必须 FAIL。

    功能：防「csv 重写、meta 时间不动」——md5 会变但时间戳看着正常，
        只有把两个时间摆在一起比才看得出来。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报时间落后即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    meta_path = hub / "标的池" / f"universe_{compact}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["generated_at"] = "2020-01-01T00:00:00+08:00"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    result = check.run_check(AS_OF, hub)

    text = _failures_text(result)
    assert "标的池 meta.generated_at=" in text
    assert "早于 csv mtime" in text
    assert result.is_ok is False


def test_meta_future_time_is_reported(hub_root: Path) -> None:
    """meta.generated_at 是未来时间必须 FAIL（5.5 全量扫描）。

    功能：未来时间一旦写进历史份就永久错下去，只查当日发现不了，故全量扫。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报未来时间即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    meta_path = hub / "标的池" / f"universe_{compact}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["generated_at"] = "2099-01-01T00:00:00+08:00"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    result = check.run_check(AS_OF, hub)

    assert "未来时间" in _failures_text(result)
    assert result.is_ok is False


# ===== ⑥ 列数契约 =====


def test_indicator_column_count_mismatch_is_reported(hub_root: Path) -> None:
    """财务表列数与契约不符必须 FAIL。

    功能：`build_baseline` 复制的 5 列中间态被 `build_tradable` 补成 6 列前读到——
        「行数对、st 数对、结构错」只能靠列数发现。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报列数不符即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "财务" / "indicators" / f"indicators_{compact}.csv"
    truncated = contracts.INDICATORS_COLUMNS[:5]  # 少 28 列，模拟中间态
    rows = [dict.fromkeys(truncated, "") for _ in CODES]
    for row, code in zip(rows, CODES, strict=True):
        row["code"] = code
    payload = _write_csv(day, truncated, rows)
    (hub / "财务" / "indicators" / "indicators_latest.csv").write_bytes(payload)

    result = check.run_check(AS_OF, hub)

    assert f"financial 列数=5 ≠ {len(contracts.INDICATORS_COLUMNS)}" in _failures_text(
        result
    )
    assert result.is_ok is False


def test_moneyflow_illegal_status_value_is_reported(hub_root: Path) -> None:
    """资金流状态列取值不在三值集合内必须 FAIL。

    功能：状态列是「这个资金流数值可不可信」的唯一标记，取值写错会让下游把
        `zero_unverified` 当成真实零。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报取值非法即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "资金流" / f"moneyflow_{compact}.csv"
    header, rows = _dataset_rows("moneyflow")
    rows[0]["main_net_status"] = "unknown"  # 不在 real/zero_unverified/missing 里
    payload = _write_csv(day, header, rows)
    (hub / "资金流" / "moneyflow_latest.csv").write_bytes(payload)

    result = check.run_check(AS_OF, hub)

    assert "main_net_status 取值非法" in _failures_text(result)
    assert result.is_ok is False


def test_column_drift_against_previous_day_is_reported(hub_root: Path) -> None:
    """当日份列数与前一日份不一致必须 FAIL（5.14）。

    功能：合理增列（如 moneyflow 15→21）属结构变更，必须人工显式处理，
        不能静默放过。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报列数漂移即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    # 造一份更早的 universe，列数与当日不同（多一列）
    earlier_header = (*contracts.UNIVERSE_COLUMNS, "extra")
    earlier_rows = [dict.fromkeys(earlier_header, "") for _ in CODES]
    for row, code in zip(earlier_rows, CODES, strict=True):
        row["code"] = code
    _write_csv(hub / "标的池" / "universe_20261203.csv", earlier_header, earlier_rows)

    result = check.run_check(AS_OF, hub)

    assert "当日份列数与前一日不一致" in _failures_text(result)
    assert result.is_ok is False


# ===== ⑦ 价对账 =====


def test_price_mismatch_beyond_tolerance_is_counted(hub_root: Path) -> None:
    """价对账超 0.5% 容差必须计入 mismatch 并判不过。

    功能：`mismatch` 是契约验收的两项之一，必须逐只全量比、不能抽样。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：mismatch 未计到即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "行情索引" / f"price_index_{compact}.csv"
    header, rows = _dataset_rows("price_index")
    rows[0]["last_close"] = "10.50"  # 相对 10.00 差 5%，远超 0.5%
    payload = _write_csv(day, header, rows)
    (hub / "行情索引" / "price_index_latest.csv").write_bytes(payload)

    result = check.run_check(AS_OF, hub)

    assert result.mismatch == 1, f"应计 1 只不一致，实得 {result.mismatch}"
    assert "价对账 mismatch=1/" in _failures_text(result)
    assert result.is_ok is False


def test_price_mismatch_within_tolerance_passes(hub_root: Path) -> None:
    """价对账在 0.5% 容差内必须算通过。

    功能：容差是「四舍五入与停牌价差」的缓冲，收成 0 会天天误报。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：mismatch 非 0 即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "行情索引" / f"price_index_{compact}.csv"
    header, rows = _dataset_rows("price_index")
    rows[0]["last_close"] = "10.04"  # 差 0.4%，在容差内
    payload = _write_csv(day, header, rows)
    (hub / "行情索引" / "price_index_latest.csv").write_bytes(payload)

    result = check.run_check(AS_OF, hub)

    assert result.mismatch == 0, f"容差内不应计不一致，实得 {result.mismatch}"
    assert result.is_ok is True


def test_price_reconcile_missing_side_is_only_a_note(hub_root: Path) -> None:
    """对账缺一侧（停牌/新股）只记 note，不判 FAIL。

    功能：那种情况两边本来就该有一边为空，判 FAIL 会天天误报。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：记成 FAIL 即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "行情索引" / f"price_index_{compact}.csv"
    header, rows = _dataset_rows("price_index")
    payload = _write_csv(day, header, rows[:1])  # 索引只剩一只
    (hub / "行情索引" / "price_index_latest.csv").write_bytes(payload)

    result = check.run_check(AS_OF, hub)

    assert result.mismatch == 0
    assert any("对账缺一侧" in note for note in result.notes), (
        f"应记 note，实得 {result.notes}"
    )
    assert result.is_ok is True


# ===== ⑨ gaps 自洽 =====


def test_gaps_count_mismatch_is_reported(hub_root: Path) -> None:
    """gaps 的 `count` 与数组长度不符必须 FAIL（5.11）。

    功能：`count` 必须由 `len(gaps)` 现算写出，不许手写；「meta 自报 7、文件 6」
        这类跨文件不一致，在其余项全亮时查不出来。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报 count 不自洽即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root, gap_records=2)
    compact = AS_OF.strftime("%Y%m%d")
    gaps_path = hub / f"gaps_{compact}.json"
    payload = json.loads(gaps_path.read_text(encoding="utf-8"))
    payload["count"] = 7  # 实际 2 条
    gaps_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    result = check.run_check(AS_OF, hub)

    assert "gaps count 不自洽" in _failures_text(result)
    assert result.is_ok is False


def test_gaps_are_not_capped_and_do_not_fail_the_gate(hub_root: Path) -> None:
    """gaps 有记录（且条数不少）但自洽时，门禁必须仍然通过。

    功能：契约明确「`gaps` 只作记录、不设上限、不许据此判 FAIL」。这条测试防止
        后续有人把 gaps 当阈值。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：因 gaps 判 FAIL 即断言失败。
    副作用：只在夹具目录下建文件。
    """
    result = check.run_check(AS_OF, _build_hub(hub_root, gap_records=6))

    assert result.gaps == 6, f"gaps 应为 6，实得 {result.gaps}"
    assert result.failures == [], f"gaps 不应导致 FAIL：{_failures_text(result)}"
    assert result.is_ok is True


def test_meta_gaps_total_must_match_its_own_gaps_file(hub_root: Path) -> None:
    """meta 的 `gaps.total_in_file` 必须等于它**自己指向的** gaps 文件条数（5.13）。

    功能：2026-11-20 修正过——旧版一律拿「当日」gaps 条数去比所有历史 meta，
        历史 meta 指向各自的 gaps 文件，必然不符（误报 2 条）。本测试造一份指向
        另一份 gaps 文件的 meta，证明实现按 `gaps.file` 定位而不是一律用当日。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未按自身 gaps 文件比对即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root, gap_records=2)
    # 另造一份 1 条的 gaps 文件，让某份 meta 指向它
    (hub / "gaps_20261203.json").write_text(
        json.dumps(
            {"count": 1, "gaps": [{"code": "000001", "field": "x", "error": "y"}]}
        ),
        encoding="utf-8",
    )
    compact = AS_OF.strftime("%Y%m%d")
    meta_path = hub / "标的池" / f"universe_{compact}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["gaps"] = {"total_in_file": 1, "file": "gaps_20261203.json"}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    result = check.run_check(AS_OF, hub)

    assert "meta.gaps.total_in_file" not in _failures_text(result), (
        "指向自身 gaps 文件时应通过（若按当日 gaps 比会误报）："
        + _failures_text(result)
    )
    assert result.is_ok is True


def test_meta_gaps_total_mismatch_is_reported(hub_root: Path) -> None:
    """meta 自报的条数与 gaps 文件实际条数不符必须 FAIL。

    功能：与上一条配成一对——上一条证明「按自身文件比」，这条证明「比得出错」。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报不符即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root, gap_records=2)
    compact = AS_OF.strftime("%Y%m%d")
    meta_path = hub / "标的池" / f"universe_{compact}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["gaps"] = {"total_in_file": 9, "file": f"gaps_{compact}.json"}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    result = check.run_check(AS_OF, hub)

    assert "meta.gaps.total_in_file 与 gaps 文件条数不符" in _failures_text(result)
    assert result.is_ok is False


# ===== ⑩ 整列空必须在 gaps 里 =====


def test_empty_column_not_declared_in_gaps_is_reported(hub_root: Path) -> None:
    """资金流窗口列整列为空却没写进 gaps 必须 FAIL（5.12）。

    功能：列在但全空会被下游当成「有数据」，是最难发现的一类口径故障
        （`fillna(0)` 的同源错误）。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报整列空即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root, gap_records=0)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "资金流" / f"moneyflow_{compact}.csv"
    header, rows = _dataset_rows("moneyflow")
    for row in rows:
        row["main_net_60d"] = ""  # 整列清空，且 gaps 里没有登记
    payload = _write_csv(day, header, rows)
    (hub / "资金流" / "moneyflow_latest.csv").write_bytes(payload)

    result = check.run_check(AS_OF, hub)

    assert "整列空但未写进 gaps：main_net_60d" in _failures_text(result)
    assert result.is_ok is False


def test_empty_column_declared_in_gaps_passes(hub_root: Path) -> None:
    """整列为空但已在 gaps 里登记时必须通过。

    功能：口径沿革留下的空列是合法事实（如 Wind 20/60 日整列留空），
        只要如实登记就不算故障。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：仍判 FAIL 即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root, gap_records=0)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "资金流" / f"moneyflow_{compact}.csv"
    header, rows = _dataset_rows("moneyflow")
    for row in rows:
        row["main_net_60d"] = ""
    payload = _write_csv(day, header, rows)
    (hub / "资金流" / "moneyflow_latest.csv").write_bytes(payload)
    (hub / f"gaps_{compact}.json").write_text(
        json.dumps(
            {
                "count": 1,
                "gaps": [
                    {
                        "code": "ALL",
                        "field": "main_net_60d",
                        "dataset": "moneyflow",
                        "error": "接口不可用，整列留空",
                        "missing_reason": "no_source",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # gaps 多了一条，每份 meta 自报的 total_in_file 也要跟着改成 1，
    # 否则 5.13（meta 与自身 gaps 文件条数一致）会另报一条 FAIL，
    # 让本用例验证的 5.12 被无关的失败掩盖
    for meta_path in hub.glob("**/*.meta.json"):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["gaps"] = {"total_in_file": 1, "file": f"gaps_{compact}.json"}
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    result = check.run_check(AS_OF, hub)

    assert "整列空但未写进 gaps" not in _failures_text(result), _failures_text(result)
    assert result.is_ok is True


# ===== 可选数据集：缺文件只 note =====


def test_missing_optional_table_is_only_a_note(hub_root: Path) -> None:
    """事件层/政策层缺当日文件只记 note，不判 FAIL。

    功能：这三类是稀疏数据，断言当日必有会让 12-04 这类日子整轮 FAIL。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：记成 FAIL 即断言失败。
    副作用：只在夹具目录下建文件。
    """
    result = check.run_check(AS_OF, _build_hub(hub_root))

    assert any("龙虎榜 当日无文件" in note for note in result.notes), result.notes
    assert "龙虎榜" not in _failures_text(result)
    assert result.is_ok is True


# ===== BOM 约定 =====


def test_bom_deviation_from_manifest_is_reported(hub_root: Path) -> None:
    """当日份 BOM 与 `bom_manifest.json` 约定不符必须 FAIL（5.10）。

    功能：BOM 不统一会让下游 `csv.DictReader` 读出 `\\ufeffcode`，按 `row["code"]`
        取值直接 KeyError。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未报 BOM 偏离即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    day = hub / "标的池" / f"universe_{compact}.csv"
    day.write_bytes(b"\xef\xbb\xbf" + day.read_bytes())  # 加上 BOM，与约定的 noBOM 相反
    (hub / "标的池" / "universe_latest.csv").write_bytes(day.read_bytes())

    result = check.run_check(AS_OF, hub)

    assert "BOM 偏离约定" in _failures_text(result), _failures_text(result)
    assert result.is_ok is False


# ===== 契约 D.5.2：明细条数自洽 =====


def test_details_length_equals_fail_plus_gaps(hub_root: Path) -> None:
    """`len(details) == fail + gaps` 必须成立（契约 D.5.2 硬判据）。

    功能：`details` 是 `--json` 的机器可读明细，下游按它数明细；条数对不上说明
        有 FAIL 忘了配明细、或有 gap 被漏记。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：条数不等即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root, gap_records=3)
    compact = AS_OF.strftime("%Y%m%d")
    (hub / "估值" / f"valuation_{compact}.csv").unlink()  # 造一个 FAIL

    result = check.run_check(AS_OF, hub)

    assert result.fail > 0 and result.gaps == 3
    assert len(result.details) == result.fail + result.gaps, (
        f"details={len(result.details)} 应等于 fail({result.fail}) + gaps({result.gaps})"
    )
    gap_details = [detail for detail in result.details if detail.kind == "gap"]
    fail_details = [detail for detail in result.details if detail.kind == "mismatch"]
    assert len(gap_details) == 3
    assert len(fail_details) == result.fail


def test_details_balance_assertion_fires_on_inconsistent_result() -> None:
    """明细条数对不上时，自洽断言必须真的炸。

    功能：`_check_details_balance` 是断言而不是记 FAIL——它是实现缺陷的护栏。
        若有人把它改成「记一条 FAIL」，这条测试会红。
    参数：无。
    返回：无。
    异常：未抛 AssertionError 即断言失败。
    副作用：无（纯内存对象）。
    """
    broken = check.CheckResult(as_of=AS_OF)
    broken.failures.append("造出来的 FAIL")  # fail=1、gaps=0，但 details 为空

    with pytest.raises(AssertionError, match="契约 D.5.2"):
        check._check_details_balance(broken)


# ===== 日期参数：两种写法必须等价（契约附录 A） =====


def test_cli_accepts_both_date_formats() -> None:
    """`check 20261211` 与 `check 2026-12-11` 必须给出完全相同的输出。

    功能：旧脚本 `check_daily.py:17` 只认紧凑格式，传带横线会被拼成
        `2026--1-2-02` 致 FAIL=4 假警报（真实发生过）。新 CLI 在入口归一化，
        本测试守住它——比较的是**两种写法的完整 stdout**，只要有一处不同就红。

        用真实 data_hub 只为拿一个存在的日期；若派生层不存在（退出码 3）则跳过，
        不让本测试依赖「本机今天有没有数据」。
    参数：无。
    返回：无。
    异常：两次输出不同即断言失败。
    副作用：启动两个子进程，只读派生层。
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT / "vendor")
    env["PYTHONIOENCODING"] = "utf-8"

    def _run(argument: str) -> subprocess.CompletedProcess[str]:
        """跑一次 `python -m stockgroup check <argument>`。

        功能：统一构造子进程环境。
        参数：
            argument: 日期参数原文。
        返回：
            CompletedProcess。
        异常：
            subprocess.TimeoutExpired: 超过 600 秒未结束时抛出。
        副作用：启动子进程。
        """
        return subprocess.run(
            [sys.executable, "-m", "stockgroup", "check", argument],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=600,
            check=False,
        )

    compact = _run("20261211")
    dashed = _run("2026-12-11")

    if compact.returncode == 3:
        pytest.skip("派生层不存在（退出码 3），本机无可校验数据")

    assert dashed.returncode == compact.returncode, (
        f"两种写法退出码不同：{compact.returncode} vs {dashed.returncode}"
    )
    assert dashed.stdout == compact.stdout, (
        "两种日期写法输出不同，说明入口没有归一化。\n"
        f"--- 紧凑 ---\n{compact.stdout}\n--- 带横线 ---\n{dashed.stdout}"
    )


# ===== 当日份判定：legacy latest 不得混进当日份桶 =====


def test_legacy_latest_crlf_is_not_counted_as_today(hub_root: Path) -> None:
    """无同日份的历史 `*_latest.csv`（CRLF）不得进入当日份桶、不得造成 FAIL。

    功能：2026-12-28 日更的唯一 FAIL 是 `audit_latest.csv`（历史遗留 CRLF、
        本仓不生产、无 `audit_20261204.csv`）被当成了当日份。造一份同样形态的
        legacy latest，当日份应仍只有健康夹具的 LF 件，且它只出现在历史 note 里。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：仍 FAIL 或未排除即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    compact = AS_OF.strftime("%Y%m%d")
    legacy = hub / "事件" / "audit_latest.csv"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(b"date,code\r\n20261204,000001\r\n")
    assert not (hub / "事件" / f"audit_{compact}.csv").exists()

    result = check.run_check(AS_OF, hub)

    assert result.failures == [], (
        f"legacy latest 不应造成 FAIL：{_failures_text(result)}"
    )
    assert result.is_ok is True
    assert any("当日 CSV 行尾一致 LF" in line for line in result.passed), result.passed
    assert not any("unregistered" in line for line in result.notes)
    # legacy 不进当日份桶：BOM 未登记 note 里不得出现 audit 这个数据集名
    assert "audit" not in "".join(line for line in result.notes if "未登记" in line), (
        result.notes
    )


def test_today_latest_crlf_mixed_with_today_day_lf_still_fails(hub_root: Path) -> None:
    """当日份存在时，`前缀_latest.csv` 仍是当日份；混入 CRLF 必须 FAIL。

    功能：反证修正没有把 latest 一律排除——当日份 LF、同日 latest CRLF 时
        `_check_line_endings` 仍须报「当日 CSV 行尾风格不一致」。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：未 FAIL 即断言失败。
    副作用：只在夹具目录下建文件。
    """
    hub = _build_hub(hub_root)
    latest = hub / "标的池" / "universe_latest.csv"
    latest.write_bytes(latest.read_bytes().replace(b"\n", b"\r\n"))

    result = check.run_check(AS_OF, hub)

    assert "当日 CSV 行尾风格不一致" in _failures_text(result), _failures_text(result)
    assert result.is_ok is False


def test_latest_suffix_only_stripped_from_tail(hub_root: Path) -> None:
    """文件名中段也含 `_latest` 时，只去掉末尾后缀推同日份（P3）。

    功能：`x_latest_latest.csv` 的同日份应为 `x_latest_20261204.csv`；
        若用 `str.replace` 全量替换会拼成不存在的 `x_20261204_20261204.csv`，
        导致有同日份的件被静默判成非当日份。
    参数：
        hub_root: 独立空目录。
    返回：无。
    异常：判定错误即断言失败。
    副作用：只在夹具目录下建文件。
    """
    compact = AS_OF.strftime("%Y%m%d")
    latest = hub_root / "x_latest_latest.csv"
    day = hub_root / f"x_latest_{compact}.csv"
    for path in (latest, day):
        path.write_bytes(b"code\r\n000001\r\n")

    assert check._is_today_csv(latest, compact) is True
    assert check._is_today_csv(day, compact) is True

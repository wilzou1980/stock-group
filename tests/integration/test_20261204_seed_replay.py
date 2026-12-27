"""W163：2026-12-04 账户样本种子 + 全链路重放对账（E-02/E-03 合规）。

判据：```bash
PYTHONPATH=./vendor PYTHONIOENCODING=utf-8 \
  "D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe" \
  -m pytest tests/integration/test_20261204_seed_replay.py -q
```
期望：`tests/fixtures/seed_20261204.sql` 灌临时库后，`python -m stockgroup trader <id> 2026-12-04 --json`
重放的三账户四段数字逐字等于 `tests/golden/golden_20261204.json`。

不变量：
- 真值来自 golden（判据型数字），测试里不写死任何目标值；golden 改动测试自动跟随。
- 金额一律整数分，禁止 float 相等比较、禁用内置 round()。
- 每次在 tmp_path 建全新库，绝不写 data/stockgroup.db；断言不 skip、不注释。
"""

from __future__ import annotations

import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import load_golden  # type: ignore[import-not-found]  # 仓库根 conftest，无包结构

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_FILE = Path(__file__).resolve().parents[1] / "fixtures" / "seed_20261204.sql"
AS_OF = "2026-12-04"
TRADER_IDS = ("rightlong", "leftlong", "right")
PY_EXE = "D:/deepseek/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"


def _build_seeded_db(tmp_path: Path) -> Path:
    """在一个临时库上跑生产迁移、灌入种子，返回库路径。

    迁移来自 stockgroup/data/migrations/001,002,003,005,006，建表逻辑属生产代码，
    测试只读调用 apply_migrations，不重复实现也不改这些脚本。
    """
    db_path = tmp_path / "seed.db"
    # 用子进程跑 CLI，因此这里也用子进程建库，避免测试进程与 CLI 进程对同一库
    # 的 import 路径不一致；脚本写到 tmp_path，随测试临时目录一起清理。
    script = tmp_path / "build_seed.py"
    script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, r'" + str(REPO_ROOT) + "')\n"
        "from stockgroup.data import db\n"
        "from stockgroup import config\n"
        "conn = db.connect(r'" + str(db_path) + "')\n"
        "db.apply_migrations(conn, config.MIGRATIONS_DIR)\n"
        "sql = Path(r'" + str(SEED_FILE) + "').read_text(encoding='utf-8')\n"
        "conn.executescript(sql)\n"
        "conn.close()\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [PY_EXE, str(script)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == 0, f"种子装载失败：{result.stderr}"
    assert db_path.exists(), "种子库未生成"
    return db_path


def _run_trader(db_path: Path, trader_id: str) -> dict:
    """调用生产 CLI 的 trader 子命令，返回 JSON 字典。"""
    result = subprocess.run(
        [
            PY_EXE,
            "-m",
            "stockgroup",
            "trader",
            trader_id,
            AS_OF,
            "--db",
            str(db_path),
            "--json",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        # 必须继承完整环境：Windows 上 ssl 依赖 SYSTEMROOT 定位证书库，
        # 只传白名单键会让 net.py 模块级 SSLContext 初始化在 import 期抛 SSLError。
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT), "PYTHONIOENCODING": "utf-8"},
    )
    assert result.returncode == 0, f"trader {trader_id} 失败：{result.stderr}"
    lines = [
        line for line in result.stdout.splitlines() if line.strip().startswith("{")
    ]
    assert lines, f"trader {trader_id} 未输出 JSON：{result.stdout}"
    return json.loads(lines[-1])


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """模块级种子库，三个账户共用，避免重复建库。"""
    return _build_seeded_db(tmp_path_factory.mktemp("w163"))


@pytest.mark.parametrize("trader_id", TRADER_IDS)
def test_20261204_trader_total_asset_matches_golden(
    seeded_db: Path, trader_id: str
) -> None:
    """每个账户的总资产、现金、市值、累计盈亏逐字等于 golden。"""
    golden = load_golden(AS_OF)["accounts"][trader_id]
    actual = _run_trader(seeded_db, trader_id)

    assert actual["total_asset_cents"] == golden["total_asset_cents"], (
        f"{trader_id} 总资产：actual={actual['total_asset_cents']} golden={golden['total_asset_cents']}"
    )
    assert actual["cash_cents"] == golden["cash_cents"], (
        f"{trader_id} 现金：actual={actual['cash_cents']} golden={golden['cash_cents']}"
    )
    assert actual["market_value_cents"] == golden["market_value_cents"], (
        f"{trader_id} 市值：actual={actual['market_value_cents']} golden={golden['market_value_cents']}"
    )
    assert actual["profit_cum_cents"] == golden["profit_cum_cents"], (
        f"{trader_id} 累计盈亏：actual={actual['profit_cum_cents']} golden={golden['profit_cum_cents']}"
    )
    # 收益率走 Decimal 四位小数比较，杜绝 float 相等比较（规范硬规矩 3）
    actual_pct = Decimal(str(actual["profit_cum_pct"])).quantize(Decimal("0.0001"))
    golden_pct = Decimal(golden["profit_cum_pct"])
    assert actual_pct == golden_pct, (
        f"{trader_id} 累计收益率：actual={actual_pct} golden={golden_pct}"
    )


def test_20261204_team_totals_match_golden(seeded_db: Path) -> None:
    """团队合计四项从三账户实测值相加得出，逐字等于 golden.team。"""
    gold_team = load_golden(AS_OF)["team"]
    payloads = {tid: _run_trader(seeded_db, tid) for tid in TRADER_IDS}

    total = sum(payloads[tid]["total_asset_cents"] for tid in TRADER_IDS)
    cash = sum(payloads[tid]["cash_cents"] for tid in TRADER_IDS)
    market = sum(payloads[tid]["market_value_cents"] for tid in TRADER_IDS)
    profit = sum(payloads[tid]["profit_cum_cents"] for tid in TRADER_IDS)

    assert total == gold_team["total_asset_cents"], (
        f"team 总资产：actual={total} golden={gold_team['total_asset_cents']}"
    )
    assert cash == gold_team["cash_cents"], (
        f"team 现金：actual={cash} golden={gold_team['cash_cents']}"
    )
    assert market == gold_team["market_value_cents"], (
        f"team 市值：actual={market} golden={gold_team['market_value_cents']}"
    )
    assert profit == gold_team["profit_cum_cents"], (
        f"team 盈亏：actual={profit} golden={gold_team['profit_cum_cents']}"
    )
    # 团队收益率：golden 以 Decimal 字符串钉死，重放值从 team 合计现算，避免写死判据
    team_total = total
    team_principal = gold_team["principal_cents"]
    computed_pct = (
        (Decimal(team_total) / Decimal(team_principal) - Decimal(1)) * Decimal(100)
    ).quantize(Decimal("0.0001"))
    assert computed_pct == Decimal(gold_team["profit_cum_pct"]), (
        f"team 收益率：actual={computed_pct} golden={gold_team['profit_cum_pct']}"
    )

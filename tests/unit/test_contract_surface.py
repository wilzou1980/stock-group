"""契约面：规格声明的模块与异常类型必须存在。

功能：把 specs/001-stockgroup-pipeline/ 里写死的模块路径与符号名变成可执行断言，
      实现缺失时立即失败并指名缺哪一个，而不是等到行为用例里炸出一个裸 ImportError。
参数：无（模块清单见下方常量）。
返回：无（pytest 收集）。
异常：任一模块或符号缺失即 AssertionError，消息里给出缺失路径。
副作用：无（只 import 与反射，不执行 CLI、不写库）。

依据：plan.md §项目结构「源码结构」、cli-contracts.md §9（UsageError）、
      trader-contracts.md §1（GateFailure）。
"""

from __future__ import annotations

import importlib

import pytest

# 契约声明的运行时模块，逐条对应 plan.md 的源码结构树
CONTRACT_MODULES: tuple[str, ...] = (
    "stockgroup",
    "stockgroup.__main__",
    "stockgroup.cli",
    "stockgroup.config",
    "stockgroup.errors",
    "stockgroup.data.db",
    "stockgroup.data.money",
    "stockgroup.data.csvio",
    "stockgroup.data.store",
    "stockgroup.data.contracts",
    "stockgroup.data.check",
    # 2026-12-12 订正：原写 `stockgroup.data.ingest`，但那文件从未存在于任何提交
    # （`git ls-tree HEAD stockgroup/data/ingest.py` 为空）；ingest 功能实际落在
    # `store.ingest_since()` 与 `ingest_hub.py`。改列真实存在的 ingest_hub，
    # 保持本条「契约面模块可导入」的验证力，不为错误清单补壳。
    "stockgroup.data.ingest_hub",
    "stockgroup.account.models",
    "stockgroup.account.ledger",
    "stockgroup.account.ratchet",
    "stockgroup.traders.base",
    "stockgroup.traders.rightlong",
    "stockgroup.traders.leftlong",
    "stockgroup.traders.right",
    "stockgroup.screener.tier",
    "stockgroup.pipeline.runner",
    "stockgroup.pipeline.gates",
    "stockgroup.report.model",
    "stockgroup.report.brief",
    "stockgroup.report.wechat",
    "stockgroup.report.mail",
)


@pytest.mark.parametrize("module_name", CONTRACT_MODULES)
def test_contract_module_importable(module_name: str) -> None:
    """契约声明的模块必须可导入。

    功能：逐个 import，证明契约里的源码结构已落地。
    参数：
        module_name: 模块全名，如 stockgroup.data.money。
    返回：无。
    异常：模块缺失时由断言抛出，消息含模块名与原始错误。
    副作用：无（导入副作用由被测模块自身承担）。
    """
    try:
        importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        pytest.fail(f"契约声明的模块不存在：{module_name}（原始错误：{exc}）")


def test_usage_error_exists_and_subclasses_exception() -> None:
    """UsageError 必须存在且可被 except Exception 捕获。

    功能：cli-contracts.md §9 要求非法日期抛 UsageError，退出码 1 依赖它被单独捕获。
    参数：无。
    返回：无。
    异常：符号缺失或不是异常类时断言失败。
    副作用：无。
    """
    errors = importlib.import_module("stockgroup.errors")
    assert hasattr(errors, "UsageError"), (
        "stockgroup.errors 缺少 UsageError（cli-contracts.md §9）"
    )
    usage_error = errors.UsageError
    assert isinstance(usage_error, type) and issubclass(usage_error, Exception), (
        "UsageError 必须是继承 Exception 的类"
    )


def test_gate_failure_exists_and_subclasses_exception() -> None:
    """GateFailure 必须存在且可被捕获。

    功能：cli-contracts.md §6 要求任一阶段 GateFailure 立即停写 FAILED.json。
    参数：无。
    返回：无。
    异常：符号缺失或不是异常类时断言失败。
    副作用：无。
    """
    errors = importlib.import_module("stockgroup.errors")
    assert hasattr(errors, "GateFailure"), (
        "stockgroup.errors 缺少 GateFailure（cli-contracts.md §6）"
    )
    gate_failure = errors.GateFailure
    assert isinstance(gate_failure, type) and issubclass(gate_failure, Exception), (
        "GateFailure 必须是继承 Exception 的类"
    )


def test_usage_error_and_gate_failure_are_distinguishable() -> None:
    """UsageError 与 GateFailure 必须是两个不同类。

    功能：退出码 1（用法错误）与 2（门禁失败）靠异常类型区分，同类会导致无法分辨。
    参数：无。
    返回：无。
    异常：两者相同或互为子类时断言失败。
    副作用：无。
    """
    errors = importlib.import_module("stockgroup.errors")
    assert errors.UsageError is not errors.GateFailure, (
        "UsageError 与 GateFailure 不得是同一个类"
    )
    assert not issubclass(errors.UsageError, errors.GateFailure), (
        "UsageError 不得是 GateFailure 的子类"
    )
    assert not issubclass(errors.GateFailure, errors.UsageError), (
        "GateFailure 不得是 UsageError 的子类"
    )

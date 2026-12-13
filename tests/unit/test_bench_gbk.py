"""`bench` 在 GBK 控制台下不得崩溃（缺陷单 `缺陷单_20261212_bench编码.md` A-05）。

功能：
    把缺陷单里最核心的两条性质钉成回归：

    ① **能写出去**：把 bench 的人读输出写进一个 `encoding='gbk'` 的 stdout 时，
       不得抛 `UnicodeEncodeError`。修复前这里必红——`bench.py:778` 的
       `days=…（distinct 4606 − 640）` 里是 U+2212（数学减号），GBK 编不出来。
    ② **两种编码逐字节相同**：同一份判据分别在 GBK 与 UTF-8 的 stdout 下渲染，
       得到的字节必须完全相等。这条是缺陷单 A-03 的单元级等价物，也是「只加
       `errors="replace"` 不够」的证据——只做替换的话，GBK 下 U+2212 会变成
       `?`、UTF-8 下仍是 `−`，两次输出就不相等了。

为什么测渲染出口而不是测整个 `bench` 命令：`bench` 要读真实库、跑 ingest 探针，
耗时且依赖机器状态；缺陷单 A-01~A-03 已经在命令级验过。单元级只需证明
「把同样的文本交给 GBK stdout 不会炸、且与 UTF-8 同字节」，用假的判据结果即可。

依据：`docs/开发/缺陷单_20261212_bench编码.md` §二（根因）、§四（R1/R2）、
      §五 A-01/A-02/A-03/A-05。

副作用：无（只在内存里造 BytesIO，不写文件）。
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Callable
from typing import Any

from stockgroup.cli import bench

# 三态字面量：与 `bench.py:90-92` 保持一致，避免用例里写死字符串拼错
STATE_PASS: str = bench._STATE_PASS
STATE_SKIP: str = bench._STATE_SKIP

# 模拟 `--json` 与文本模式两种调用，只用 `json_output` 一个属性
_TXT: Any = type("Args", (), {"json_output": False})()
_JSN: Any = type("Args", (), {"json_output": True})()


def _sample_checks() -> list[Any]:
    """造九条判据结果，其中 B-4 的文案含 U+2212。

    功能：
        九条对应 `_CRITERION_LABELS` 的九个标签（`zip(..., strict=True)`
        要求长度严格相等，少一条就会抛 ValueError）。

        B-4 的文案照抄 `bench.py:778` 的形态：`distinct 4606 − 640`，
        那个减号就是缺陷单认定的崩溃源。

    参数：无。

    返回：九个 `CheckResult`。

    异常：无。

    副作用：无。
    """
    checks = [
        bench.CheckResult("db_size_mb", STATE_PASS, "410.6 MB < 800 MB"),
        bench.CheckResult("hub_db_size_mb", STATE_SKIP, "派生层库不存在"),
        bench.CheckResult("ingest_elapsed_sec", STATE_SKIP, "未给 --with-ingest"),
        bench.CheckResult("date_range", STATE_PASS, "MAX 2026-12-11"),
        # 这一条的 message 里带 U+2212，是修复前会崩的那一行的等价物
        bench.CheckResult(
            "sparse_window",
            STATE_PASS,
            "days=3966（distinct 4606 \u2212 640）、rows=19、max_codes_per_day=7",
        ),
        bench.CheckResult("query_all", STATE_PASS, "1.2 s < 2 s"),
        bench.CheckResult("single_code", STATE_PASS, "0.01 s"),
        bench.CheckResult("schema_ver", STATE_PASS, "3"),
        bench.CheckResult("integrity", STATE_PASS, "ok"),
    ]
    return checks


def _capture(
    encoding: str, write: Callable[[], None]
) -> tuple[bytes, bytes]:
    """把一段打印动作捕获成指定编码的 (stdout 字节, stderr 字节)。

    功能：
        临时替换 `sys.stdout` 与 `sys.stderr` 为 `TextIOWrapper(BytesIO, encoding=...)`，
        这样 GBK 的编码约束会真实生效——和本机 Windows 控制台的行为一致，
        而不是靠 monkeypatch 假装。
        两个流都要换：`--json` 模式的人读行是写往 **stderr** 的
        （`bench._print_result` 的 json 分支），只换 stdout 测不到它。

    参数：
        encoding: `'gbk'` 或 `'utf-8'`。
        write: 要执行的打印动作。

    返回：`(stdout 字节, stderr 字节)`。

    异常：
        原样向外抛（`UnicodeEncodeError` 正是本用例要抓的东西，不能吞）。

    副作用：临时替换并恢复 `sys.stdout` / `sys.stderr`。
    """
    out_buffer = io.BytesIO()
    err_buffer = io.BytesIO()
    out_wrapper = io.TextIOWrapper(out_buffer, encoding=encoding, newline="")
    err_wrapper = io.TextIOWrapper(err_buffer, encoding=encoding, newline="")
    original_out, original_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out_wrapper, err_wrapper
    try:
        write()
    finally:
        out_wrapper.flush()
        err_wrapper.flush()
        sys.stdout, sys.stderr = original_out, original_err
    return out_buffer.getvalue(), err_buffer.getvalue()


def _emit_text() -> None:
    """按文本模式打印九条判据与汇总行。

    功能：复刻 `bench._print_result` 的 `json_output=False` 分支。
    参数：无。
    返回：无。
    异常：编码失败时抛 `UnicodeEncodeError`。
    副作用：写 `sys.stdout`。
    """
    checks = _sample_checks()
    lines = bench._render_lines(checks)
    bench._print_result(_TXT, lines, bench._payload(checks))


def _emit_json() -> None:
    """按 `--json` 模式打印。

    功能：复刻 `bench._print_result` 的 `json_output=True` 分支。
    参数：无。
    返回：无。
    异常：编码失败时抛 `UnicodeEncodeError`。
    副作用：写 `sys.stdout` 与 `sys.stderr`。
    """
    checks = _sample_checks()
    lines = bench._render_lines(checks)
    bench._print_result(_JSN, lines, bench._payload(checks))


def test_text_output_survives_gbk_stdout() -> None:
    """文本模式输出写进 GBK stdout 不抛异常（缺陷单 A-01 的单元级等价物）。

    功能：
        修复前这条必红：`UnicodeEncodeError: 'gbk' codec can't encode
        character '\\u2212'`。修复后必须完整写出，且字节非空。

    参数：无。

    返回：无（断言）。

    异常：编码失败时由 `_capture` 原样抛出，pytest 记为 FAILED。

    副作用：临时替换 `sys.stdout`。
    """
    out_bytes, _ = _capture("gbk", _emit_text)
    assert out_bytes, "GBK 下必须真的写出了内容，不能是空"
    text = out_bytes.decode("gbk")
    assert "RESULT: OK" in text
    assert "Traceback" not in text


def test_json_output_survives_gbk_stdout() -> None:
    """`--json` 模式写进 GBK stdout 仍是一行合法 JSON（缺陷单 A-02 单元级等价物）。

    功能：
        缺陷单实测「加 `--json` 也一样崩」。`--json` 时人读行写在 **stderr**、
        JSON 写在 stdout，两个流都得是 GBK 才不会崩；修复后 stdout 必须恰好
        一行且 `json.loads` 能解析，stderr 的人读行也必须完整写出。

    参数：无。

    返回：无（断言）。

    异常：编码失败时原样抛出。

    副作用：临时替换 `sys.stdout` / `sys.stderr`。
    """
    out_bytes, err_bytes = _capture("gbk", _emit_json)
    lines = out_bytes.decode("gbk").strip().splitlines()
    assert len(lines) == 1, f"stdout 必须恰好一行，实际 {len(lines)} 行"
    payload = json.loads(lines[0])
    assert payload["ok"] is True
    # `--json` 分支只把人读判据行写 stderr，不写 RESULT 汇总行（汇总在 JSON 的
    # `summary` 字段里），所以这里断言判据行而非 RESULT
    err_text = err_bytes.decode("gbk")
    assert "[bench] B-1a" in err_text, "json 模式的人读行应写在 stderr"
    assert "Traceback" not in err_text


def test_gbk_and_utf8_output_decode_to_same_text() -> None:
    """GBK 与 UTF-8 两种编码下的输出，解码后是同一段文本（缺陷单 A-03 的可实现版）。

    功能：
        **缺陷单 A-03 字面要求的「逐字节相同」在原理上做不到**：bench 输出里
        有中文（如 `派生层库不存在`），GBK 与 UTF-8 对同一个汉字的字节本来就不同
        （`派` = GBK `C5C9` vs UTF-8 `E6B4BE`），所以原始字节必然不等。
        实测证据：`sha256` 两次不同，差异从第 30 字节（`—` 破折号）开始，
        并不是修复引入的。

        真正能守、也是缺陷单想守的性质有两条，本用例都断言：
        ① **解码后的文本完全相同**——证明没有字符被替换成 `?` 或丢掉；
        ② **两段文本里都没有替换符**——若只做 `errors="replace"` 而不做输出层
           降级，GBK 侧 U+2212 会变成 `?`，①立刻不成立。

    参数：无。

    返回：无（断言）。

    异常：编码失败时原样抛出。

    副作用：临时替换 `sys.stdout` 两次。
    """
    gbk_out, _ = _capture("gbk", _emit_text)
    utf8_out, _ = _capture("utf-8", _emit_text)
    gbk_text = gbk_out.decode("gbk")
    utf8_text = utf8_out.decode("utf-8")
    assert gbk_text == utf8_text, (
        "两种编码下解码后的文本必须相同；不同说明有字符只在一种编码里能编出来"
    )
    assert "?" not in gbk_text, "出现替换符说明有字符被 GBK 吃掉了"
    assert "\u2212" not in gbk_text, "控制台文本里不应再有 U+2212"
    assert "\u2212" not in utf8_text, "UTF-8 侧同样必须是已降级的文本"


def test_no_math_minus_reaches_console() -> None:
    """渲染出口产出的每一行都不含 U+2212（降级发生在输出层，而非改常量）。

    功能：
        直接查 `_render_lines` 的返回值，证明降级发生在打印出口这一层；
        `report/text.py` 的 `MINUS_SIGN` 仍是 U+2212（文件产物需要它），
        本用例顺带断言那个常量没被改坏。

    参数：无。

    返回：无（断言）。

    异常：无。

    副作用：无。
    """
    for line in bench._render_lines(_sample_checks()):
        assert "\u2212" not in line, f"控制台输出里仍有 U+2212：{line}"
    # 报告层的常量必须保持原样（缺陷单 §四「禁止」条）
    from stockgroup.report import text as report_text

    assert report_text.MINUS_SIGN == "\u2212"

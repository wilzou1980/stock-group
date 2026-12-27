"""`report` 子命令的落盘与自证部分：文件指纹、文本写盘、JSON 产物拼装。

功能：
    把「写出去的东西怎么证明是对的」这套逻辑从 `report_run.py` 里拆出来，
    一是守住 `plan.md` Q-23 的单文件 600 行上限，二是让落盘口径集中一处：
    换行符、编码、行数怎么数、md5 怎么算，都只在这里定义一次。

    拆分的另一层原因：`copies_md5` 这项自检比的就是本模块算出来的两份指纹，
    谁算、怎么算和「拿什么比」放在同一篇里，改错的可能性小一些。

参数：无。
返回：各函数按下方 `返回` 段。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from stockgroup.cli.schema import _display_path
from stockgroup.errors import DataMissingError

# 两个 `_最新` 镜像的文件名：镜像名不带日期，不能由日期拼出来
MIRROR_BRIEF: str = "复盘简报_最新.md"
MIRROR_WECHAT: str = "微信待推送_复盘_最新.txt"


def product_names(as_of_compact: str) -> dict[str, str]:
    """给出当日四份产物与筛选摘要的文件名。

    功能：文件名规则取自 `csv-contracts.md` 的产物命名（日期用紧凑格式，
        与 `data-model.md` 的目录树一致）。集中一处，避免多处各拼一遍拼错。

    参数：
        as_of_compact: 交易日 `YYYYMMDD`。

    返回：键 `brief` / `wechat` / `mail_html` / `detail_csv` / `screen_json` 的字典。

    异常：无。

    副作用：无。
    """
    return {
        "brief": f"复盘简报_{as_of_compact}.md",
        "wechat": f"微信待推送_复盘_{as_of_compact}.txt",
        "mail_html": f"邮件_{as_of_compact}.html",
        "detail_csv": f"全量明细_{as_of_compact}.csv",
        "screen_json": f"screen_{as_of_compact}.json",
    }


def write_text(path: Path, text: str) -> None:
    """把文本按 UTF-8 无 BOM、LF 换行写盘。

    功能：产物必须逐字节可复现（md5 自证与「连跑两次一致」都依赖这点），
        所以固定 `newline="\\n"`——**不让 Python 在 Windows 上替我们翻成 CRLF**
        （那会让同一份内容在不同机器上 md5 不同，仓库也没设 `core.autocrlf`）。

    参数：
        path: 目标路径；父目录由本函数创建。
        text: 全文。

    返回：无。

    异常：
        `OSError`: 目录建不出来或文件写不进。

    副作用：建父目录；覆盖写该文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def file_stats(path: Path) -> tuple[int, int, str]:
    """取一个文件的（字节数, 行数, md5）。

    功能：契约要求每份产物自证三项。行数按 `\\n` 计（产物恒以换行结尾，
        故 `count` 结果就是逻辑行数）；md5 用二进制读，不受换行翻译影响。

    参数：
        path: 文件路径。

    返回：(字节数, 行数, 32 位十六进制小写 md5)。

    异常：
        `OSError`: 文件读不动（本函数在产物刚写完时调用，读不动属真异常，不该吞）。

    副作用：只读。
    """
    data = path.read_bytes()
    return len(data), data.count(b"\n"), hashlib.md5(data).hexdigest()


def md5_of(path: Path) -> str:
    """只取一个文件的 md5。

    功能：`copies_md5` 自检只需要哈希，不必再数行数。单独留一个函数是为了
        让失败原因里能直接点名是哪一份读不动。

    参数：
        path: 文件路径。

    返回：32 位十六进制小写 md5。

    异常：
        `OSError`: 文件读不动。

    副作用：只读。
    """
    return hashlib.md5(path.read_bytes()).hexdigest()


def check_copies_md5(first: Path, second: Path) -> str:
    """自检项 `copies_md5`：微信版两份副本的 md5 是否一致。

    功能：两份都真读一遍算 md5，任一读不动即写原因。**不做「写了就算过」**——
        镜像写失败时文件可能只有半截，md5 不等会当场暴露。

    参数：
        first: 当日份路径。
        second: `_最新` 镜像路径。

    返回：`"OK"` 或失败原因（中文，含两边的 md5 或读盘错误）。

    异常：无（读盘错误已转成原因字符串）。

    副作用：只读两个文件。
    """
    try:
        left = md5_of(first)
        right = md5_of(second)
    except OSError as exc:
        return f"副本读不动：{exc}"
    if left != right:
        return f"两副本 md5 不等：当日份 {left} ≠ 镜像 {right}"
    return "OK"


def load_json_object(path: Path, label: str) -> dict[str, Any]:
    """读一个 JSON 产物并把缺失或损坏翻成「数据没到」。

    功能：`screen_<d>.json` 不在说明 `screen` 没跑；解析失败说明文件写坏了。
        两种都属退出码 3 的「数据缺失」，不是「数据在但不对」，所以统一翻成
        `DataMissingError` 而不是 `GateFailure`。

    参数：
        path: JSON 路径。
        label: 中文标签，仅用于报错文案。

    返回：解析后的字典。

    异常：
        `DataMissingError`: 文件不存在、解析失败、或顶层不是对象。

    副作用：只读一个文件。
    """
    if not path.is_file():
        raise DataMissingError(f"缺{label}：{_display_path(path)}，请先跑对应子命令")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DataMissingError(
            f"{label}解析失败：{_display_path(path)}：{exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise DataMissingError(f"{label}顶层不是对象：{_display_path(path)}")
    return payload


def outputs_payload(
    names: dict[str, str],
    out_dir: Path,
    stats: dict[str, tuple[int, int, str]],
) -> list[dict[str, Any]]:
    """组装 `--json` 的 `outputs` 数组（四份产物，顺序与 stdout 五行一致）。

    功能：每项 `{"name","path","bytes","lines","md5"}`，逐字照
        `cli-contracts.md` 的字段表。

    参数：
        names: `product_names()` 的结果。
        out_dir: 当日产物目录。
        stats: 键为 `brief`/`wechat`/`html`/`detail` 的 (字节数, 行数, md5)。

    返回：四个字典的列表。

    异常：无。

    副作用：无。
    """
    pairs = (
        ("brief", "复盘简报", names["brief"]),
        ("wechat", "微信待推送", names["wechat"]),
        ("html", "邮件", names["mail_html"]),
        ("detail", "全量明细", names["detail_csv"]),
    )
    result: list[dict[str, Any]] = []
    for key, label, file_name in pairs:
        byte_count, line_count, digest = stats[key]
        result.append(
            {
                "name": label,
                "path": _display_path(out_dir / file_name),
                "bytes": byte_count,
                "lines": line_count,
                "md5": digest,
            }
        )
    return result


def proof_line(label: str, file_name: str, stats: tuple[int, int, str]) -> str:
    """拼一行产物自证（字节数 + 行数 + md5）。

    功能：固定形态 `[report] <文件>  <B> B <n> lines md5=<hex>`（`cli-contracts.md`
        的命令 8 自证段）。标签后面补四个空格对齐，让五行的数字列能竖着看。

    参数：
        label: 中文标签。
        file_name: 文件名。
        stats: (字节数, 行数, md5)。

    返回：一行文本。

    异常：无。

    副作用：无。
    """
    byte_count, line_count, digest = stats
    return f"[report] {label}{' ' * 4}{file_name}  {byte_count} B {line_count} lines md5={digest}"


def generated_at() -> str:
    """给出报告生成时刻的本地时间文本。

    功能：给人看的时刻，带显式偏移，避免读者误以为是 UTC——库里存的是 UTC
        （`config.DATETIME_FORMAT_UTC`），但简报正文写的是「本机几点生成的」。

    参数：无。

    返回：形如 `2026-12-12 04:10:33 +08:00` 的文本。

    异常：无。

    副作用：无。
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " +08:00"


__all__ = [
    "MIRROR_BRIEF",
    "MIRROR_WECHAT",
    "check_copies_md5",
    "file_stats",
    "generated_at",
    "load_json_object",
    "md5_of",
    "outputs_payload",
    "product_names",
    "proof_line",
    "write_text",
]

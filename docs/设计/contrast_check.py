#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stockgroup UI 对比度实测（WCAG 2.1 相对亮度法）
用法： python contrast_check.py [tokens.css 路径]
只依赖标准库；从 tokens.css 解析 --变量（含 var() 递归），逐组计算前景/背景对比度。
阈值：正文(含 <18.66px 粗体、<24px 常规) 4.5:1；大字(>=18.66px 粗体 或 >=24px) 3.0:1。
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKENS = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "tokens.css"
text = TOKENS.read_text(encoding="utf-8")

# 只取第一个定义（:root），避免 @media dark 覆盖影响浅色模式实测
vars: dict[str, str] = {}
for m in re.finditer(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", text):
    vars.setdefault(m.group(1), m.group(2).strip())


def resolve(val: str, depth: int = 0) -> str:
    if depth > 12:
        return val
    return re.sub(
        r"var\((--[a-z0-9-]+)\)",
        lambda mm: resolve(vars.get(mm.group(1), mm.group(1)), depth + 1),
        val,
    ).strip()


def hex2rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def rgb(token: str) -> tuple[int, int, int]:
    if not token.startswith("--"):
        token = "--" + token
    v = resolve(vars[token])
    m = re.search(r"#[0-9a-fA-F]{3,8}", v)
    if not m:
        raise ValueError(f"{token} -> {v!r} 不是颜色")
    return hex2rgb(m.group(0))


def lum(c: tuple[int, int, int]) -> float:
    out = []
    for x in c:
        s = x / 255
        out.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    a, b = lum(fg), lum(bg)
    if a < b:
        a, b = b, a
    return (a + 0.05) / (b + 0.05)


# (用途, 前景 token, 背景 token, 阈值, 字号类别)
CASES = [
    ("正文 body",              "fg-default", "bg-canvas",   4.5, "16px 常规"),
    ("正文 on 白底",            "fg-default", "bg-surface",  4.5, "16px 常规"),
    ("标题 h1/h2",             "fg-strong",  "bg-canvas",   4.5, "24/32px 粗体"),
    ("表格正文",               "fg-default", "bg-canvas",   4.5, "14px"),
    ("表头/次要标签",           "fg-muted",   "bg-canvas",   4.5, "12px"),
    ("表头 on 白底",            "fg-muted",   "bg-surface",  4.5, "12px"),
    ("脚注/.cell-sub",         "fg-subtle",  "bg-canvas",   4.5, "12px"),
    ("主按钮文字",             "fg-on-primary", "primary-600", 4.5, "14px 粗体"),
    ("导航反白文字",           "fg-on-inverse", "bg-inverse", 4.5, "16px"),
    ("导航链接",               "neutral-200", "bg-inverse", 4.5, "14px"),
    ("导航小标题",             "neutral-400", "bg-inverse", 4.5, "12px"),
    ("导航页脚",               "neutral-400", "bg-inverse", 4.5, "12px"),
    ("导航序号",               "neutral-400", "bg-inverse", 4.5, "12px"),
    ("导航选中项",             "neutral-50",  "neutral-800", 4.5, "14px 粗体"),
    ("导航选中序号",           "primary-300", "neutral-800", 4.5, "12px"),
    ("上涨数字",               "up-500",     "bg-canvas",   4.5, "14px"),
    ("下跌数字",               "down-500",   "bg-canvas",   4.5, "14px"),
    ("A档徽标",                "up-700",     "up-100",      4.5, "12px 粗体"),
    ("B档徽标",                "warning-800", "warning-100", 4.5, "12px 粗体"),
    ("C档徽标",                "neutral-700", "neutral-100", 4.5, "12px 粗体"),
    ("D档徽标",                "neutral-600", "neutral-50",  4.5, "12px 粗体"),
    ("full徽标",               "success-800", "success-100", 4.5, "12px 粗体"),
    ("lite徽标",               "warning-800", "warning-100", 4.5, "12px 粗体"),
    ("none徽标",               "neutral-600", "neutral-100", 4.5, "12px 粗体"),
    ("live徽标",               "primary-800", "primary-100", 4.5, "12px 粗体"),
    ("info提示条",             "info-800",   "info-50",     4.5, "14px"),
    ("warning提示条",          "warning-800", "warning-50",  4.5, "14px"),
    ("error提示条",            "error-800",  "error-50",    4.5, "14px"),
    ("ok提示条",               "success-800", "success-50",  4.5, "14px"),
    ("演示数据横幅文字",       "warning-900", "warning-100", 4.5, "12px"),
    ("演示数据横幅标签",       "fg-on-primary", "warning-600", 4.5, "12px 粗体"),
    ("关键指标数值(大字)",     "fg-strong",  "bg-canvas",   3.0, "32px 粗体"),
    ("账户总资产(大字)",       "fg-strong",  "bg-canvas",   3.0, "40px 粗体"),
    ("上涨指标(大字)",         "up-500",     "bg-canvas",   3.0, "32px 粗体"),
    ("下跌指标(大字)",         "down-500",   "bg-canvas",   3.0, "32px 粗体"),
    # ---- v2.0 新增：12-07 离场语义徽标（Q-27/36/37/38、Q-33/35）----
    ("主动止损徽标",           "exit-stoploss-fg",   "exit-stoploss-bg",   4.5, "12px 粗体"),
    ("吊灯离场徽标",           "exit-chandelier-fg", "exit-chandelier-bg", 4.5, "12px 粗体"),
    ("ST强制徽标",             "exit-force-fg",      "exit-force-bg",      4.5, "12px 粗体"),
    ("逻辑失效徽标",           "exit-logic-fg",      "exit-logic-bg",      4.5, "12px 粗体"),
    ("真止盈徽标",             "exit-takeprofit-fg", "exit-takeprofit-bg", 4.5, "12px 粗体"),
    ("禁买错位标记",           "ban-mark-fg",        "ban-mark-bg",        4.5, "12px 粗体"),
    ("leftlong批次徽标",       "batch-fg",           "batch-bg",           4.5, "12px 粗体"),
    ("当日收盘价成交标记",     "sameday-fg",         "sameday-bg",         4.5, "12px 粗体"),
    # ---- v3.0 新增：首页「启动复盘」弹窗四态 + 结果区空态 ----
    ("启动按钮文字",           "fg-on-primary", "primary-600",           4.5, "16px 粗体"),
    ("空闲徽标 idle",          "neutral-700",   "neutral-100",           4.5, "12px 粗体"),
    ("进行中徽标 running",     "info-800",      "info-100",              4.5, "12px 粗体"),
    ("完成徽标 done",          "success-800",   "success-100",           4.5, "12px 粗体"),
    ("失败徽标 fail",          "error-800",     "error-100",             4.5, "12px 粗体"),
    ("运行提示条",             "warning-800",   "warning-100",           4.5, "12px"),
    ("错误原文",               "error-800",     "error-50",              4.5, "12px"),
    ("空态标题 on 白底",       "fg-strong",     "bg-surface",            4.5, "18px 粗体"),
    ("空态正文 on 白底",       "fg-muted",      "bg-surface",            4.5, "14px"),
    # ---- W67 新增：七步五态徽标 + 两分支提示条（契约 §9.1）----
    ("PENDING徽标",            "neutral-700",   "neutral-100",           4.5, "12px 粗体"),
    ("RUNNING徽标",            "info-800",      "info-100",              4.5, "12px 粗体"),
    ("OK徽标",                 "success-800",   "success-100",           4.5, "12px 粗体"),
    ("FAIL徽标",               "error-800",     "error-100",             4.5, "12px 粗体"),
    ("SKIP徽标(灰虚线)",       "neutral-700",   "neutral-100",           4.5, "12px 粗体"),
    ("data_missing提示条",     "warning-800",   "warning-50",            4.5, "14px"),
    ("疑似中断提示条",         "info-800",      "info-50",               4.5, "14px"),
    ("未运行提示条",           "neutral-700",   "neutral-50",            4.5, "14px"),
    ("进度来源脚注",           "fg-subtle",     "bg-surface",            4.5, "12px"),
]

print(f"tokens: {TOKENS}")
print(f"{'用途':<22} {'前景':<16} {'背景':<16} {'实测':>6}  {'阈值':>4}  判定")
print("-" * 82)
fails = []
for name, fg_t, bg_t, thr, size in CASES:
    r = ratio(rgb(fg_t), rgb(bg_t))
    ok = r >= thr
    flag = "PASS" if ok else "FAIL"
    if not ok:
        fails.append((name, fg_t, bg_t, r, thr))
    print(f"{name:<22} {fg_t:<16} {bg_t:<16} {r:>5.2f}:1 {thr:>4.1f}  {flag}  ({size})")

print("-" * 82)
print(f"共 {len(CASES)} 组，通过 {len(CASES)-len(fails)} 组，失败 {len(fails)} 组")
if fails:
    print("失败明细（需加深前景或提亮背景后重测）：")
    for name, fg, bg, r, thr in fails:
        print(f"  - {name}: {fg} on {bg} = {r:.2f}:1 < {thr}")
sys.exit(1 if fails else 0)

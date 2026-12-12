"""报告层：把上游算好的数装配成四份产物。

功能：
    本包只做「装配与渲染」，五件事分别落在五个模块：
    ①`model` —— 中间结构，报告要的每个数先算在这里，金额一律整数分；
    ②`brief` —— 复盘简报 md 第一~五节渲染与十节编排；
    ③`brief_sections` —— 复盘简报 md 第六~十节渲染；
    ④`wechat` —— 微信 txt 终稿（只含三交易员每人四项，多一项算违约）；
    ⑤`mail` —— 邮件 html 生成与 `mail.log` 落账。

    **本包一个字节都不连库、不读 CSV**：`plan.md:212` 的硬规则是
    `stockgroup/report/` 下不得出现 `sqlite3` 与 `csv` 两个模块的导入语句。
    四份产物要的数全部由上游（`screen` / `traders` / `account`）算好后传进来，
    这里只做纯数据变换与字符串拼接——取数与写盘归 `cli/report_run.py`。

参数：无。
返回：无。
异常：无（导入本包不产生副作用）。
副作用：无（导入时不建目录、不读写文件）。

依据：`specs/001-stockgroup-pipeline/contracts/cli-contracts.md` 命令 8 与 §8.1、
      `plan.md:197`（模板只渲染、不含算式）、`plan.md:212`（禁 sqlite3 / csv）。
"""

from __future__ import annotations

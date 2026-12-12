"""UI 视图层（只读本机看板）。

功能：对外暴露 `create_server`，供 `python -m stockgroup ui` 与测试共用。
参数：无（模块级常量见 `server` 与 `sources`）。
返回：无。
异常：无（导入期不读库、不起服务）。
副作用：无（导入期只解析常量）。

依据：`.specify/memory/constitution.md` 第五条 v1.2（UI 判据）。
"""

from __future__ import annotations

__all__ = ["DEFAULT_HOST", "DEFAULT_PORT"]

# 绑定地址恒为回环，出现 0.0.0.0 即违反宪章第五条 3③
DEFAULT_HOST: str = "127.0.0.1"

# 默认端口：与 data_hub / Wind 等既有服务不冲突的本地高位端口
DEFAULT_PORT: int = 8765

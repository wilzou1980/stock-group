"""开发工具引导脚本：把 pytest / ruff / mypy 装进 vendor/ 目录。

为什么需要它：
    规范 v1.1 的 3.2-2 要求过 ruff/mypy，3.2-12 要求测试用 pytest。
    但本机 `pip` 不可用——实测 `pip install`/`pip download` 一律在索引解析阶段
    报 `ERROR: Could not find a version that satisfies the requirement ... (from
    versions: none)`，换 pypi.org 则 `ssl.c:993: The handshake operation timed
    out`；`python -m venv` 也因 ensurepip 的 `PermissionError: [WinError 5]`
    失败。而 `urllib.request` 直连镜像站是通的（HTTP 200）。

    所以本脚本绕开 pip：直接抓 wheel、用 `zipfile` 解压到 vendor/，运行时靠
    `PYTHONPATH=./vendor` 让解释器找到它们。不往系统装任何东西，不建 venv。

用法：
    <python> tools/vendor_bootstrap.py            # 抓齐并解压
    <python> tools/vendor_bootstrap.py --offline  # 只用已有 wheels/，不联网

产物：
    vendor/               解压后的包目录（不进版本库，见 .gitignore）
    wheels/               下载的 wheel 缓存（不进版本库）

副作用：
    写文件到 vendor/ 与 wheels/；联网下载 wheel（可用 --offline 关闭）；
    不修改系统环境、不写注册表、不装到 site-packages。

退出码：
    0 表示全部就绪并已用 `-m <模块> --version` 验证；
    1 表示有包缺失或验证失败。
"""

import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urljoin

# Windows 控制台默认 GBK，直接打印中文会乱码；在任何输出前切到 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# 镜像站 simple 索引根地址
MIRROR_INDEX: str = "https://pypi.tuna.tsinghua.edu.cn/simple"

# 仓库根目录（本脚本在 tools/ 下，故父目录的父目录）
REPOSITORY_ROOT: Path = Path(__file__).resolve().parent.parent

# wheel 缓存目录
WHEEL_DIR: Path = REPOSITORY_ROOT / "wheels"

# 解压目标目录
VENDOR_DIR: Path = REPOSITORY_ROOT / "vendor"

# 每个包的平台兼容子串：任一命中即视为可装到本机（Windows x64 / CPython 3.12）。
# 注意这里表达的是「平台兼容性」，不是「优先级」——选择版本一律交给版本号排序。
PURE_PYTHON: tuple[str, ...] = ("py3-none-any",)
WIN_CP312: tuple[str, ...] = (
    "cp312-cp312-win_amd64",
    "cp39-abi3-win_amd64",
    "py3-none-any",
)
WIN_EXE: tuple[str, ...] = ("py3-none-win_amd64",)

PACKAGE_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # --- pytest 及运行时依赖（五个，缺一不可，见 research.md R-04） ---
    ("iniconfig", PURE_PYTHON),
    ("packaging", PURE_PYTHON),
    ("pluggy", PURE_PYTHON),
    ("pygments", PURE_PYTHON),
    ("pytest", PURE_PYTHON),
    # --- ruff：wheel 内是编译好的 exe，落在 `ruff-<ver>.data/scripts/` ---
    ("ruff", WIN_EXE),
    # --- mypy 2.4.1 的 METADATA 声明：typing_extensions / mypy_extensions /
    #     pathspec / librt>=0.16.0 / ast-serialize<1.0.0,>=0.12.1 ---
    ("typing_extensions", PURE_PYTHON),
    ("mypy_extensions", PURE_PYTHON),
    ("pathspec", PURE_PYTHON),
    ("librt", WIN_CP312),
    ("ast_serialize", WIN_CP312),
    ("mypy", ("cp312-cp312-win_amd64", "py3-none-any")),
)

# 安装后用于自检的模块名与展示名。二进制包（ruff）单独走 exe 验证，
# 不进这张表——`python -m ruff` 找不到 exe 会抛 RuffNotFound。
VERIFY_MODULES: tuple[tuple[str, str], ...] = (
    ("pytest", "pytest"),
    ("mypy", "mypy"),
)


def fetch_index_page(package: str) -> str:
    """取一个包的 simple 索引页 HTML。

    Args:
        package: PyPI 包名，如 `pytest`。

    Returns:
        索引页 HTML 文本；网络失败时抛 RuntimeError。

    Raises:
        RuntimeError: 无法访问镜像站或返回非 200。

    副作用：
        发起一次 HTTPS GET 请求。
    """
    url = f"{MIRROR_INDEX}/{package}/"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as err:
        raise RuntimeError(f"访问镜像站失败 {url}: {err}") from err


def split_version(wheel_name: str) -> tuple[tuple[int, ...], bool]:
    """把 wheel 文件名的版本段解析成（可比较元组，是否预发布）。

    **预发布标记必须先剥离再取数字**：`4.16.0rc2` 若直接抽数字会得到
    `(4,16,2)`，比稳定版 `4.16.0` 的 `(4,16,0)` 还大，于是会挑中 rc 版
    （实测踩到：`typing_extensions 4.16.0rc2`）。正确做法是先砍掉
    `rc/a/b/dev` 及其后的内容，只对 release 段取数字。

    Args:
        wheel_name: wheel 文件名，形如 `mypy-2.4.1-cp312-…whl`。

    Returns:
        第一项是 release 段各数字组成的元组，第二项表示是否为预发布。

    Raises:
        无。

    副作用：
        无。
    """
    parts = wheel_name.split("-")
    if len(parts) < 2:
        return (0,), False
    raw = parts[1]
    lowered = raw.lower()
    is_prerelease = bool(re.search(r"(rc|a|b|dev)\d*$", lowered))
    release = re.split(r"(rc|a|b|dev)\d*$", lowered, maxsplit=1)[0]
    numbers: list[int] = []
    for chunk in release.split("."):
        digits = "".join(char for char in chunk if char.isdigit())
        numbers.append(int(digits) if digits else 0)
    return tuple(numbers) if numbers else (0,), is_prerelease


def pick_wheel_url(page_html: str, page_url: str, accepts: tuple[str, ...]) -> str:
    """从索引页里挑出平台可用、稳定版最新的 wheel 绝对链接。

    链接在 simple 页里多是相对路径（形如 `../../packages/ab/cd/xx.whl`），
    必须用 urljoin 补全，否则会得到 `unknown url type`。

    **两条排序陷阱，都实测踩过，务必保留这段实现**：
        1. 不能按完整 URL 字符串排序 —— 链接里带哈希分片目录（`packages/ab/cd/…`），
           字符串序由哈希决定而非版本号，实测会挑到 `iniconfig 2.0.0` 而非 `2.3.1`。
        2. 不能「先按 py3-none-any 过滤」—— 很多包早期版本才是纯 Python，
           较新版本改成了编译扩展，实测会把 `ast-serialize` 挑成 `0.0.1`
           而不是 `0.13.1`（而 mypy 的 METADATA 要求 `>=0.12.1`，装 0.0.1 是坏的）。
           正确做法：先按「平台兼容」过滤（accepts 里任一子串命中即可），
           再在候选里取版本号最大的稳定版。

    Args:
        page_html: 索引页 HTML 文本。
        page_url: 该索引页的绝对地址，用于补全相对链接。
        accepts: 平台兼容的文件名子串列表，任一命中即视为可用。

    Returns:
        选中的 wheel 绝对链接；无候选时抛 RuntimeError。

    Raises:
        RuntimeError: 页内没有平台兼容的 .whl 候选。

    副作用：
        无。
    """
    raw_links = re.findall(r'href="([^"#]+)', page_html)
    absolute = [urljoin(page_url, item) for item in raw_links]
    wheels = [item for item in absolute if item.endswith(".whl")]
    compatible = [
        item
        for item in wheels
        if any(fragment in item.rsplit("/", 1)[-1] for fragment in accepts)
    ]
    if not compatible:
        compatible = wheels
    if not compatible:
        raise RuntimeError("索引页里没有 .whl 候选")

    def sort_key(url: str) -> tuple[tuple[int, ...], bool]:
        """把候选 wheel 转成可比较的排序键。

        Args:
            url: wheel 的绝对地址。

        Returns:
            （release 版本元组，是否稳定版）二元组；稳定版排在预发布之后。

        Raises:
            无。

        副作用：
            无。
        """
        version, is_prerelease = split_version(url.rsplit("/", 1)[-1])
        # 稳定版优先（True 排在后面），再比版本号
        return version, not is_prerelease

    return max(compatible, key=sort_key)


def download_wheel(url: str, target_dir: Path) -> Path:
    """下载一个 wheel 到缓存目录；已存在则跳过下载。

    Args:
        url: wheel 的绝对地址。
        target_dir: 缓存目录，不存在时自动创建。

    Returns:
        本地 wheel 文件路径。

    Raises:
        RuntimeError: 下载失败。

    副作用：
        写一个文件到 target_dir；发起一次 HTTPS GET。
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    destination = target_dir / url.rsplit("/", 1)[-1]
    if destination.is_file() and destination.stat().st_size > 0:
        return destination
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            payload = response.read()
    except (urllib.error.URLError, OSError) as err:
        raise RuntimeError(f"下载失败 {url}: {err}") from err
    destination.write_bytes(payload)
    return destination


def extract_wheel(wheel_path: Path, vendor_dir: Path) -> None:
    """把一个 wheel 解压进 vendor 目录。

    wheel 本质是 zip，直接解压即可被 Python 当成普通包目录导入。

    Args:
        wheel_path: 本地 wheel 文件。
        vendor_dir: 解压目标根目录。

    Returns:
        无。

    Raises:
        RuntimeError: 压缩包损坏或含非法成员。

    副作用：
        在 vendor_dir 下写文件，可能覆盖同名旧文件。
    """
    vendor_dir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(wheel_path) as archive:
            names = archive.namelist()
            if not names:
                raise RuntimeError(f"空压缩包: {wheel_path.name}")
            archive.extractall(vendor_dir)
    except zipfile.BadZipFile as err:
        raise RuntimeError(f"wheel 损坏 {wheel_path.name}: {err}") from err


def normalize_index_name(package: str) -> str:
    """把包名转成 simple 索引使用的规范形式。

    PyPI 规范里包名用连字符（`ast-serialize`），而 wheel 文件名里用下划线
    （`ast_serialize-…whl`）。本脚本用下划线作内部键，取索引前转回连字符。

    Args:
        package: 内部包名，可能含下划线。

    Returns:
        连字符形式的名字。

    Raises:
        无。

    副作用：
        无。
    """
    return package.replace("_", "-")


def promote_script_exes(vendor_dir: Path) -> list[Path]:
    """把 `<包>-<版本>.data/scripts/` 里的可执行文件集中到 `vendor/bin/`。

    wheel 把编译好的 exe 放在 `<pkg>-<ver>.data/scripts/` 下，pip 安装时会
    把它复制到 Scripts/。我们不走 pip，所以要自己做这一步，否则
    `python -m ruff` 会在 `ruff/_find_ruff.py` 里抛 RuffNotFound。

    Args:
        vendor_dir: vendor 根目录。

    Returns:
        已集中到 vendor/bin 的 exe 路径列表。

    Raises:
        无。找不到时返回空列表。

    副作用：
        创建 `vendor/bin/` 并复制文件。
    """
    bin_dir = vendor_dir / "bin"
    promoted: list[Path] = []
    for data_dir in sorted(vendor_dir.glob("*.data")):
        scripts_dir = data_dir / "scripts"
        if not scripts_dir.is_dir():
            continue
        for script in scripts_dir.iterdir():
            if not script.is_file():
                continue
            bin_dir.mkdir(parents=True, exist_ok=True)
            destination = bin_dir / script.name
            shutil.copy2(script, destination)
            promoted.append(destination)
    return promoted


def verify_binary(binary_path: Path, display_name: str) -> bool:
    """直接调用可执行文件验证其可用。

    Args:
        binary_path: exe 的本地路径。
        display_name: 展示用名称。

    Returns:
        能打印版本时返回 True，否则 False。

    Raises:
        无。失败被转换为 False 并打印原因。

    副作用：
        启动一个子进程。
    """
    if not binary_path.is_file():
        print(
            f"vendor: {display_name} 可执行文件不存在: {binary_path}"
        )  # 工具输出，非日志
        return False
    try:
        completed = subprocess.run(
            [str(binary_path), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        print(f"vendor: {display_name} 启动失败: {err}")  # 工具输出，非日志
        return False
    merged = ((completed.stdout or "") + (completed.stderr or "")).strip()
    if completed.returncode != 0 or not merged or "Traceback" in merged:
        print(f"vendor: {display_name} 验证失败: {merged[:200]}")  # 工具输出，非日志
        return False
    print(f"vendor: {display_name} 版本 {merged.splitlines()[0]}")  # 工具输出，非日志
    return True


def read_wheel_version(wheel_path: Path) -> str:
    """从 wheel 文件名解析版本号。

    Args:
        wheel_path: wheel 文件路径，文件名形如 `pytest-9.2.0-py3-none-any.whl`。

    Returns:
        版本号字符串；无法解析时返回 `未知`。

    Raises:
        无。

    副作用：
        无。
    """
    parts = wheel_path.name.split("-")
    return parts[1] if len(parts) >= 2 else "未知"


def verify_module(module_name: str, display_name: str, vendor_dir: Path) -> bool:
    """用 `-m <module> --version` 验证解压后的模块可导入。

    **判定必须严格**：既要退出码为 0，也要输出里不含 `Traceback`。
    实测教训：早期版本只看「有输出就算成功」，结果 traceback 文本被当成
    版本号打印，还报「验证通过 3 个」——这是典型的假通过，比直接失败更危险。

    Args:
        module_name: 传给 `-m` 的模块名。
        display_name: 展示用名称。
        vendor_dir: 需要加入 PYTHONPATH 的目录。

    Returns:
        导入并打印版本成功时返回 True，否则 False。

    Raises:
        无。失败被转换为 False 并打印原因。

    副作用：
        启动一个子进程；继承当前环境变量并追加 PYTHONPATH。
    """
    environment = {
        "PYTHONPATH": str(vendor_dir),
        "PATH": str(Path(sys.executable).parent),
        "PYTHONIOENCODING": "utf-8",
        "SYSTEMROOT": "C:/Windows",
    }
    try:
        completed = subprocess.run(
            [sys.executable, "-m", module_name, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            env=environment,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        print(f"vendor: {display_name} 验证启动失败: {err}")  # 工具输出，非日志
        return False

    merged = ((completed.stdout or "") + (completed.stderr or "")).strip()
    if "Traceback" in merged:
        first_error = next(
            (line for line in merged.splitlines() if "Error" in line),
            "<无错误行>",
        )
        print(f"vendor: {display_name} 验证异常 —— {first_error}")  # 工具输出，非日志
        return False
    if completed.returncode != 0:
        print(
            f"vendor: {display_name} 验证失败，退出码={completed.returncode}"
        )  # 工具输出，非日志
        return False
    if not merged:
        print(f"vendor: {display_name} 验证无输出，判为失败")  # 工具输出，非日志
        return False

    first_line = merged.splitlines()[0]
    print(f"vendor: {display_name} 版本 {first_line}")  # 工具输出，非日志
    return True


def main(argv: list[str]) -> int:
    """脚本入口：抓齐 wheel、解压到 vendor、逐个验证。

    Args:
        argv: 命令行参数，识别 `--offline` 表示只用本地 wheels/ 缓存。

    Returns:
        进程退出码，0 为全部就绪、1 为有缺失。

    Raises:
        无。各包失败被记录后继续，最后统一判定。

    副作用：
        联网下载、写 vendor/ 与 wheels/、启动子进程验证。
    """
    offline = "--offline" in argv[1:]
    print(f"vendor 目标目录: {VENDOR_DIR}")  # 工具输出，非日志
    print(f"wheel 缓存目录: {WHEEL_DIR}  offline={offline}")  # 工具输出，非日志

    failures: list[str] = []
    installed: list[tuple[Path, str]] = []

    for package, preferences in PACKAGE_SPECS:
        try:
            index_name = normalize_index_name(package)
            if offline:
                cached = sorted(WHEEL_DIR.glob(f"{index_name}-*.whl"))
                if not cached:
                    raise RuntimeError("offline 模式下缓存无此 wheel")
                wheel_path = cached[-1]
            else:
                page_url = f"{MIRROR_INDEX}/{index_name}/"
                page_html = fetch_index_page(index_name)
                wheel_url = pick_wheel_url(page_html, page_url, preferences)
                wheel_path = download_wheel(wheel_url, WHEEL_DIR)
            extract_wheel(wheel_path, VENDOR_DIR)
            version = read_wheel_version(wheel_path)
            installed.append((wheel_path, version))
            print(
                f"vendor: {package} {version} OK  ({wheel_path.stat().st_size} bytes)"
            )  # 工具输出，非日志
        except RuntimeError as err:
            failures.append(f"{package}: {err}")
            print(f"vendor: {package} 失败 —— {err}")  # 工具输出，非日志

    # 清掉解压产生的 __pycache__，避免把编译缓存带进版本库
    for cache_dir in VENDOR_DIR.rglob("__pycache__"):
        shutil.rmtree(cache_dir, ignore_errors=True)

    # wheel 把 ruff.exe 放在 <pkg>-<ver>.data/scripts/，需自行集中到 vendor/bin
    promoted = promote_script_exes(VENDOR_DIR)
    for item in promoted:
        print(f"vendor: 可执行文件已集中 {item.name}")  # 工具输出，非日志

    verified = 0
    for module_name, display_name in VERIFY_MODULES:
        if verify_module(module_name, display_name, VENDOR_DIR):
            verified += 1

    ruff_exe = VENDOR_DIR / "bin" / "ruff.exe"
    ruff_ok = verify_binary(ruff_exe, "ruff")

    total_expected = len(VERIFY_MODULES) + 1
    total_verified = verified + (1 if ruff_ok else 0)

    print(
        f"vendor 已解压 {len(installed)} 个包，验证通过 {total_verified}/{total_expected}"
    )  # 工具输出，非日志
    if failures:
        for failure_text in failures:
            print(f"vendor 缺失: {failure_text}")  # 工具输出，非日志
        print("vendor 缺失，测试不可跑")  # 工具输出，非日志
        return 1
    if total_verified < total_expected:
        print(
            f"vendor 已下载但验证未全过（{total_verified}/{total_expected}），测试不可跑"
        )  # 工具输出，非日志
        return 1
    print("vendor 就绪；测试需带 PYTHONPATH=./vendor")  # 工具输出，非日志
    print(f"ruff 可执行文件: {ruff_exe}")  # 工具输出，非日志
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

#!/usr/bin/env bash
# stockgroup UI 原型批量截图（自包含）
# -----------------------------------------------------------------------------
# 依赖：Microsoft Edge（本机路径见 EDGE），无需 browser-use（本机未安装）。
# 注意：必须在 danger-full-access 权限下运行 —— 沙箱下 Edge 无法建立 mojo 命名管道，
#       会报 FATAL:platform_channel.cc 拒绝访问且不产出 PNG。
# 提权后若仍 FAIL（全部 net::ERR_FILE_NOT_FOUND），多为路径问题：Edge 不认 MSYS 的
#       /d/... 路径，必须用 cygpath -w 转成 Windows 路径（并把反斜杠改成正斜杠，
#       因为 file:/// 后必须跟正斜杠）。shell 自己的 mkdir/cp/stat/ls 仍用 MSYS 路径。
# 做法：把中文名原型复制成 ASCII 名（Edge headless 对 file:// 中文路径会 ERR_FILE_NOT_FOUND），
#       并把 app.css 的 @import 改成相对路径，再用 file:// 绝对 URL 逐页截图。
# -----------------------------------------------------------------------------
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="$ROOT/docs/设计"
TMP="$ROOT/.design-tmp-shot"
SITE="$TMP/site"
OUT="$TMP/out"
SHOTS="$SRC/screenshots"
EDGE="/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"

# ---- 前置自检：缺依赖就明确报错退出，不静默 FAIL 12 次 ----
if ! command -v cygpath >/dev/null 2>&1; then
  echo "FAIL: cygpath 不存在，无法把 MSYS 路径转成 Windows 路径" >&2
  exit 2
fi
if [ ! -f "$EDGE" ]; then
  echo "FAIL: Edge 不存在或不可读: $EDGE" >&2
  exit 2
fi

# ---- 喂给 Edge 的路径：MSYS 路径转 Windows 正斜杠路径 ----
SITE_W="$(cygpath -w "$SITE" | tr '\\' '/')"
OUT_W="$(cygpath -w "$OUT" | tr '\\' '/')"
TMP_W="$(cygpath -w "$TMP" | tr '\\' '/')"

mkdir -p "$SITE" "$OUT" "$SHOTS"

cp "$SRC/tokens.css" "$SITE/tokens.css"
cp "$SRC/prototypes/app.css" "$SITE/app.css"
sed -i 's|\.\./tokens\.css|./tokens.css|' "$SITE/app.css"

i=1
for f in 01-复盘报告 02-选股结果 03-持仓流水 04-资金曲线 05-数据状态 06-异常待办; do
  cp "$SRC/prototypes/$f.html" "$SITE/a0$i.html"
  i=$((i+1))
done

shoot () { # $1=ASCII文件名 $2=输出名 $3=宽 $4=高
  "$EDGE" --headless=new --disable-gpu --no-first-run --no-default-browser-check \
    --disable-crash-reporter --disable-features=msEdgeFirstRunExperience \
    --user-data-dir="$TMP_W/profile" --hide-scrollbars --force-device-scale-factor=1 \
    --window-size="$3,$4" --screenshot="$OUT_W/$2.png" \
    "file:///$SITE_W/$1" > "$OUT/$2.log" 2>&1
  if [ -f "$OUT/$2.png" ]; then
    echo "OK   $2.png  $(stat -c%s "$OUT/$2.png") bytes  ${3}x${4}"
    cp "$OUT/$2.png" "$SHOTS/$2.png"
  else
    echo "FAIL $2  $(grep -o 'net::[A-Z_]*' "$OUT/$2.log" | head -1)"
  fi
}

echo "=== 桌面 1440 ==="
shoot a01.html d01-复盘报告 1440 2000
shoot a02.html d02-选股结果 1440 2200
shoot a03.html d03-持仓流水 1440 2000
shoot a04.html d04-资金曲线 1440 2200
shoot a05.html d05-数据状态 1440 2200
shoot a06.html d06-异常待办 1440 2000
echo "=== 平板 820 ==="
shoot a01.html t01-复盘报告 820 2400
echo "=== 移动 390 ==="
shoot a01.html m01-复盘报告 390 2800
shoot a02.html m02-选股结果 390 2800
shoot a03.html m03-持仓流水 390 2800
shoot a06.html m06-异常待办 390 2800
echo "=== 大屏 1600 ==="
shoot a04.html x04-资金曲线 1600 2200

echo "=== screenshots/ 共 $(ls -1 "$SHOTS"/*.png | wc -l) 张 ==="
echo "注意：本脚本在 .design-tmp-shot/ 留临时文件，如不需要可删除该目录。"

#!/usr/bin/env bash
# stockgroup UI 原型批量截图（v3.0 三页 + 弹窗四态，自包含）
# -----------------------------------------------------------------------------
# 依赖：Microsoft Edge（本机路径见 EDGE），无需 browser-use（本机未安装）。
# 注意：必须在 danger-full-access 权限下运行 —— 沙箱下 Edge 无法建立 mojo 命名管道，
#       会报 FATAL:platform_channel.cc 拒绝访问且不产出 PNG。
# 提权后若仍 FAIL（全部 net::ERR_FILE_NOT_FOUND），多为路径问题：Edge 不认 MSYS 的
#       /d/... 路径，必须用 cygpath -w 转成 Windows 路径（并把反斜杠改成正斜杠，
#       因为 file:/// 后必须跟正斜杠）。shell 自己的 mkdir/cp/stat/ls 仍用 MSYS 路径。
# 做法：把中文名原型复制成 ASCII 名（Edge headless 对 file:// 中文路径会 ERR_FILE_NOT_FOUND），
#       并把 app.css 的 @import 改成相对路径，再用 file:// 绝对 URL 逐页截图。
# 首页弹窗六态用 ?state=idle|running|stalled|data_missing|failed|done 直接定位（00-首页.html 已支持）。
# -----------------------------------------------------------------------------
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="$ROOT/docs/设计"
TMP="$ROOT/.design-tmp-shot"
SITE="$TMP/site"
OUT="$TMP/out"
SHOTS="$SRC/screenshots"
EDGE="/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"

# ---- 前置自检：缺依赖就明确报错退出，不静默 FAIL ----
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

# v3.0 顶层三页（旧六页在 v2-legacy/，不截图）
cp "$SRC/prototypes/00-首页.html" "$SITE/a00.html"
cp "$SRC/prototypes/01-交易情况.html" "$SITE/a01.html"
cp "$SRC/prototypes/02-异常与待办.html" "$SITE/a02.html"

shoot () { # $1=ASCII文件名 $2=输出名 $3=宽 $4=高 $5=可选 query(如 '?state=failed')
  query="${5:-}"
  "$EDGE" --headless=new --disable-gpu --no-first-run --no-default-browser-check \
    --disable-crash-reporter --disable-features=msEdgeFirstRunExperience \
    --user-data-dir="$TMP_W/profile" --hide-scrollbars --force-device-scale-factor=1 \
    --window-size="$3,$4" --screenshot="$OUT_W/$2.png" \
    "file:///$SITE_W/$1$query" > "$OUT/$2.log" 2>&1
  if [ -f "$OUT/$2.png" ]; then
    echo "OK   $2.png  $(stat -c%s "$OUT/$2.png") bytes  ${3}x${4}  q=$query"
    cp "$OUT/$2.png" "$SHOTS/$2.png"
  else
    echo "FAIL $2  $(grep -o 'net::[A-Z_]*' "$OUT/$2.log" | head -1)"
  fi
}

echo "=== 桌面 1440 · 首页弹窗六态（W67 契约 §9.1）==="
shoot a00.html v3-d00-home-idle    1440 2000 '?state=idle'
shoot a00.html v3-d00-home-running 1440 2000 '?state=running'
shoot a00.html v3-d00-home-stalled 1440 2000 '?state=stalled'
shoot a00.html v3-d00-home-data-missing 1440 2100 '?state=data_missing'
shoot a00.html v3-d00-home-failed  1440 2000 '?state=failed'
shoot a00.html v3-d00-home-done    1440 2200 '?state=done&phase=done'
echo "=== 桌面 1440 · 交易情况 / 异常待办 ==="
shoot a01.html v3-d01-trade        1440 2600
shoot a02.html v3-d02-alerts       1440 2400
echo "=== 平板 820 ==="
shoot a00.html v3-t00-home         820 2400
echo "=== 移动 390 ==="
shoot a00.html v3-m00-home         390 2800
shoot a01.html v3-m01-trade        390 2800
shoot a02.html v3-m02-alerts       390 2800
echo "=== 大屏 1600 · 交易情况 ==="
shoot a01.html v3-x01-trade        1600 2600

echo "=== v3 截图产出计数（应 >=11：六态 + 交易 + 异常 + 平板 + 移动2 + 大屏）==="
count=$(ls -1 "$SHOTS"/v3-*.png 2>/dev/null | wc -l)
echo "v3-*.png 共 $count 张"
if [ "$count" -lt 11 ]; then
  echo "FAIL: v3 截图不足 11 张（实际 $count）" >&2
  exit 3
fi
echo "注意：本脚本在 .design-tmp-shot/ 留临时文件，如不需要可删除该目录。"

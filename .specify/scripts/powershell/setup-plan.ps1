<#
.SYNOPSIS
    speckit 规划阶段的初始化脚本。

.DESCRIPTION
    定位仓库根与当前功能目录，在 plan.md 缺失时从模板复制，并以 JSON 输出
    FEATURE_SPEC / IMPL_PLAN / SPECS_DIR / BRANCH 四项，供 /speckit.plan 解析。

    解析顺序：
      1. 仓库根 —— 先问 git（rev-parse --show-toplevel），失败则按脚本位置向上三级回退。
      2. 分支名 —— 先读环境变量 SPECIFY_FEATURE，其次 git 当前分支。
      3. 功能目录 —— 分支名以三位数字开头时按该前缀匹配；否则取 specs 下编号最大的目录。

.PARAMETER Json
    以单行 JSON 输出，供自动化解析。不加此参数时输出人读文本。

.PARAMETER AllowMissingSpec
    允许在 spec.md 缺失时继续。默认不允许多（规格缺失即退出码 2）；加上此开关才会放行，
    放行事实会写进 WARNINGS，任何后续报告必须转述这条 WARNING，不得当作正常状态。

.EXAMPLE
    .specify/scripts/powershell/setup-plan.ps1 -Json

.EXAMPLE
    # 规格尚未转录完成、确需先推进规划时，显式放行
    .specify/scripts/powershell/setup-plan.ps1 -Json -AllowMissingSpec

.OUTPUTS
    System.String。JSON 模式下为一行 JSON，键含 FEATURE_SPEC、IMPL_PLAN、SPECS_DIR、BRANCH、
    FEATURE_DIR、WARNINGS；文本模式下为分行的键值对。

    退出码：0 表示门禁通过；1 表示环境错误（找不到功能目录）；2 表示门禁未通过（spec.md 缺失
    且未加 -AllowMissingSpec）。
#>
[CmdletBinding()]
param(
    [switch]$Json,
    [switch]$AllowMissingSpec
)

$ErrorActionPreference = 'Stop'

# 取仓库根目录。
# 返回：仓库根的绝对路径。git 不可用或当前目录不在仓库内时，按脚本位置向上三级回退。
# 副作用：无（不创建目录、不改文件）。
function Get-RepoRoot {
    try {
        $out = & git rev-parse --show-toplevel 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            return (Resolve-Path -LiteralPath $out).Path
        }
    } catch {
        # git 不可用或当前目录不在仓库内：忽略异常，走下面的回退分支
    }
    # 脚本位于 <根>\.specify\scripts\powershell\，向上三级即仓库根
    return (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\..')).Path
}

# 取当前功能分支名。
# 返回：分支名字符串；取不到时返回空字符串。
# 副作用：无。
function Get-CurrentBranch {
    if ($env:SPECIFY_FEATURE) {
        return $env:SPECIFY_FEATURE.Trim()
    }
    try {
        $b = & git rev-parse --abbrev-ref HEAD 2>$null
        if ($LASTEXITCODE -eq 0 -and $b) {
            $b = $b.Trim()
            # 游离头指针返回 HEAD，此时按「无分支」处理
            if ($b -and $b -ne 'HEAD') {
                return $b
            }
        }
    } catch {
        # 非仓库目录：忽略异常，返回空分支
    }
    return ''
}

# 定位功能目录。
# 参数 RepoRoot：仓库根绝对路径。
# 参数 Branch：分支名，可为空。
# 返回：功能目录绝对路径；找不到时返回空字符串。
# 副作用：无。
function Find-FeatureDir {
    param(
        [string]$RepoRoot,
        [string]$Branch
    )

    $specsDir = Join-Path $RepoRoot 'specs'
    if (-not (Test-Path -LiteralPath $specsDir)) {
        return ''
    }

    # 只认三位数字开头的目录，避免把随手建的试验目录当功能
    $dirs = @(Get-ChildItem -LiteralPath $specsDir -Directory -ErrorAction SilentlyContinue |
              Where-Object { $_.Name -match '^\d{3}-' } |
              Sort-Object Name)

    if ($dirs.Count -eq 0) {
        return ''
    }

    if ($Branch -match '^(\d{3})-') {
        $prefix = $Matches[1]
        $hit = $dirs | Where-Object { $_.Name.StartsWith($prefix + '-') } | Select-Object -First 1
        if ($hit) {
            return $hit.FullName
        }
    }

    # 分支上无编号时，取编号最大的功能目录（最新建的）
    return $dirs[$dirs.Count - 1].FullName
}

# ---------- 主流程 ----------

$repoRoot = Get-RepoRoot
$branch = Get-CurrentBranch
$specsDir = Join-Path $repoRoot 'specs'
$featureDir = Find-FeatureDir -RepoRoot $repoRoot -Branch $branch
$warnings = New-Object 'System.Collections.Generic.List[string]'

if (-not $featureDir) {
    Write-Error "未在 $specsDir 下找到编号功能目录（形如 001-feature-name）。请先创建功能目录再运行。"
    exit 1
}

$featureSpec = Join-Path $featureDir 'spec.md'
$implPlan = Join-Path $featureDir 'plan.md'

# 规格缺失是硬门禁：没有 spec.md 就说明需求还没被结构化确认，此时出的 plan/契约没有依据。
# 默认阻断（退出码 2）；只有显式加 -AllowMissingSpec 才放行，且放行痕迹必须留在 WARNINGS 里。
$specMissing = -not (Test-Path -LiteralPath $featureSpec)
$gateOpen = -not $specMissing -or $AllowMissingSpec

if ($specMissing) {
    $warnings.Add("FEATURE_SPEC 不存在：$featureSpec")
    if ($AllowMissingSpec) {
        $warnings.Add("门禁已显式放行（-AllowMissingSpec）：本次规划无 spec.md 依据，下游报告必须转述本条")
    }
}

# plan.md 缺失时从模板复制一份，保证后续步骤有落点
if (-not (Test-Path -LiteralPath $implPlan)) {
    $template = Join-Path $repoRoot '.specify\templates\plan-template.md'
    if (Test-Path -LiteralPath $template) {
        Copy-Item -LiteralPath $template -Destination $implPlan
    } else {
        $warnings.Add("规划模板不存在，未能创建 plan.md：$template")
    }
}

if ($Json) {
    # 用有序哈希保证键顺序稳定，便于人工与脚本核对
    $payload = [ordered]@{
        FEATURE_SPEC = $featureSpec
        IMPL_PLAN    = $implPlan
        SPECS_DIR    = $specsDir
        BRANCH       = $branch
        FEATURE_DIR  = $featureDir
        GATE         = $(if ($gateOpen) { 'pass' } else { 'blocked' })
        WARNINGS     = @($warnings)
    }
    $payload | ConvertTo-Json -Compress -Depth 4
} else {
    Write-Output "GATE:         $(if ($gateOpen) { 'pass' } else { 'blocked' })"
    Write-Output "REPO_ROOT:    $repoRoot"
    Write-Output "BRANCH:       $branch"
    Write-Output "SPECS_DIR:    $specsDir"
    Write-Output "FEATURE_DIR:  $featureDir"
    Write-Output "FEATURE_SPEC: $featureSpec"
    Write-Output "IMPL_PLAN:    $implPlan"
    foreach ($w in $warnings) {
        Write-Warning $w
    }
}

# 门禁未通过时以 2 退出：0/1 已被「成功」「环境错误」占用，用 2 区分「门禁拦截」。
# 这里不能用 Write-Error：脚本顶部把 ErrorActionPreference 设成了 Stop，Write-Error 会抛终止
# 异常、退出码变成 1，与「环境错误」混作一谈。直接写 stderr 才能拿到预期的 2。
if (-not $gateOpen) {
    [Console]::Error.WriteLine("门禁未通过：$featureSpec 不存在。补 spec.md，或加 -AllowMissingSpec 显式放行。")
    exit 2
}

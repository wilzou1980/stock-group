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

.EXAMPLE
    .specify/scripts/powershell/setup-plan.ps1 -Json

.OUTPUTS
    System.String。JSON 模式下为一行 JSON，键含 FEATURE_SPEC、IMPL_PLAN、SPECS_DIR、BRANCH、
    FEATURE_DIR、WARNINGS；文本模式下为分行的键值对。
#>
[CmdletBinding()]
param(
    [switch]$Json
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

# spec.md 缺失只告警不中断：规划可以基于需求文档进行，但要在报告里说清缺的是哪一份
if (-not (Test-Path -LiteralPath $featureSpec)) {
    $warnings.Add("FEATURE_SPEC 不存在：$featureSpec")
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
        WARNINGS     = @($warnings)
    }
    $payload | ConvertTo-Json -Compress -Depth 4
} else {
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

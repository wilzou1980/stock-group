<#
.SYNOPSIS
    speckit 规划流程的 agent 上下文更新脚本。

.DESCRIPTION
    扫描 specs/ 下全部 plan.md，抽取「技术上下文」表里的技术项，汇总写入
    AGENTS.md 的托管标记区间（<!-- SPECKIT:...:START --> 与 :END --> 之间）。
    标记区间之外的人工内容原样保留。AGENTS.md 不存在时按模板新建。

.PARAMETER AgentType
    agent 类型标识，如 agy、claude、codex。用于选择输出文件名：
    agy 与 claude 写 AGENTS.md，codex 写 AGENTS.md，其余写 AGENTS.md。
    当前三种取值都落到 AGENTS.md，该参数保留是为了与上游脚本签名兼容。

.EXAMPLE
    .specify/scripts/powershell/update-agent-context.ps1 -AgentType agy

.OUTPUTS
    System.String。更新结果摘要，形如「已更新 <路径>：N 个技术项，M 个功能」。
#>
[CmdletBinding()]
param(
    [string]$AgentType = 'agy'
)

$ErrorActionPreference = 'Stop'

$START = '<!-- SPECKIT:CONTEXT:START -->'
$END = '<!-- SPECKIT:CONTEXT:END -->'

# 取仓库根目录。
# 返回：仓库根绝对路径。git 不可用时按脚本位置向上三级回退。
# 副作用：无。
function Get-RepoRoot {
    try {
        $out = & git rev-parse --show-toplevel 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            return (Resolve-Path -LiteralPath $out).Path
        }
    } catch {
        # 非仓库目录：忽略，走回退分支
    }
    return (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\..')).Path
}

# 从一份 plan.md 中抽取技术上下文。
# 参数 PlanPath：plan.md 绝对路径。
# 返回：有序哈希，键为技术项名（如 Language/Version），值为结论文本。文件不存在或无该表时返回空哈希。
# 副作用：无（只读文件）。
function Get-TechContext {
    param([string]$PlanPath)

    $result = [ordered]@{}
    if (-not (Test-Path -LiteralPath $PlanPath)) {
        return $result
    }

    $lines = Get-Content -LiteralPath $PlanPath -Encoding UTF8
    $inSection = $false
    $tableStarted = $false

    foreach ($line in $lines) {
        # 进入「技术上下文」小节
        if ($line -match '^#{2,3}\s*技术上下文') {
            $inSection = $true
            continue
        }
        # 遇到同级或更高级标题即离开该小节
        if ($inSection -and $line -match '^#{2,3}\s+') {
            break
        }
        if (-not $inSection) {
            continue
        }

        $isTableRow = $line -match '^\s*\|'

        # 只取小节里的第一张表：表已开始后又遇到非表格行，说明第一张表结束，停止收集。
        # 否则会把「本次修订改了什么」「需求文档写的 vs 实测」等后续表格的行也当技术项。
        if ($tableStarted -and -not $isTableRow) {
            break
        }

        if (-not $isTableRow) {
            continue
        }

        if ($line -match '^\|\s*\*{0,2}([^|*]+?)\*{0,2}\s*\|\s*(.+?)\s*\|') {
            $key = $Matches[1].Trim()
            $val = $Matches[2].Trim()
            # 跳过表头行（项 / #）与分隔行（---）
            if (-not $key -or $key -match '^-+$' -or $key -in @('项', '#') -or -not $val -or $val -match '^-+$') {
                continue
            }
            $tableStarted = $true
            # 去掉值里内嵌的【实测】【需求】等来源标注，只留结论
            $val = ($val -replace '【[^】]*】', '').Trim()
            if ($val) {
                $result[$key] = $val
            }
        }
    }
    return $result
}

# ---------- 主流程 ----------

$repoRoot = Get-RepoRoot
$specsDir = Join-Path $repoRoot 'specs'
$targetFile = Join-Path $repoRoot 'AGENTS.md'

$planFiles = @()
if (Test-Path -LiteralPath $specsDir) {
    $planFiles = @(Get-ChildItem -LiteralPath $specsDir -Directory -Filter '0*' -ErrorAction SilentlyContinue |
                   ForEach-Object { Join-Path $_.FullName 'plan.md' } |
                   Where-Object { Test-Path -LiteralPath $_ } |
                   Sort-Object)
}

$merged = [ordered]@{}
$features = New-Object 'System.Collections.Generic.List[string]'

foreach ($pf in $planFiles) {
    $featureName = Split-Path -Leaf (Split-Path -Parent $pf)
    $features.Add($featureName)
    $ctx = Get-TechContext -PlanPath $pf
    foreach ($k in $ctx.Keys) {
        # 后出现的功能覆盖先出现的：取最新计划的结论
        $merged[$k] = $ctx[$k]
    }
}

# 组装托管区间内容
$sb = New-Object 'System.Text.StringBuilder'
[void]$sb.AppendLine($START)
[void]$sb.AppendLine('<!-- 本区间由 .specify/scripts/powershell/update-agent-context.ps1 自动生成，手改会被覆盖 -->')
[void]$sb.AppendLine('')
[void]$sb.AppendLine('## 当前使用技术（由 specs/*/plan.md 汇总）')
[void]$sb.AppendLine('')
if ($merged.Count -eq 0) {
    [void]$sb.AppendLine('（暂无可汇总的技术上下文：specs/ 下没有含「技术上下文」表的 plan.md）')
} else {
    [void]$sb.AppendLine('| 项 | 结论 |')
    [void]$sb.AppendLine('|---|---|')
    foreach ($k in $merged.Keys) {
        $v = ($merged[$k] -replace '\|', '\|')
        [void]$sb.AppendLine("| $k | $v |")
    }
}
[void]$sb.AppendLine('')
[void]$sb.AppendLine('## 已规划的功能')
[void]$sb.AppendLine('')
if ($features.Count -eq 0) {
    [void]$sb.AppendLine('（暂无）')
} else {
    foreach ($f in $features) {
        [void]$sb.AppendLine("- ``specs/$f/``")
    }
}
[void]$sb.AppendLine($END)
$block = $sb.ToString()

$existing = ''
if (Test-Path -LiteralPath $targetFile) {
    $existing = Get-Content -LiteralPath $targetFile -Raw -Encoding UTF8
    if ($null -eq $existing) { $existing = '' }
}

if ($existing -match [regex]::Escape($START)) {
    # 已有托管区间：整段替换，区间外内容不动
    $pattern = "(?s)" + [regex]::Escape($START) + ".*?" + [regex]::Escape($END)
    $updated = [regex]::Replace($existing, $pattern, [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $block.TrimEnd() })
} else {
    # 没有托管区间：追加到文件末尾，不动原文
    $template = Join-Path $repoRoot '.specify\templates\agent-file-template.md'
    if (-not $existing.Trim() -and (Test-Path -LiteralPath $template)) {
        $existing = Get-Content -LiteralPath $template -Raw -Encoding UTF8
    }
    $sep = if ($existing.Trim()) { "`r`n`r`n" } else { '' }
    $updated = $existing.TrimEnd() + $sep + $block
}

# 用 UTF-8 无 BOM 写回：BOM 会让部分工具把首行当作者名
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($targetFile, $updated, $utf8NoBom)

Write-Output ("已更新 {0}：{1} 个技术项，{2} 个功能（AgentType={3}）" -f $targetFile, $merged.Count, $features.Count, $AgentType)

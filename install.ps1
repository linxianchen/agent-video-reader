<#
.SYNOPSIS
    Windows installer for agent-video-reader across DSH, Antigravity, Codex, Claude Code, and generic agents.

.DESCRIPTION
    Uses directory junctions (no admin privileges or Developer Mode required) to link the shared
    SKILL.md folder into each selected agent's global skills directory.

.PARAMETER Hosts
    Comma-separated targets: dsh,antigravity,codex,claude,agents (default: all)
.PARAMETER InstallCli
    Install video-reader and video-reader-mcp via `uv tool install --force -e` (uses faster-whisper extra)
.PARAMETER Mcp
    Include the `mcp` extra when used with -InstallCli
.PARAMETER DryRun
    Print planned actions without modifying files
.PARAMETER Uninstall
    Remove directory junctions created by this script
#>
param(
    [string]$Hosts = "dsh,antigravity,codex,claude,agents",
    [switch]$InstallCli,
    [switch]$Mcp,
    [switch]$DryRun,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillName = "agent-video-reader"
$SkillSrc = Join-Path $RepoDir "skills\$SkillName"

function Get-TargetForHost([string]$HostName) {
    switch ($HostName.ToLowerInvariant()) {
        "dsh"         { return Join-Path $env:USERPROFILE ".dsh\skills\$SkillName" }
        "antigravity" { return Join-Path $env:USERPROFILE ".gemini\config\skills\$SkillName" }
        "codex"       { return Join-Path $env:USERPROFILE ".codex\skills\$SkillName" }
        "claude"      { return Join-Path $env:USERPROFILE ".claude\skills\$SkillName" }
        "agents"      { return Join-Path $env:USERPROFILE ".agents\skills\$SkillName" }
        default       { throw "Unknown host: $HostName (expected: dsh,antigravity,codex,claude,agents)" }
    }
}

if (-not (Test-Path (Join-Path $SkillSrc "SKILL.md"))) {
    throw "Skill source not found at $SkillSrc\SKILL.md"
}

if ($InstallCli) {
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uvCmd) {
        throw "uv is required for -InstallCli (or install manually with: pip install -e '.[faster-whisper,mcp]')"
    }
    $extras = "faster-whisper"
    if ($Mcp) {
        $extras = "$extras,mcp"
    }
    $spec = "${RepoDir}[${extras}]"
    if ($DryRun) {
        Write-Output "[dry-run] uv tool install --force -e $spec"
    } else {
        & uv tool install --force -e $spec
    }
}

$hostList = $Hosts.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" }
foreach ($h in $hostList) {
    $linkPath = Get-TargetForHost $h
    $parentDir = Split-Path -Parent $linkPath

    if ($Uninstall) {
        if (Test-Path $linkPath) {
            $item = Get-Item -LiteralPath $linkPath -Force
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                Write-Output "Removing junction [$h]: $linkPath"
                if (-not $DryRun) {
                    $item.Delete()
                }
            } else {
                Write-Output "Skipping [$h]: $linkPath is not a junction/symlink"
            }
        } else {
            Write-Output "Skipping [$h]: $linkPath does not exist"
        }
        continue
    }

    if (-not (Test-Path $parentDir)) {
        if ($DryRun) {
            Write-Output "[dry-run] mkdir $parentDir"
        } else {
            New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
        }
    }

    if (Test-Path $linkPath) {
        $existing = Get-Item -LiteralPath $linkPath -Force
        if ($existing.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            if ($DryRun) {
                Write-Output "[dry-run] remove junction $linkPath"
            } else {
                $existing.Delete()
            }
        } else {
            $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
            $backup = "$linkPath.bak-$stamp"
            Write-Output "Backing up existing path [$h]: $linkPath -> $backup"
            if (-not $DryRun) {
                Move-Item -LiteralPath $linkPath -Destination $backup
            }
        }
    }

    Write-Output "Linking [$h]: $linkPath -> $SkillSrc"
    if ($DryRun) {
        Write-Output "[dry-run] New-Item -ItemType Junction -Path $linkPath -Target $SkillSrc"
    } else {
        New-Item -ItemType Junction -Path $linkPath -Target $SkillSrc | Out-Null
    }
}

if (-not $Uninstall) {
    Write-Output ""
    Write-Output "Done. Skill '$SkillName' installed for: $Hosts"
    Write-Output "Next steps:"
    Write-Output "  - Verify CLI: video-reader --help"
    Write-Output "  - Verify MCP server: video-reader-mcp (stdio)"
    Write-Output "  - See README.md for MCP config snippets (DSH, Antigravity, Codex, Claude Code)."
}

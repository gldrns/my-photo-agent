# PhotoGo installer: installs Python packages and copies skill/ to the
# global Claude Code skills folder (~/.claude/skills/photogo). Safe to re-run.
# Keep this file ASCII-only: Windows PowerShell 5.1 reads BOM-less UTF-8 as ANSI.
param([string]$SkillsDir = (Join-Path $HOME ".claude\skills"))
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent

# 1. Python check
$py = Get-Command python -ErrorAction SilentlyContinue
$pyOk = $false
if ($py) {
    try { $v = & python --version 2>&1; if ($v -match "Python 3") { $pyOk = $true; Write-Output "Found $v" } } catch {}
}
if (-not $pyOk) {
    Write-Output "Python 3 was not found."
    Write-Output "Install it from https://www.python.org/downloads/ (check 'Add Python to PATH'), then run this script again."
    exit 1
}

# 2. Python packages
& python -m pip install --quiet -r (Join-Path $root "requirements.txt")
if ($LASTEXITCODE -ne 0) { Write-Output "pip install failed."; exit 1 }
Write-Output "Python packages installed."

# 3. Skill (project path is written into SKILL.md)
$dest = Join-Path $SkillsDir "photogo"
New-Item -ItemType Directory -Force $dest | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
$text = [System.IO.File]::ReadAllText((Join-Path $root "skill\SKILL.md"), $utf8)
$text = $text.Replace("{{PROJECT_DIR}}", $root)
[System.IO.File]::WriteAllText((Join-Path $dest "SKILL.md"), $text, $utf8)
Write-Output "Installed skill: $dest"
Write-Output "Open Claude Code and type /photogo"

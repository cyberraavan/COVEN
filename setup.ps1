# COVEN setup (Windows / PowerShell).
# Pulls every tool's code (git submodules) and installs each one's own
# dependencies into the current Python. Safe to run again to update.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "[*] pulling SPECTER, WRAITH, BANSHEE, REAPER, SHROUD ..."
git -C $root submodule update --init --recursive
if ($LASTEXITCODE) { throw "git submodule update failed" }

$tools = @(
    @{ Name = "specter"; Pyproject = $true },
    @{ Name = "wraith" },
    @{ Name = "banshee" },
    @{ Name = "reaper" },
    @{ Name = "shroud" }
)

foreach ($tool in $tools) {
    $dir = Join-Path $root "tools\$($tool.Name)"
    Write-Host "[*] installing $($tool.Name) ..."
    if ($tool.Pyproject) {
        python -m pip install -e $dir
    } else {
        python -m pip install -r (Join-Path $dir "requirements.txt")
    }
    if ($LASTEXITCODE) { throw "install failed for $($tool.Name)" }
}

python -m pip install -r (Join-Path $root "requirements.txt")
if ($LASTEXITCODE) { throw "COVEN's own requirements failed to install" }

Write-Host ""
Write-Host "[+] COVEN is set up. Run it with: python coven.py"
Write-Host "    (For Tor circuit rotation, install and run Tor yourself first - see tools/shroud/README.md.)"

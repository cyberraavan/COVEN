#!/bin/sh
# COVEN setup (Linux/macOS). Pulls every tool's code (git submodules) and
# installs each one's own dependencies. Safe to run again to update.
set -e

root="$(cd "$(dirname "$0")" && pwd)"

echo "[*] pulling SPECTER, WRAITH, BANSHEE, REAPER, SHROUD ..."
git -C "$root" submodule update --init --recursive

python3 -m pip install -e "$root/tools/specter"
for tool in wraith banshee reaper shroud; do
    echo "[*] installing $tool ..."
    python3 -m pip install -r "$root/tools/$tool/requirements.txt"
done

python3 -m pip install -r "$root/requirements.txt"

echo ""
echo "[+] COVEN is set up. Run it with: python3 coven.py"
echo "    (For Tor circuit rotation, install and run Tor yourself first - see tools/shroud/README.md.)"

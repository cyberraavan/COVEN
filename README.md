# COVEN — mission control for SPECTER, WRAITH, BANSHEE, REAPER

One dashboard, one setup step, for the whole toolset. Each tool stays a
fully independent, standalone project (its own repo, its own README) -
COVEN only launches them and, for the ones with a headless CLI, chains
their reports together automatically.

**Only use this against systems you own or have written permission to test.**

## Install

```sh
git clone --recurse-submodules https://github.com/cyberraavan/COVEN.git
cd COVEN
./setup.ps1      # Windows
./setup.sh       # Linux/macOS
python coven.py
```

`setup` pulls SPECTER, WRAITH, BANSHEE, REAPER and SHROUD (git submodules)
and installs each one's own dependencies. Already cloned without
`--recurse-submodules`? Run `setup.ps1`/`setup.sh` anyway - it runs
`git submodule update --init --recursive` first.

## What it does

- **Dashboard**: a panel per tool (status, last result). Press `1`-`4` to
  launch any tool's own full console. `RUN FULL CHAIN` runs WRAITH's
  content discovery, feeds every path into BANSHEE's `--from-wraith`
  fuzzing, then tests up to 15 of them with REAPER's SQLi/XSS checks - one
  Rules-of-Engagement confirmation for the whole chain. SPECTER has no
  headless mode yet, so it isn't part of the automated chain; launch it
  from its own panel (key `1`) and read its results there.
- **SHROUD**: COVEN starts it automatically if Tor is reachable, so circuits
  keep rotating for the whole session. If Tor isn't running, COVEN says so
  and continues without it - nothing else is blocked.
- **The hub**: a local, token-authenticated API (`hub.py`) that WRAITH,
  BANSHEE and REAPER optionally push results to in real time (via
  `COVEN_HUB_URL`/`COVEN_HUB_TOKEN`, set only for processes COVEN itself
  launches), so the dashboard's log shows findings the moment they happen,
  not just when a stage's final JSON report is written. Binds to
  `127.0.0.1` only, a fresh random token every run, parameterized SQL
  throughout, and every text field is stripped of control characters
  before storage - a malicious target's response can push data into the
  hub, so it is treated as untrusted input. Each tool works exactly the
  same with no hub at all; this is a pure add-on.
- **Reports**: every run's JSON lands in `workspace/<target>/<tool>.json`.
  `workspace/` (including the hub's own database) is gitignored - it holds
  engagement data.

## Files

| File | What it is |
|---|---|
| `coven.py` | tool registry, subprocess runner, the WRAITH→BANSHEE→REAPER chain |
| `ui.py` | the dashboard (Textual) |
| `hub.py` | the local live-results API |
| `coven.tcss` | the dashboard's theme |
| `tools/` | the five tools, as git submodules |
| `setup.ps1` / `setup.sh` | pulls submodules, installs dependencies |

## Disclaimer

COVEN is for authorized security testing and education. It only launches
the other tools in this family and relays their own output; read each
tool's own README and disclaimer for what it actually does. You are
responsible for having permission before testing any target. The author
accepts no liability for misuse.

**Made by CyberRaavan**

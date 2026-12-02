#!/usr/bin/env python3
"""COVEN: one dashboard for SPECTER, WRAITH, BANSHEE and REAPER, with SHROUD
kept running underneath. Each tool stays a fully independent, standalone
project (its own repo, its own README, usable entirely on its own) - COVEN
only launches them and, for the ones with a headless CLI, chains their
reports together so a scan started here can feed the next tool automatically.

Run `python coven.py` to open the dashboard. Nothing here replaces reading
each tool's own README for what it actually does and how safe it is to use.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parent
TOOLS_DIR = ROOT / "tools"
WORKSPACE = ROOT / "workspace"


@dataclass(frozen=True)
class Tool:
    key: str
    label: str
    role: str
    dir: Path
    entry: str | None  # relative script with a headless CLI; None = console-only


TOOLS = [
    Tool("specter", "SPECTER", "passive recon", TOOLS_DIR / "specter", None),
    Tool("wraith", "WRAITH", "content & dir enum", TOOLS_DIR / "wraith", "wraith.py"),
    Tool("banshee", "BANSHEE", "HTTP fuzzer", TOOLS_DIR / "banshee", "banshee.py"),
    Tool("reaper", "REAPER", "SQLi/XSS/upload tester", TOOLS_DIR / "reaper", "reaper.py"),
]
TOOLS_BY_KEY = {t.key: t for t in TOOLS}


def workspace_for(target: str) -> Path:
    safe = "".join(c if c.isalnum() or c in ".-_" else "_" for c in target)
    path = WORKSPACE / safe
    path.mkdir(parents=True, exist_ok=True)
    return path


def report_path(target: str, tool_key: str) -> Path:
    return workspace_for(target) / f"{tool_key}.json"


def console_command(tool: Tool, target: str | None = None) -> list[str]:
    """How to launch this tool's own interactive console.

    WRAITH/BANSHEE/REAPER's consoles take no prefilled target (you type it
    in once they're open); SPECTER's does.
    """
    script = tool.entry or f"{tool.key}.py"
    args = [sys.executable, str(tool.dir / script)]
    if tool.key == "specter" and target:
        args.append(target)
    return args


def missing_tools() -> list[str]:
    """Submodule directories that are empty - setup hasn't been run (or finished)."""
    return [t.label for t in TOOLS if not any(t.dir.glob("*"))]


class PipelineError(Exception):
    pass


async def run_logged(args: list[str], cwd: Path, log, hub_env: dict[str, str] | None = None) -> int:
    env = {**os.environ, **hub_env} if hub_env else None
    log(f"$ {' '.join(args)}")
    process = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    async for raw in process.stdout:
        line = raw.decode(errors="replace").rstrip()
        if line:
            log(line)
    return await process.wait()


MAX_REAPER_TARGETS = 15  # REAPER tests one URL per invocation; cap how many of WRAITH's finds it loops over


async def run_full_chain(target: str, rate: float, log, hub_env: dict[str, str] | None = None) -> None:
    """The pipeline wired up today: WRAITH's content discovery feeds BANSHEE's
    --from-wraith (its own native batch mode) and, looped one URL at a time by
    COVEN itself, REAPER's SQLi/XSS testing - REAPER has no multi-URL input of
    its own, so this loop is COVEN's job, not a REAPER feature. Each tool is
    invoked exactly as its own CLI already supports; nothing here is special
    glue inside any one tool. SPECTER has no headless mode yet, so it isn't
    part of an automated chain - run it from its own panel and read its
    results yourself.
    """
    wraith, banshee, reaper = TOOLS_BY_KEY["wraith"], TOOLS_BY_KEY["banshee"], TOOLS_BY_KEY["reaper"]
    wraith_report = report_path(target, "wraith")
    banshee_report = report_path(target, "banshee")
    reaper_report = report_path(target, "reaper")
    if hub_env:
        # BANSHEE is invoked with --from-wraith (no single URL of its own) and
        # REAPER with one probe URL per WRAITH find (each with its own ?id=1)
        # - left alone, each would tag its hub pushes with that invocation's
        # own target string, not this chain's, so COVEN's live view (which
        # filters by this exact target) would never see them. COVEN_HUB_TARGET
        # lets each tool's hub push (not its own -o report, which keeps its
        # own accurate target) opt into the chain's shared identity instead.
        hub_env = {**hub_env, "COVEN_HUB_TARGET": target}

    log(f"[*] step 1/3: WRAITH content discovery on {target}")
    code = await run_logged(
        [sys.executable, "wraith.py", target, "--authorized", "-r", str(rate), "-o", str(wraith_report)],
        wraith.dir,
        log,
        hub_env,
    )
    if code != 0 or not wraith_report.exists():
        raise PipelineError(f"WRAITH exited with code {code}; no report to hand off")

    found = json.loads(wraith_report.read_text(encoding="utf-8")).get("results", [])
    log(f"[+] WRAITH found {len(found)} accessible path(s)")
    if not found:
        log("[-] nothing for BANSHEE/REAPER to test, stopping here")
        return

    log("[*] step 2/3: BANSHEE parameter/header fuzzing on WRAITH's finds")
    code = await run_logged(
        [
            sys.executable, "banshee.py", "--from-wraith", str(wraith_report), "-p", "params",
            "--authorized", "-r", str(rate), "-o", str(banshee_report),
        ],
        banshee.dir,
        log,
        hub_env,
    )
    banshee_hits = 0
    if code == 0 and banshee_report.exists():
        banshee_hits = len(json.loads(banshee_report.read_text(encoding="utf-8")).get("results", []))
        log(f"[+] BANSHEE found {banshee_hits} interesting result(s)")
    else:
        log(f"[!] BANSHEE step failed (exit {code}); continuing to REAPER anyway")

    urls = [r["url"] for r in found if isinstance(r.get("url"), str)][:MAX_REAPER_TARGETS]
    log(f"[*] step 3/3: REAPER SQLi/XSS testing, one call per URL, on {len(urls)} of WRAITH's finds")
    findings = []
    for i, url in enumerate(urls, 1):
        probe_url = url + ("&id=1" if "?" in url else "?id=1")
        log(f"  [{i}/{len(urls)}] {url}")
        scratch = reaper_report.with_name(f"_reaper_{i}.json")
        reaper_args = [
            sys.executable, "reaper.py", "-u", probe_url, "--sqli", "--xss",
            "--authorized", "-r", str(rate), "-o", str(scratch),
        ]
        code = await run_logged(reaper_args, reaper.dir, log, hub_env)
        if code == 0 and scratch.exists():
            findings += json.loads(scratch.read_text(encoding="utf-8")).get("findings", [])
        scratch.unlink(missing_ok=True)
    reaper_report.write_text(json.dumps({"target": target, "findings": findings}, indent=2), encoding="utf-8")
    log(
        f"[+] chain complete: {len(found)} path(s), {banshee_hits} BANSHEE hit(s), "
        f"{len(findings)} REAPER finding(s). See {workspace_for(target)}"
    )


def main() -> int:
    if missing := missing_tools():
        print(f"[!] not set up yet: {', '.join(missing)} is empty.")
        print("    Run setup.ps1 (Windows) or setup.sh (Linux/macOS) first.")
        return 2
    from ui import run_ui

    return run_ui()


if __name__ == "__main__":
    sys.exit(main())

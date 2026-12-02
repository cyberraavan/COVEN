"""COVEN // mission control.

An EDEX-UI-style full-screen dashboard: a grid of panels, one per tool,
showing live status, with a SHROUD status strip and a chained-pipeline
runner underneath. Not a copy of any one tool's console shape - this is the
"home screen" that launches them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Input, Label, RichLog, Static

from coven import TOOLS, WORKSPACE, PipelineError, console_command, report_path, run_full_chain, workspace_for
from hub import Hub

ICE = "#9fd8ff"
MAIN = "#e8e8e8"
DIM = "#4a5a66"
RED = "#ff3864"
AMBER = "#ffd166"
ACID = "#9fef00"
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
DEFAULT_RATE = 20.0

BOOT_LINES = [
    "COVEN v0.1 // mission control",
    "loading SPECTER, WRAITH, BANSHEE, REAPER",
    "checking SHROUD (Tor circuit rotation)",
    "every target must be inside an authorized scope",
]


def read_report(target: str, tool_key: str) -> dict | None:
    path = report_path(target, tool_key)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def summarize_report(tool_key: str, data: dict) -> str:
    if tool_key == "wraith":
        return f"{len(data.get('results', []))} path(s) found"
    if tool_key == "reaper":
        return f"{len(data.get('findings', []))} finding(s)"
    if tool_key == "banshee":
        return f"{len(data.get('results', []))} hit(s)"
    return "report present"


class RunGate(ModalScreen[bool]):
    """One confirmation for a whole chain, instead of one per tool."""

    BINDINGS = [Binding("escape", "deny", "Abort")]

    def __init__(self, title: str, body: str) -> None:
        super().__init__()
        self.title_text = title
        self.body_text = body

    def compose(self) -> ComposeResult:
        with Vertical(id="gate"):
            yield Label(self.title_text, id="gate-title")
            yield Static(Text(self.body_text, style=MAIN), id="gate-body")
            with Horizontal(id="gate-buttons"):
                yield Button("AUTHORIZED", id="gate-yes")
                yield Button("ABORT", id="gate-no")

    @on(Button.Pressed, "#gate-yes")
    def confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#gate-no")
    def action_deny(self) -> None:
        self.dismiss(False)


class ToolPanel(Static):
    """One tile in the grid: a tool's name, role, and last-known status."""

    def __init__(self, key: str, label: str, role: str) -> None:
        super().__init__(id=f"panel-{key}")
        self.key = key
        self.role = role
        self.label_text = label
        self.status = "idle"
        self.detail = "no report yet"

    def render_tile(self) -> Text:
        colors = {"idle": DIM, "running": AMBER, "done": ACID, "failed": RED}
        text = Text()
        text.append(f" {self.label_text}\n", style=f"bold {ICE}")
        text.append(f" {self.role}\n", style=DIM)
        text.append(f" [{self.status.upper()}] ", style=f"bold {colors[self.status]}")
        text.append(self.detail, style=MAIN)
        return text

    def on_mount(self) -> None:
        self.update(self.render_tile())

    def set_status(self, status: str, detail: str) -> None:
        self.status, self.detail = status, detail
        self.update(self.render_tile())


class Coven(App):
    TITLE = "COVEN — mission control"
    CSS_PATH = "coven.tcss"
    BINDINGS = [
        Binding("ctrl+l", "clear_log", "Clear log", priority=True),
        Binding("ctrl+q", "quit", "Quit", priority=True),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.current_target: str | None = None
        self.authorized: set[str] = set()
        self.shroud_process: subprocess.Popen | None = None
        self.shroud_status = "checking"
        self.hub: Hub | None = None
        self._spin = 0

    def compose(self) -> ComposeResult:
        yield Static(id="brand")
        with Horizontal(id="command"):
            yield Static("target", id="prompt")
            yield Input(placeholder="example.com or https://example.com/", id="target")
            yield Button("RUN FULL CHAIN", id="chain")
        with Grid(id="panels"):
            for tool in TOOLS:
                yield ToolPanel(tool.key, tool.label, tool.role)
        yield Static(id="shroud-status")
        yield RichLog(id="opslog", wrap=True)
        yield Static(id="status")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#brand", Static).update(
            Text.assemble(("COVEN", f"bold {ICE}"), ("  //  mission control, made by CyberRaavan", DIM))
        )
        self.query_one("#target", Input).focus()
        self.set_interval(0.1, self.render_status)
        self.boot()
        self.check_shroud()
        self.start_hub()

    @work(group="hub")
    async def start_hub(self) -> None:
        """A fresh random token every run (see hub.py's own security notes);
        never written to disk, only ever held by this process and whatever
        child process COVEN itself launches with it in its environment."""
        WORKSPACE.mkdir(parents=True, exist_ok=True)
        self.hub = Hub(WORKSPACE)
        port = await self.hub.start()
        self.log_line(f"[+] hub listening on 127.0.0.1:{port} (local only, token-protected)", ICE)

    @work(group="boot")
    async def boot(self) -> None:
        for line in BOOT_LINES:
            self.log_line(f"[*] {line}", DIM)
            await asyncio.sleep(0.2)
        self.log_line("[>] type a target, press a panel's LAUNCH, or RUN FULL CHAIN", ICE)

    def log_line(self, message: str, style: str = MAIN) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.query_one("#opslog", RichLog).write(Text.assemble((f"[{stamp}] ", DIM), (message, style)))

    def render_status(self) -> None:
        self._spin = (self._spin + 1) % len(SPINNER)
        line = Text()
        line.append(" TARGET ", style=f"bold #000000 on {RED}")
        line.append(f" {self.current_target or '--'} ", style=f"bold {ICE}")
        self.query_one("#status", Static).update(line)
        shroud = Text()
        shroud.append(" SHROUD ", style=f"bold #000000 on {ACID if self.shroud_status == 'active' else DIM}")
        label = {"checking": "checking...", "active": "Tor rotating", "offline": "Tor not detected"}[self.shroud_status]
        shroud.append(f" {label} ", style=f"bold {ICE}")
        self.query_one("#shroud-status", Static).update(shroud)

    # -------------------------------------------------------------- SHROUD

    @work(exclusive=True, group="shroud")
    async def check_shroud(self) -> None:
        shroud_dir = Path(__file__).parent / "tools" / "shroud"
        process = await asyncio.create_subprocess_exec(
            sys.executable, "shroud.py", "--once", cwd=shroud_dir,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        output = (await process.stdout.read()).decode(errors="replace")
        if process.returncode == 0:
            self.shroud_status = "active"
            self.log_line("[+] SHROUD: Tor reachable, starting background rotation", ACID)
            self.shroud_process = subprocess.Popen(
                [sys.executable, "shroud.py"], cwd=shroud_dir,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        else:
            self.shroud_status = "offline"
            self.log_line(f"[!] SHROUD: {output.strip() or 'Tor not reachable'} - continuing without it", AMBER)

    def on_unmount(self) -> None:
        if self.shroud_process and self.shroud_process.poll() is None:
            self.shroud_process.terminate()
        if self.hub:
            asyncio.ensure_future(self.hub.stop())

    # ----------------------------------------------------------- launching

    def panel(self, key: str) -> ToolPanel:
        return self.query_one(f"#panel-{key}", ToolPanel)

    @on(Button.Pressed)
    def handle_button(self, event: Button.Pressed) -> None:
        if event.button.id == "chain":
            self.start_chain()

    def on_key(self, event) -> None:
        keys = {"1": "specter", "2": "wraith", "3": "banshee", "4": "reaper"}
        if event.key in keys:
            self.launch_console(keys[event.key])

    def launch_console(self, key: str) -> None:
        from coven import TOOLS_BY_KEY

        tool = TOOLS_BY_KEY[key]
        target = self.query_one("#target", Input).value.strip() or None
        args = console_command(tool, target)
        self.log_line(f"[*] launching {tool.label}'s own console (close it to come back here)", ICE)
        with self.suspend():
            subprocess.run(args, cwd=tool.dir)
        self.log_line(f"[+] back from {tool.label}", ICE)
        if target:
            self.refresh_panel(key, target)

    def refresh_panel(self, key: str, target: str) -> None:
        data = read_report(target, key)
        if data:
            self.panel(key).set_status("done", summarize_report(key, data))

    # ----------------------------------------------------------------- chain

    def start_chain(self) -> None:
        raw = self.query_one("#target", Input).value.strip()
        if not raw:
            self.log_line("[!] type a target first", f"bold {RED}")
            return
        parts = urlsplit(raw if "://" in raw else f"https://{raw}")
        if not parts.hostname:
            self.log_line("[!] not a valid target", f"bold {RED}")
            return
        target_url = f"{parts.scheme}://{parts.netloc}/"
        host = parts.hostname

        def go() -> None:
            self.current_target = target_url
            self.run_chain(target_url)

        if host in self.authorized:
            go()
            return

        body = (
            f"target  {target_url}\n\n"
            "Runs WRAITH's content discovery, feeds every path it finds into BANSHEE's "
            "parameter/header fuzzing, and tests up to 15 of them with REAPER's SQLi/XSS "
            "checks. SPECTER has no headless mode yet - run it from its own panel (key 1) "
            "and read its results yourself.\n\n"
            "Confirm this host is inside an authorized engagement scope."
        )

        def on_gate(confirmed: bool | None) -> None:
            if confirmed:
                self.authorized.add(host)
                go()
            else:
                self.log_line("[-] aborted: target not confirmed in scope", AMBER)

        self.push_screen(RunGate("[ RULES OF ENGAGEMENT: FULL CHAIN ]", body), on_gate)

    async def _poll_hub(self, target_url: str) -> None:
        """Runs alongside the chain: shows findings/URLs the moment a tool
        pushes them to the hub, instead of only once each stage's -o file is
        written. Purely a live view - the file-based reports remain the
        actual data the chain hands from one tool to the next."""
        if not self.hub:
            return
        async with httpx.AsyncClient(timeout=3.0) as client:
            headers = {"Authorization": f"Bearer {self.hub.token}"}
            base = f"http://127.0.0.1:{self.hub.port}"
            since_findings = since_urls = 0

            async def poll_once() -> None:
                nonlocal since_findings, since_urls
                resp = await client.get(
                    f"{base}/api/findings", params={"target": target_url, "since": since_findings}, headers=headers
                )
                for row in resp.json()["rows"]:
                    since_findings = max(since_findings, row["id"])
                    style = {"high": f"bold {RED}", "medium": AMBER}.get(row["severity"], ICE)
                    self.log_line(f"[hub] {row['tool']} {row['severity']}: {row['detail']} ({row['url']})", style)
                resp = await client.get(
                    f"{base}/api/urls", params={"target": target_url, "since": since_urls}, headers=headers
                )
                for row in resp.json()["rows"]:
                    since_urls = max(since_urls, row["id"])
                    self.log_line(f"[hub] {row['tool']} found {row['url']} ({row['status']})", DIM)

            try:
                while True:
                    await asyncio.sleep(1.0)
                    with contextlib.suppress(httpx.HTTPError):
                        await poll_once()
            except asyncio.CancelledError:
                # The chain cancels this the instant run_full_chain returns,
                # which can be under a second after the last tool's hub push
                # landed (each tool awaits its own pushes before its process
                # exits) - one last poll here, instead of dropping whatever
                # arrived in that final window on the floor.
                with contextlib.suppress(httpx.HTTPError):
                    await poll_once()
                raise

    @work(exclusive=True, group="chain")
    async def run_chain(self, target_url: str) -> None:
        self.panel("wraith").set_status("running", "discovering content...")
        self.panel("banshee").set_status("idle", "waiting for WRAITH")
        self.panel("reaper").set_status("idle", "waiting for WRAITH")
        hub_env = None
        if self.hub:
            hub_env = {"COVEN_HUB_URL": f"http://127.0.0.1:{self.hub.port}", "COVEN_HUB_TOKEN": self.hub.token}
        poller = asyncio.create_task(self._poll_hub(target_url)) if self.hub else None
        try:
            await run_full_chain(target_url, DEFAULT_RATE, self.log_line, hub_env)
        except PipelineError as exc:
            self.log_line(f"[x] chain stopped: {exc}", f"bold {RED}")
            self.panel("wraith").set_status("failed", str(exc)[:60])
            return
        finally:
            if poller:
                poller.cancel()
            data = read_report(target_url, "wraith")
            if data:
                self.panel("wraith").set_status("done", summarize_report("wraith", data))
            banshee_data = read_report(target_url, "banshee")
            if banshee_data:
                self.panel("banshee").set_status("done", summarize_report("banshee", banshee_data))
        data = read_report(target_url, "reaper")
        if data:
            self.panel("reaper").set_status("done", summarize_report("reaper", data))
        self.log_line(f"[*] chain complete. Reports in {workspace_for(target_url)}", f"bold {ICE}")

    def action_clear_log(self) -> None:
        self.query_one("#opslog", RichLog).clear()


def run_ui() -> int:
    Coven().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_ui())

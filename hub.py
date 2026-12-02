"""COVEN's live hub: a small, local-only, token-authenticated API that tools
can push findings to as they happen, instead of only writing a JSON report
at the very end. Every tool keeps working completely on its own with its
existing -o file output; pushing to the hub is a purely optional extra, only
used when COVEN itself starts a tool and hands it a hub URL and token.

Security, by design, not as an afterthought:
- Binds to 127.0.0.1 only. It is never reachable from the network, and this
  is not configurable - there is no flag to listen on 0.0.0.0.
- A fresh random token is generated every time the hub starts (secrets.
  token_urlsafe), never persisted, never reused across runs. Every request
  must send it as `Authorization: Bearer <token>`; anything else gets 401.
- All database access uses parameterized queries (this project tests other
  people's software for SQL injection; its own storage layer does not get
  to be the exception).
- Request bodies are size-capped and JSON-validated before anything touches
  the database.
- The database lives at workspace/hub.db, inside the gitignored workspace
  folder, and holds engagement data - treat that file as sensitive.
- Every text field a tool sends is stripped of non-printable characters
  before it is stored (see `_printable`). This data ultimately comes from
  whatever a target responds with (a URL, a reflected value, a header), and
  the whole point of this toolset is testing targets that may be malicious
  or compromised - a crafted response must not be able to plant terminal
  escape sequences or other control characters that could affect whatever
  later reads this data out of the hub (COVEN's own dashboard today, maybe
  something else tomorrow). Sanitizing at the write boundary protects every
  future reader, not just the one consumer that exists right now.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs

MAX_BODY = 64 * 1024
HOST = "127.0.0.1"


def _printable(text: str) -> str:
    """Strip non-printable characters, same rule WRAITH/BANSHEE/REAPER already
    apply to their own console output. Target-controlled text (a URL, a
    reflected value, a header) must never reach a terminal as a raw escape
    sequence, no matter what later reads it out of the hub."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _init_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.execute(
        """CREATE TABLE IF NOT EXISTS findings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target TEXT NOT NULL,
            tool TEXT NOT NULL,
            kind TEXT,
            severity TEXT,
            detail TEXT,
            url TEXT,
            created_at REAL NOT NULL
        )"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS urls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target TEXT NOT NULL,
            tool TEXT NOT NULL,
            url TEXT NOT NULL,
            status INTEGER,
            created_at REAL NOT NULL
        )"""
    )
    con.commit()
    return con


class Hub:
    """Owns the token, the database connection, and the asyncio server."""

    def __init__(self, workspace: Path) -> None:
        self.token = secrets.token_urlsafe(32)
        self.db = _init_db(workspace / "hub.db")
        self._server: asyncio.base_events.Server | None = None
        self.port = 0

    async def start(self, port: int = 0) -> int:
        self._server = await asyncio.start_server(self._handle, HOST, port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        self.db.close()

    # ------------------------------------------------------------- routing

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await reader.readline()
            if not request_line:
                return
            try:
                method, path, _ = request_line.decode().split(" ", 2)
            except ValueError:
                await self._respond(writer, 400, {"error": "bad request line"})
                return
            headers = {}
            for _ in range(100):  # a sane cap: no legitimate request needs more header lines than this
                line = await reader.readline()
                if line in (b"\r\n", b""):
                    break
                name, _, value = line.decode(errors="replace").partition(":")
                headers[name.strip().lower()] = value.strip()
            try:
                length = int(headers.get("content-length", "0") or "0")
            except ValueError:
                await self._respond(writer, 400, {"error": "bad content-length"})
                return
            if length > MAX_BODY:
                await self._respond(writer, 413, {"error": "body too large"})
                return
            body = await reader.readexactly(length) if length else b""

            if headers.get("authorization") != f"Bearer {self.token}":
                await self._respond(writer, 401, {"error": "missing or wrong token"})
                return

            await self._route(method, path, body, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def _route(self, method: str, path: str, body: bytes, writer: asyncio.StreamWriter) -> None:
        try:
            payload = json.loads(body) if body else {}
        except ValueError:
            await self._respond(writer, 400, {"error": "invalid JSON"})
            return
        if not isinstance(payload, dict):
            await self._respond(writer, 400, {"error": "expected a JSON object"})
            return

        if method == "POST" and path == "/api/findings":
            await self._add_finding(payload, writer)
        elif method == "POST" and path == "/api/urls":
            await self._add_url(payload, writer)
        elif method == "GET" and path.startswith("/api/findings"):
            await self._list(writer, "findings", path)
        elif method == "GET" and path.startswith("/api/urls"):
            await self._list(writer, "urls", path)
        else:
            await self._respond(writer, 404, {"error": "no such route"})

    # -------------------------------------------------------------- writes

    async def _add_finding(self, payload: dict, writer: asyncio.StreamWriter) -> None:
        target = _printable(str(payload.get("target", "")))[:500]
        tool = _printable(str(payload.get("tool", "")))[:50]
        if not target or not tool:
            await self._respond(writer, 400, {"error": "target and tool are required"})
            return
        self.db.execute(
            "INSERT INTO findings (target, tool, kind, severity, detail, url, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                target,
                tool,
                _printable(str(payload.get("kind", "")))[:100],
                _printable(str(payload.get("severity", "")))[:20],
                _printable(str(payload.get("detail", "")))[:4000],
                _printable(str(payload.get("url", "")))[:2000],
                time.time(),
            ),
        )
        self.db.commit()
        await self._respond(writer, 201, {"ok": True})

    async def _add_url(self, payload: dict, writer: asyncio.StreamWriter) -> None:
        target = _printable(str(payload.get("target", "")))[:500]
        tool = _printable(str(payload.get("tool", "")))[:50]
        url = _printable(str(payload.get("url", "")))[:2000]
        if not (target and tool and url):
            await self._respond(writer, 400, {"error": "target, tool and url are required"})
            return
        status = payload.get("status")
        status_value = int(status) if isinstance(status, int) else None
        self.db.execute(
            "INSERT INTO urls (target, tool, url, status, created_at) VALUES (?, ?, ?, ?, ?)",
            (target, tool, url, status_value, time.time()),
        )
        self.db.commit()
        await self._respond(writer, 201, {"ok": True})

    # --------------------------------------------------------------- reads

    async def _list(self, writer: asyncio.StreamWriter, table: str, path: str) -> None:
        # parse_qs decodes percent-encoding (a real target URL always contains
        # ':' and '/', which any proper HTTP client percent-encodes in a query
        # string) - a hand-rolled split()/partition() here previously compared
        # the still-encoded value against the plain one stored in the
        # database, so a target filter could never match a URL and this
        # endpoint silently always returned zero rows for one.
        query = parse_qs(path.partition("?")[2])
        target = query.get("target", [None])[0]
        try:
            since = int(query.get("since", ["0"])[0] or "0")
        except ValueError:
            await self._respond(writer, 400, {"error": "since must be an integer"})
            return
        sql = f"SELECT * FROM {table} WHERE id > ?"  # noqa: S608 - table is one of two hardcoded literals, never user input
        params: list = [since]
        if target:
            sql += " AND target = ?"
            params.append(target)
        sql += " ORDER BY id ASC LIMIT 500"
        cur = self.db.execute(sql, params)
        columns = [c[0] for c in cur.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]
        await self._respond(writer, 200, {"rows": rows})

    # ------------------------------------------------------------- helpers

    async def _respond(self, writer: asyncio.StreamWriter, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        reason = {
            200: "OK", 201: "Created", 400: "Bad Request", 401: "Unauthorized",
            404: "Not Found", 413: "Payload Too Large",
        }
        writer.write(
            f"HTTP/1.1 {status} {reason.get(status, '')}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()

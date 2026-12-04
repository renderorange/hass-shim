#!/usr/bin/env python3
"""Phase 0 stub of the Home Assistant Supervisor API.

One hypothesis under test:

    HA's `hassio` integration talks to Supervisor over plain HTTP + a bearer
    token, and nothing else. A stub on a host named `supervisor` is therefore
    enough for HA to boot as a Supervised install and render an Add-on Store.

Evidence and the full endpoint inventory: ../docs/supervisor-api-contract.md

The stub is deliberately dumb. It answers the nine calls HA makes on the first
coordinator refresh with plausible-but-empty data, logs every request it
receives, and shouts loudly about anything it does not recognise. The log is
the actual deliverable: it tells you which Supervisor assumptions HA cannot
live without.

Run it on the Docker host:

    SUPERVISOR_TOKEN=shim-token ./spike/stub_supervisor.py --port 8124

Then, in the Home Assistant container's compose file:

    environment:
      - SUPERVISOR=supervisor:8124
      - SUPERVISOR_TOKEN=shim-token
    extra_hosts:
      - "supervisor:10.0.0.101"

No dependencies beyond the standard library. Move to aiohttp only when the
spike needs websockets or request streaming.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

SHIM_VERSION = "0.0.1"

# Host facts, read off `mean` so the payloads are not obviously fake.
ARCH = "amd64"
MACHINE = "qemux86-64"
MACHINE_ID = "46ca8c16e0d94e248c52a6a821ab4f32"
HOSTNAME = "mean"
KERNEL = "6.1.0-57-amd64"
OPERATING_SYSTEM = "Debian GNU/Linux 12 (bookworm)"
DOCKER_VERSION = "29.10.1"
TIMEZONE = "America/New_York"
IP_ADDRESS = "10.0.0.101"
HA_VERSION = "2026.11.3"
STARTUP_TIME = time.time()

# Deliberate placeholders: /var/lib/docker is not on /, so these are not the
# real numbers. They only need to be floats.
DISK_TOTAL = 512 * 1024**3
DISK_FREE = 300 * 1024**3
DISK_USED = DISK_TOTAL - DISK_FREE


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def root_info() -> dict[str, Any]:
    """GET /info -- the single most important payload in the shim.

    `hassos: None` is what makes HA treat this as a *Supervised* install rather
    than Home Assistant OS. It suppresses the OS entity, the OS update entity
    and OS device registration. An empty `features` list means the shim is
    never asked to reboot, shut down or manage time.
    """
    return {
        "supervisor": HA_VERSION,
        "homeassistant": HA_VERSION,
        "hassos": None,
        "docker": DOCKER_VERSION,
        "hostname": HOSTNAME,
        "operating_system": OPERATING_SYSTEM,
        "features": [],
        "machine": MACHINE,
        "machine_id": MACHINE_ID,
        "arch": ARCH,
        "state": "running",
        "supported_arch": [ARCH],
        "supported": True,
        "channel": "stable",
        "logging": "info",
        "timezone": TIMEZONE,
    }


def core_info() -> dict[str, Any]:
    """GET /core/info"""
    return {
        "version": HA_VERSION,
        "version_latest": HA_VERSION,
        "update_available": False,
        "machine": MACHINE,
        "ip_address": IP_ADDRESS,
        "arch": ARCH,
        "image": "ghcr.io/home-assistant/home-assistant:stable",
        "boot": True,
        "port": 8123,
        "ssl": False,
        "watchdog": True,
        "audio_input": None,
        "audio_output": None,
        "backups_exclude_database": False,
        "duplicate_log_file": False,
    }


def supervisor_info() -> dict[str, Any]:
    """GET /supervisor/info"""
    return {
        "version": HA_VERSION,
        "version_latest": HA_VERSION,
        "update_available": False,
        "channel": "stable",
        "arch": ARCH,
        "supported": True,
        "healthy": True,
        "ip_address": IP_ADDRESS,
        "timezone": TIMEZONE,
        "logging": "info",
        "debug": False,
        "debug_block": False,
        "diagnostics": True,
        "auto_update": False,
        "country": "US",
        "detect_blocking_io": False,
        "feature_flags": {},
    }


def os_info() -> dict[str, Any]:
    """GET /os/info -- fetched even when hassos is null, then discarded."""
    return {
        "version": None,
        "version_latest": None,
        "version_pending": None,
        "update_available": False,
        "board": None,
        "boot": None,
        "data_disk": None,
        "boot_slots": {},
    }


def host_info() -> dict[str, Any]:
    """GET /host/info"""
    return {
        "agent_version": None,
        "apparmor_version": None,
        "chassis": "desktop",
        "virtualization": None,
        "cpe": None,
        "deployment": "production",
        "disk_free": float(DISK_FREE),
        "disk_total": float(DISK_TOTAL),
        "disk_used": float(DISK_USED),
        "disk_life_time": None,
        "features": [],
        "hostname": HOSTNAME,
        "llmnr_hostname": HOSTNAME,
        "kernel": KERNEL,
        "operating_system": OPERATING_SYSTEM,
        "timezone": TIMEZONE,
        "dt_utc": _now(),
        "dt_synchronized": True,
        "use_ntp": True,
        "startup_time": STARTUP_TIME,
        "boot_timestamp": int(STARTUP_TIME),
        "broadcast_llmnr": True,
        "broadcast_mdns": True,
    }


def network_info() -> dict[str, Any]:
    """GET /network/info -- no interfaces, but the docker block is required."""
    return {
        "interfaces": [],
        "docker": {
            "interface": "hassio",
            "address": "172.30.32.0/23",
            "gateway": "172.30.32.1",
            "dns": "127.0.0.11",
        },
        "host_internet": True,
        "supervisor_internet": True,
    }


def store_info() -> dict[str, Any]:
    """GET /store -- empty in phase 0; this is what the Store panel renders."""
    return {"addons": [], "repositories": []}


def ingress_panels() -> dict[str, Any]:
    """GET /ingress/panels -- fetched on every coordinator refresh."""
    return {"panels": {}}


def mounts_info() -> dict[str, Any]:
    """GET /mounts -- fetched unconditionally, even with no mount feature."""
    return {"default_backup_mount": None, "mounts": []}


def addons_list() -> dict[str, Any]:
    """GET /addons"""
    return {"addons": []}


def jobs_info() -> dict[str, Any]:
    """GET /jobs/info -- polled by SupervisorJobsCoordinator."""
    return {"ignore_conditions": [], "jobs": []}


def discovery_list() -> dict[str, Any]:
    """GET /discovery -- read once by hassio.discovery at startup."""
    return {"discovery": []}


def resolution_info() -> dict[str, Any]:
    """GET /resolution/info -- health issues; empty means "nothing is wrong"."""
    return {
        "suggestions": [],
        "unsupported": [],
        "unhealthy": [],
        "issues": [],
        "checks": [],
    }


ROUTES: dict[str, Callable[[], dict[str, Any]]] = {
    "/info": root_info,
    "/core/info": core_info,
    "/supervisor/info": supervisor_info,
    "/supervisor/ping": lambda: {},
    "/os/info": os_info,
    "/host/info": host_info,
    "/network/info": network_info,
    "/store": store_info,
    "/ingress/panels": ingress_panels,
    "/mounts": mounts_info,
    "/addons": addons_list,
    "/jobs/info": jobs_info,
    "/discovery": discovery_list,
    "/resolution/info": resolution_info,
    "/available_updates": lambda: {"available_updates": []},
}

# Plain-text routes, not JSON envelopes.
TEXT_ROUTES: dict[str, Callable[[], str]] = {
    "/core/logs/latest": lambda: "\n".join(
        [
            "[shim] hass-shim is answering /core/logs/latest",
            "[shim] this text is what HA registers as its log reader",
        ]
    ),
    # 0.11.0 moved the log reader behind a streaming helper that addresses
    # `core/logs` (with ?latest=true) instead of the literal `core/logs/latest`.
    "/core/logs": lambda: "\n".join(
        [
            "[shim] hass-shim is answering the streaming /core/logs endpoint",
            "[shim] one line is enough; the client reads until the stream ends",
        ]
    ),
}


class StubServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        token: str,
        allow_any_token: bool,
        log_file: str | None,
    ) -> None:
        super().__init__(address, StubHandler)
        self.token = token
        self.allow_any_token = allow_any_token
        self.log_file = log_file


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: StubServer
    server_version = f"hass-shim/{SHIM_VERSION}"

    def log_message(self, fmt: str, *args: Any) -> None:
        """Silence the default combined-format log; we write our own."""

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        path, _, query = self.path.partition("?")
        source = self.headers.get("X-Hass-Source", "-")

        if not self._authorised():
            self._log(f"!! {method} {path} 401 auth=BAD src={source}")
            self._send_json(
                401,
                {
                    "result": "error",
                    "message": "Unauthorized",
                    "error_key": "unauthorized",
                },
            )
            return

        # Drain the body before any early return: a GET can carry one too.
        body = self._read_body()

        if method == "GET" and path in TEXT_ROUTES:
            body = TEXT_ROUTES[path]()
            self._log(f"   {method} {path} 200 text src={source}")
            self._send_text(200, body)
            return

        if method == "GET" and path in ROUTES:
            self._log(f"   {method} {path} 200 src={source}")
            self._send_json(200, {"result": "ok", "data": ROUTES[path]()})
            return

        if method == "POST" and body:
            self._log(f"      body: {body[:400]}")
        if method == "POST":
            # Accept and record rather than fail: the point is to see what HA
            # asks for, not to pretend the shim can do it.
            self._log(f"?  {method} {path} 200 NO-OP src={source}")
            self._send_json(200, {"result": "ok", "data": {}})
            return

        self._log(f"!! {method} {path} 404 UNIMPLEMENTED src={source}")
        self._send_json(
            404,
            {
                "result": "error",
                "message": f"hass-shim: not implemented: {method} {path}",
                "error_key": "not_found",
            },
        )

    def _authorised(self) -> bool:
        if self.server.allow_any_token:
            return True
        return self.headers.get("Authorization") == f"Bearer {self.server.token}"

    def _read_body(self) -> str:
        """Read the whole request body, whatever the method, so nothing leaks.

        The Supervisor client sends a JSON body even on some GETs (aiohttp's
        ``json=payload`` with ``payload={}``) and may send chunked bodies. Any
        unread byte stays in ``rfile`` and corrupts the next request line on a
        keep-alive socket, which the stdlib then rejects with an unlogged 501
        (e.g. ``Unsupported method ('{}GET')``). If a body cannot be fully
        consumed, drop the connection instead of poisoning it.
        """
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            return self._read_chunked_body()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return ""
        if length <= 0:
            return ""
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                self.close_connection = True
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks).decode("utf-8", "replace")

    def _read_chunked_body(self) -> str:
        chunks: list[bytes] = []
        while True:
            line = self.rfile.readline(65537)
            if not line:
                self.close_connection = True
                break
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                self.close_connection = True
                break
            if size == 0:
                while True:  # discard trailers up to the blank line
                    trailer = self.rfile.readline(65537)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            data = self.rfile.read(size)
            if len(data) < size:
                self.close_connection = True
                break
            chunks.append(data)
            self.rfile.read(2)  # CRLF after each chunk
        return b"".join(chunks).decode("utf-8", "replace")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, status: int, text: str) -> None:
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _log(self, line: str) -> None:
        stamped = f"{datetime.now().strftime('%H:%M:%S')} {line}"
        print(stamped, flush=True)
        if self.server.log_file:
            with open(self.server.log_file, "a", encoding="utf-8") as handle:
                handle.write(stamped + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 0 Supervisor API stub.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8124)
    parser.add_argument(
        "--token",
        default=os.environ.get("SUPERVISOR_TOKEN", "shim-token"),
        help="expected bearer token (default: $SUPERVISOR_TOKEN)",
    )
    parser.add_argument(
        "--allow-any-token",
        action="store_true",
        help="accept any bearer token; isolates auth problems from path problems",
    )
    parser.add_argument("--log-file", default=None, help="also append request log here")
    args = parser.parse_args()

    server = StubServer(
        (args.host, args.port), args.token, args.allow_any_token, args.log_file
    )
    print(f"hass-shim {SHIM_VERSION} listening on {args.host}:{args.port}")
    print(f"  token: {'<any>' if args.allow_any_token else args.token}")
    print("  HA needs both environment variables:")
    print(f"    SUPERVISOR=supervisor:{args.port}")
    print(f"    SUPERVISOR_TOKEN={args.token}")
    print("  smoke test:")
    print(
        f"    curl -s -H 'Authorization: Bearer {args.token}' "
        f"http://127.0.0.1:{args.port}/info"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
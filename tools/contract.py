#!/usr/bin/env python3
"""Keep the shim's contract honest against the HA actually being run.

`docs/supervisor-api-contract.md` is a snapshot. Snapshots rot: HA upgrades,
`aiohasupervisor` gains or renames endpoints, a model gains a required field.
This tool turns "is the contract still true?" into a command.

    ./tools/contract.py snapshot --remote blaine@10.0.0.101
    ./tools/contract.py verify   --remote blaine@10.0.0.101

`snapshot` records, from the running Home Assistant container:

- the HA and `aiohasupervisor` versions
- every endpoint the client library can call
- every field of every response model, and whether it is required

`verify` compares the live container against the newest recorded snapshot and
against the stub itself, then validates the stub's own payloads through the real
mashumaro models. It exits non-zero on drift, so it can run after any upgrade.

Three kinds of drift, three different fixes:

| Finding | Meaning |
|---|---|
| endpoint we serve is gone from the client | removed or renamed upstream — route is dead |
| endpoint the client can call that we do not serve | informational; the shim serves a subset |
| payload fails model validation | a field was added, renamed, or made required |
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import pprint
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
CONTRACT_DIR = REPO / "contract"
STUB = REPO / "spike" / "stub_supervisor.py"

# Which model parses which reply. Hand-maintained: it is the shim's own claim
# about what it serves, not something derivable from the client.
MODELS: dict[str, tuple[str, str]] = {
    "/info": ("root", "RootInfo"),
    "/core/info": ("homeassistant", "HomeAssistantInfo"),
    "/supervisor/info": ("supervisor", "SupervisorInfo"),
    "/os/info": ("os", "OSInfo"),
    "/host/info": ("host", "HostInfo"),
    "/network/info": ("network", "NetworkInfo"),
    "/store": ("addons", "StoreInfo"),
    "/ingress/panels": ("ingress", "IngressPanels"),
    "/mounts": ("mounts", "MountsInfo"),
    "/addons": ("addons", "AddonsList"),
    "/jobs/info": ("jobs", "JobsInfo"),
    "/discovery": ("discovery", "DiscoveryList"),
    "/resolution/info": ("resolution", "ResolutionInfo"),
    "/available_updates": ("root", "AvailableUpdates"),
}

# Served by the integration directly through HassIO.send_command, so they are
# absent from the aiohasupervisor inventory by design.
NOT_IN_CLIENT = {"/core/logs/latest"}

PROBE = r'''
import ast, json, os, pathlib, re
from importlib import metadata

try:
    import aiohasupervisor
    default_pkg = pathlib.Path(aiohasupervisor.__file__).parent
except Exception:
    default_pkg = None

# Tests point this at a synthetic tree so fixtures do not depend on the
# installed package version.
override = os.environ.get("HASS_SHIM_CLIENT_ROOT")
pkg = pathlib.Path(override) if override else default_pkg
if pkg is None:
    raise SystemExit("aiohasupervisor is not installed and HASS_SHIM_CLIENT_ROOT is unset")

path_ok = re.compile(r'^[a-z0-9/{}._-]+$')

AREAS = [
    "addons", "backups", "discovery", "homeassistant", "host", "ingress",
    "jobs", "mounts", "network", "os", "resolution", "store", "supervisor",
    "time",
]
VERBS = {"get", "post", "put", "delete", "ws"}


def uri_of(call):
    if not call.args:
        return None
    arg = call.args[0]
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if isinstance(arg, ast.JoinedStr):
        parts = []
        for value in arg.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            else:
                parts.append("{" + ast.unparse(value.value) + "}")
        return "".join(parts)
    return None


def target_uri(call):
    """The endpoint a call addresses, directly or via a shared helper.

    `self._client.get("core/info")` is the direct form. The other form passes
    the path as an argument to a private helper that does the streaming:

        self._logs("core/logs", ...)

    Both must be seen, or an endpoint that moved behind a helper disappears from
    the contract without any diff to notice it.
    """
    if not isinstance(call.func, ast.Attribute):
        return None
    uri = uri_of(call)
    if uri is None:
        return None
    if call.func.attr in VERBS:
        return uri
    if call.func.attr.startswith("_") and "/" in uri:
        return uri
    return None


endpoints = set()
for source in sorted(pkg.glob("*.py")):
    for node in ast.walk(ast.parse(source.read_text(errors="ignore"))):
        if isinstance(node, ast.Call):
            found = target_uri(node)
            if found and path_ok.match(found):
                endpoints.add(found)


# client method -> endpoint, so call sites in the integration can be resolved.
methods = {}
for area in AREAS:
    source = pkg / (area + ".py")
    if not source.is_file():
        continue
    for cls in ast.parse(source.read_text(errors="ignore")).body:
        if not isinstance(cls, ast.ClassDef):
            continue
        for fn in cls.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    found = target_uri(node)
                    if found:
                        methods[area + "." + fn.name] = found
                        break

core = pathlib.Path(
    os.environ.get("HASS_SHIM_CORE_DIR") or "/usr/src/homeassistant/homeassistant"
)
calls = {}
raw_calls = set()
integration = core / "components" / "hassio"
if integration.is_dir():
    area_re = re.compile(r"\.(" + "|".join(AREAS) + r")\.([a-z_]+)\(")
    raw_re = re.compile(r"send_command\(\s*f?[\"']/([a-z0-9/{}._-]+)")
    for source in sorted(integration.glob("*.py")):
        text = source.read_text(errors="ignore")
        for match in area_re.finditer(text):
            key = match.group(1) + "." + match.group(2)
            if key in methods:
                calls[key] = methods[key]
        for match in raw_re.finditer(text):
            raw_calls.add(match.group(1))

classes = {}
for source in sorted((pkg / "models").glob("*.py")):
    tree = ast.parse(source.read_text(errors="ignore"))
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        fields = {}
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fields[stmt.target.id] = (
                    "optional" if stmt.value is not None else "required"
                )
        if fields:
            classes[node.name] = fields

def _version(package: str, fallback_env: str) -> str:
    try:
        return metadata.version(package)
    except Exception:
        return os.environ.get(fallback_env, "unknown")

print(json.dumps({
    "homeassistant": _version("homeassistant", "HASS_SHIM_HA_VERSION"),
    "aiohasupervisor": _version("aiohasupervisor", "HASS_SHIM_CLIENT_VERSION"),
    "endpoints": sorted(endpoints),
    "calls": calls,
    "raw_calls": sorted(raw_calls),
    "classes": classes,
}))
'''


def run_probe(remote: str | None, container: str, program: str) -> str:
    cmd: list[str] = []
    if remote:
        cmd += ["ssh", "-o", "BatchMode=yes", remote]
    cmd += ["docker", "exec", "-i", container, "python3", "-"]
    result = subprocess.run(
        cmd, input=program, text=True, capture_output=True, check=False
    )
    if result.returncode != 0:
        sys.exit(f"probe failed in {container}:\n{result.stderr.strip()}")
    return result.stdout


def load_snapshot(remote: str | None, container: str) -> dict[str, Any]:
    return json.loads(run_probe(remote, container, PROBE))


def snapshot_name(data: dict[str, Any]) -> str:
    return (
        f"{data['homeassistant']}_aiohasupervisor-{data['aiohasupervisor']}.json"
    )


def load_stub() -> Any:
    spec = importlib.util.spec_from_file_location("stub", STUB)
    if spec is None or spec.loader is None:
        sys.exit(f"cannot load {STUB}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_payloads(
    remote: str | None, container: str, stub: Any
) -> list[str]:
    payloads = {path: fn() for path, fn in stub.ROUTES.items()}
    imports = "\n".join(
        f"from aiohasupervisor.models.{mod} import {name}"
        for path, (mod, name) in MODELS.items()
        if path in payloads
    )
    checks = "\n".join(
        f'    "{path}": {name},'
        for path, (_, name) in MODELS.items()
        if path in payloads
    )
    program = f'''
import json
{imports}

PAYLOADS = json.loads({json.dumps(json.dumps(payloads))})
MAP = {{
{checks}
}}

failed = []
for path, cls in MAP.items():
    try:
        cls.from_dict(PAYLOADS[path])
    except Exception as err:
        failed.append((path, cls.__name__, f"{{type(err).__name__}}: {{err}}"[:240]))
print(json.dumps(failed))
'''
    raw = run_probe(remote, container, program).strip().splitlines()[-1]
    return [
        f"{path} as {name}: {message}"
        for path, name, message in json.loads(raw)
    ]


def cmd_snapshot(args: argparse.Namespace) -> int:
    data = load_snapshot(args.remote, args.container)
    CONTRACT_DIR.mkdir(exist_ok=True)
    target = CONTRACT_DIR / snapshot_name(data)
    target.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    print(f"recorded {target.relative_to(REPO)}")
    print(f"  homeassistant {data['homeassistant']}, "
          f"aiohasupervisor {data['aiohasupervisor']}")
    print(f"  {len(data['endpoints'])} endpoints, {len(data['classes'])} models")
    return 0


def newest_snapshot() -> Path | None:
    if not CONTRACT_DIR.is_dir():
        return None
    files = sorted(CONTRACT_DIR.glob("*.json"))
    return files[-1] if files else None


def snapshot_for(live: dict[str, Any]) -> Path | None:
    """Prefer the snapshot recorded for this exact version pair."""
    if not CONTRACT_DIR.is_dir():
        return None
    exact = CONTRACT_DIR / snapshot_name(live)
    if exact.is_file():
        return exact
    return newest_snapshot()


def diff_snapshots(
    baseline: dict[str, Any],
    live: dict[str, Any],
    label: str = "",
    served: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return (failures, notes) comparing a recorded contract to a live one."""
    problems: list[str] = []
    notes: list[str] = []
    suffix = f" (recorded in {label})" if label else ""

    if baseline.get("homeassistant") != live.get("homeassistant"):
        notes.append(
            f"HA {baseline.get('homeassistant')} -> {live.get('homeassistant')}{suffix}"
        )
    if baseline.get("aiohasupervisor") != live.get("aiohasupervisor"):
        notes.append(
            f"aiohasupervisor {baseline.get('aiohasupervisor')} -> "
            f"{live.get('aiohasupervisor')}{suffix}"
        )

    added = sorted(set(live.get("endpoints", [])) - set(baseline.get("endpoints", [])))
    removed = sorted(
        set(baseline.get("endpoints", [])) - set(live.get("endpoints", []))
    )
    for endpoint in added:
        notes.append(f"new endpoint available: {endpoint}")
    for endpoint in removed:
        problems.append(f"endpoint no longer offered by the client: {endpoint}")

    for cls, fields in sorted(live.get("classes", {}).items()):
        before = baseline.get("classes", {}).get(cls)
        if before is None:
            notes.append(f"new model: {cls}")
            continue
        for field, requirement in sorted(fields.items()):
            if field not in before:
                notes.append(f"{cls}.{field} added ({requirement})")
            elif before[field] != requirement:
                problems.append(f"{cls}.{field} {before[field]} -> {requirement}")
        for field in sorted(set(before) - set(fields)):
            problems.append(f"{cls}.{field} removed")

    # Which client calls the integration makes, and whether we answer them.
    before_calls = baseline.get("calls")
    live_calls = live.get("calls") or {}
    if before_calls:
        for key in sorted(set(live_calls) - set(before_calls)):
            endpoint = live_calls[key]
            if served is not None and endpoint not in served:
                problems.append(
                    f"new call {key} -> {endpoint} (stub does not serve it)"
                )
            else:
                notes.append(f"new call {key} -> {endpoint}")
        for key in sorted(set(before_calls) - set(live_calls)):
            notes.append(f"call dropped: {key}")

    return problems, notes


def cmd_verify(args: argparse.Namespace) -> int:
    live = load_snapshot(args.remote, args.container)
    stub = load_stub()
    live_endpoints = set(live["endpoints"])
    routes = {route.lstrip("/") for route in stub.ROUTES}

    baseline_path = (
        Path(args.baseline) if args.baseline else snapshot_for(live)
    )
    if baseline_path is None:
        problems = ["no recorded snapshot; run `tools/contract.py snapshot` first"]
        notes: list[str] = []
    else:
        problems, notes = diff_snapshots(
            json.loads(baseline_path.read_text()), live, baseline_path.name, routes
        )

    for route in sorted(stub.ROUTES):
        if route in NOT_IN_CLIENT:
            continue
        if route.lstrip("/") not in live_endpoints:
            problems.append(
                f"stub serves {route}, which the client no longer calls"
            )

    failures = validate_payloads(args.remote, args.container, stub)
    problems.extend(f"payload rejected: {failure}" for failure in failures)

    served = len(stub.ROUTES)
    print(f"homeassistant {live['homeassistant']}, "
          f"aiohasupervisor {live['aiohasupervisor']}")
    print(f"  client offers {len(live_endpoints)} endpoints; "
          f"stub serves {served} ({served / len(live_endpoints):.0%})")
    print(f"  payloads validated against live models: "
          f"{served - len(failures)}/{served}")

    for note in notes:
        print(f"  note   {note}")
    for problem in problems:
        print(f"  FAIL   {problem}")

    if not problems:
        print("  PASS   contract matches the running container")
        return 0
    return 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--remote",
        default=None,
        help="ssh target hosting the container, e.g. blaine@10.0.0.101",
    )
    common.add_argument("--container", default="homeassistant")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("snapshot", parents=[common], help="record the live contract")
    sub.add_parser(
        "verify", parents=[common], help="compare live contract to snapshot and stub"
    )
    verify = sub.choices["verify"]
    verify.add_argument(
        "--baseline",
        default=None,
        help="compare against a specific snapshot instead of the newest",
    )
    args = parser.parse_args()
    if args.command == "snapshot":
        sys.exit(cmd_snapshot(args))
    sys.exit(cmd_verify(args))


if __name__ == "__main__":
    main()
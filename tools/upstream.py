#!/usr/bin/env python3
"""Check the upstream contract without a running Home Assistant.

`tools/contract.py` answers "is the shim right for the HA I am running".
This answers "what will the next HA demand", by reading `home-assistant/core`
and the exact `aiohasupervisor` version core pins.

    ./tools/upstream.py                          # clone core, compare
    ./tools/upstream.py --core-dir /path/to/core # use a local checkout
    ./tools/upstream.py --print-pin              # the pinned client version
    ./tools/upstream.py --write                  # record a new baseline

Exit codes: 0 no change, 1 drift found, 2 environment problem.

Intended for `.github/workflows/upstream-contract.yml`, which runs it on a
schedule and files an issue with the report when something moved.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract  # noqa: E402

CORE_REPO = "https://github.com/home-assistant/core"


def clone_core() -> Path:
    """Sparse, blobless clone: only the two things we parse are checked out."""
    target = Path(tempfile.mkdtemp(prefix="ha-core-")) / "core"
    print(f"cloning {CORE_REPO} into {target}", file=sys.stderr)
    subprocess.run(
        [
            "git", "clone", "--depth", "1", "--filter=blob:none", "--sparse",
            CORE_REPO, str(target),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git", "-C", str(target), "sparse-checkout", "set", "--no-cone",
            "/homeassistant/components/hassio/", "/homeassistant/const.py",
        ],
        check=True,
        capture_output=True,
    )
    return target


def core_version(core: Path) -> str:
    """Reassemble the version from the three constants core keeps.

    Both the repo and the shipped image annotate them (`MAJOR_VERSION: Final =
    2026`), so the annotation has to be optional in the pattern.
    """
    text = (core / "homeassistant" / "const.py").read_text(errors="ignore")
    parts = {}
    for key in ("MAJOR_VERSION", "MINOR_VERSION", "PATCH_VERSION"):
        found = re.search(
            rf"^{key}\s*(?::[^=\n]+)?=\s*[\"']?(\d+)", text, re.M
        )
        if not found:
            sys.exit(f"cannot read {key} from {core}/homeassistant/const.py")
        parts[key] = found.group(1)
    return (
        f"{parts['MAJOR_VERSION']}.{parts['MINOR_VERSION']}."
        f"{parts['PATCH_VERSION']}"
    )


def client_pin(core: Path) -> str:
    manifest = core / "homeassistant" / "components" / "hassio" / "manifest.json"
    for requirement in json.loads(manifest.read_text()).get("requirements", []):
        if requirement.startswith("aiohasupervisor"):
            return requirement.split("==", 1)[1]
    sys.exit("hassio manifest has no aiohasupervisor requirement")


def installed_client() -> str:
    from importlib import metadata

    try:
        return metadata.version("aiohasupervisor")
    except Exception:
        return "missing"


def probe(core: Path, ha_version: str) -> dict[str, Any]:
    env = dict(os.environ)
    env["HASS_SHIM_CORE_DIR"] = str(core / "homeassistant")
    env["HASS_SHIM_HA_VERSION"] = ha_version
    result = subprocess.run(
        [sys.executable, "-"], input=contract.PROBE, text=True,
        capture_output=True, env=env, check=False,
    )
    if result.returncode != 0:
        sys.exit(f"probe failed:\n{result.stderr.strip()}")
    return json.loads(result.stdout)


def core_commit(core: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(core), "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True, check=False,
    )
    return result.stdout.strip() or "unknown"


def _major_minor(version: str | None) -> tuple[int, int] | None:
    """First two components, or None if the string is not a version."""
    if not version:
        return None
    parts = version.split(".")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def evaluate(
    baseline: dict[str, Any],
    live: dict[str, Any],
    routes: set[str],
    label: str = "",
) -> tuple[list[str], list[str]]:
    """Decide what counts as breakage.

    The client version is the contract; HA's version is a label on top of it, so
    an HA bump alone is a note. An `aiohasupervisor` major/minor move is a real
    boundary and is promoted to a problem, replacing its own note so the report
    says it once.
    """
    problems, notes = contract.diff_snapshots(baseline, live, label, routes)

    before = _major_minor(baseline.get("aiohasupervisor"))
    after = _major_minor(live.get("aiohasupervisor"))
    if before is not None and after is not None and before != after:
        problems.append(
            f"aiohasupervisor {baseline.get('aiohasupervisor')} -> "
            f"{live.get('aiohasupervisor')} crosses a "
            f"{before[0]}.{before[1]} boundary; re-record the baseline"
        )
        notes = [note for note in notes if not note.startswith("aiohasupervisor ")]

    return problems, notes


def exit_code(problems: list[str]) -> int:
    """Non-zero only for breakage. Notes and version drift never fail the run."""
    return 1 if problems else 0


def unserved_calls(live: dict[str, Any], routes: set[str]) -> list[str]:
    return [
        f"`{key}()` -> `{endpoint}`"
        for key, endpoint in sorted((live.get("calls") or {}).items())
        if endpoint not in routes
    ]


def render(
    live: dict[str, Any],
    problems: list[str],
    notes: list[str],
    baseline_name: str | None,
    commit: str,
    routes: set[str],
    moved: bool,
) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [
        f"Upstream contract check for HA {live['homeassistant']} "
        f"(`aiohasupervisor` {live['aiohasupervisor']}).",
        "",
        f"Source: `home-assistant/core` at `{commit}`, checked {now}.",
    ]
    if baseline_name:
        lines.append(f"Compared against `{baseline_name}`.")
    lines += ["", "## What needs to change", ""]
    if problems:
        lines += [f"- {problem}" for problem in problems]
    elif moved:
        lines.append(
            "- No action required. The version moved, but nothing the stub "
            "serves changed."
        )
    else:
        lines.append("- Nothing changed since the recorded baseline.")

    if notes:
        lines += ["", "## Also noticed", ""]
        lines += [f"- {note}" for note in notes]

    calls = unserved_calls(live, routes)
    if calls:
        lines += [
            "",
            f"<details><summary>{len(calls)} client calls the stub does not "
            "serve (mostly user-triggered)</summary>",
            "",
            "Not all of these matter — most fire only when someone clicks "
            "something. Worth a look for anything on the startup path.",
            "",
        ]
        lines += [f"- {call}" for call in calls]
        lines += ["", "</details>"]

    lines += [
        "",
        "## Suggested follow-up",
        "",
        "1. `python3 tools/contract.py snapshot --remote <host>` against a live HA",
        "2. update `spike/stub_supervisor.py` for the failures above",
        "3. `python3 tools/contract.py verify --remote <host>`",
        "4. commit the new `contract/*.json` alongside the stub change",
        "",
        "_Opened automatically by `.github/workflows/upstream-contract.yml`._",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--core-dir", default=None)
    parser.add_argument("--baseline", default=None)
    parser.add_argument("--report", default=None)
    parser.add_argument("--write", action="store_true", help="record new baseline")
    parser.add_argument("--print-version", action="store_true")
    parser.add_argument("--print-pin", action="store_true")
    parser.add_argument(
        "--no-pin-check",
        action="store_true",
        help="proceed even if the installed client differs from the pin",
    )
    args = parser.parse_args()

    core = Path(args.core_dir) if args.core_dir else clone_core()
    version = core_version(core)

    if args.print_version:
        print(version)
        return
    if args.print_pin:
        print(client_pin(core))
        return

    pin = client_pin(core)
    have = installed_client()
    if have != pin and not args.no_pin_check:
        print(
            f"aiohasupervisor {have} is installed but core pins {pin}; "
            f"run: pip install aiohasupervisor=={pin}",
            file=sys.stderr,
        )
        sys.exit(2)

    live = probe(core, version)
    stub = contract.load_stub()
    routes = {route.lstrip("/") for route in stub.ROUTES}

    baseline_path = (
        Path(args.baseline) if args.baseline else contract.newest_snapshot()
    )
    if baseline_path is None:
        print("no recorded baseline; recording one now", file=sys.stderr)
        contract.CONTRACT_DIR.mkdir(exist_ok=True)
        target = contract.CONTRACT_DIR / contract.snapshot_name(live)
        target.write_text(json.dumps(live, indent=2, sort_keys=True) + "\n")
        print(f"recorded {target}")
        return

    baseline = json.loads(baseline_path.read_text())
    problems, notes = evaluate(baseline, live, routes, baseline_path.name)
    moved = (
        baseline.get("homeassistant") != live["homeassistant"]
        or baseline.get("aiohasupervisor") != live["aiohasupervisor"]
    )

    report = render(
        live, problems, notes, baseline_path.name, core_commit(core), routes, moved
    )
    drifted = bool(problems)
    if args.report:
        Path(args.report).write_text(report)
        print(f"report written to {args.report}")
    elif drifted:
        print(report)
    else:
        print(
            f"no changes: HA {live['homeassistant']} / "
            f"aiohasupervisor {live['aiohasupervisor']} "
            f"matches {baseline_path.name}"
        )

    if args.write:
        contract.CONTRACT_DIR.mkdir(exist_ok=True)
        target = contract.CONTRACT_DIR / contract.snapshot_name(live)
        target.write_text(json.dumps(live, indent=2, sort_keys=True) + "\n")
        print(f"recorded {target}")

    sys.exit(exit_code(problems))


if __name__ == "__main__":
    main()
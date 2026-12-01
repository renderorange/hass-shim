"""Unit tests for the upstream contract classification.

The point of these is the exit code: which differences are allowed to file an
issue, and which are only worth a line in the run summary.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import upstream  # noqa: E402

ROUTES = {"info", "core/info"}


def snapshot(**overrides: Any) -> dict[str, Any]:
    """A minimal contract shape, valid for the diff to run against."""
    data: dict[str, Any] = {
        "homeassistant": "2026.11.3",
        "aiohasupervisor": "0.8.1",
        "endpoints": ["info", "core/info"],
        "calls": {"root.info": "info"},
        "raw_calls": [],
        "classes": {"RootInfo": {"arch": "required"}},
    }
    data.update(overrides)
    return data


class VersionDrift(unittest.TestCase):
    def test_ha_version_only_is_not_fatal(self) -> None:
        problems, notes = upstream.evaluate(
            snapshot(), snapshot(homeassistant="2027.1.0"), ROUTES
        )
        self.assertEqual(problems, [])
        self.assertTrue(any("2027.1.0" in note for note in notes))

    def test_client_minor_bump_is_fatal(self) -> None:
        problems, notes = upstream.evaluate(
            snapshot(), snapshot(aiohasupervisor="0.11.0"), ROUTES
        )
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("0.8.1 -> 0.11.0", problems[0])
        self.assertEqual(
            [note for note in notes if note.startswith("aiohasupervisor ")], []
        )

    def test_client_patch_bump_is_not_fatal(self) -> None:
        problems, _ = upstream.evaluate(
            snapshot(), snapshot(aiohasupervisor="0.8.2"), ROUTES
        )
        self.assertEqual(problems, [])

    def test_client_major_bump_is_fatal(self) -> None:
        problems, _ = upstream.evaluate(
            snapshot(), snapshot(aiohasupervisor="1.0.0"), ROUTES
        )
        self.assertEqual(len(problems), 1, problems)

    def test_version_only_drift_exits_zero(self) -> None:
        problems, _ = upstream.evaluate(
            snapshot(), snapshot(homeassistant="2027.1.0"), ROUTES
        )
        self.assertEqual(upstream.exit_code(problems), 0)

    def test_client_bump_exits_nonzero(self) -> None:
        problems, _ = upstream.evaluate(
            snapshot(), snapshot(aiohasupervisor="0.11.0"), ROUTES
        )
        self.assertEqual(upstream.exit_code(problems), 1)


class ShapeDrift(unittest.TestCase):
    def test_removed_served_endpoint_is_fatal(self) -> None:
        problems, _ = upstream.evaluate(
            snapshot(), snapshot(endpoints=["info"]), ROUTES
        )
        self.assertTrue(
            any("core/info" in problem for problem in problems), problems
        )

    def test_requirement_flip_is_fatal(self) -> None:
        problems, _ = upstream.evaluate(
            snapshot(),
            snapshot(classes={"RootInfo": {"arch": "optional"}}),
            ROUTES,
        )
        self.assertTrue(any("arch" in problem for problem in problems), problems)

    def test_additive_endpoint_is_not_fatal(self) -> None:
        problems, notes = upstream.evaluate(
            snapshot(), snapshot(endpoints=["info", "core/info", "host/logs"]),
            ROUTES,
        )
        self.assertEqual(problems, [])
        self.assertTrue(any("host/logs" in note for note in notes))

    def test_new_unserved_call_is_fatal(self) -> None:
        live = snapshot(calls={"root.info": "info", "store.reload": "store/reload"})
        problems, _ = upstream.evaluate(snapshot(), live, ROUTES)
        self.assertTrue(any("store.reload" in p for p in problems), problems)

    def test_identical_snapshots_are_clean(self) -> None:
        problems, notes = upstream.evaluate(snapshot(), snapshot(), ROUTES)
        self.assertEqual(problems, [])
        self.assertEqual(notes, [])


class MainExitCode(unittest.TestCase):
    """Pin main()'s exit path, not just evaluate()'s output.

    The first version of this change fixed evaluate() and left main() exiting on
    version drift, so the tool printed "no changes" and still returned 1.
    """

    def _exit_code(self, live: dict[str, Any], baseline: dict[str, Any]) -> Any:
        baseline_path = Path(tempfile.mkdtemp()) / "baseline.json"
        baseline_path.write_text(json.dumps(baseline))
        argv = [
            "upstream.py",
            "--core-dir",
            ".",
            "--baseline",
            str(baseline_path),
        ]
        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(upstream, "core_version", lambda core: "x"),
            mock.patch.object(upstream, "client_pin", lambda core: "0.0.0"),
            mock.patch.object(upstream, "installed_client", lambda: "0.0.0"),
            mock.patch.object(upstream, "probe", lambda core, version: live),
            mock.patch.object(upstream, "core_commit", lambda core: "test"),
            mock.patch("sys.stdout", new=io.StringIO()),
        ]
        for patch in patches:
            patch.start()
        try:
            with self.assertRaises(SystemExit) as caught:
                upstream.main()
        finally:
            for patch in reversed(patches):
                patch.stop()
        return caught.exception.code

    def test_version_only_drift_exits_zero(self) -> None:
        code = self._exit_code(snapshot(homeassistant="2027.1.0"), snapshot())
        self.assertEqual(code, 0)

    def test_client_boundary_exits_nonzero(self) -> None:
        code = self._exit_code(snapshot(aiohasupervisor="0.11.0"), snapshot())
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
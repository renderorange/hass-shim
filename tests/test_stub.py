"""The stub must answer the paths the contract says HA will call."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import contract  # noqa: E402


class StubRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = contract.load_stub()

    def test_serves_the_streaming_core_log_path(self) -> None:
        # 0.11.0's log reader addresses core/logs, not the literal
        # core/logs/latest that 0.8.1 used.
        self.assertIn("/core/logs", self.stub.TEXT_ROUTES)

    def test_serves_every_json_route_the_startup_needs(self) -> None:
        for path in (
            "/info",
            "/core/info",
            "/supervisor/info",
            "/os/info",
            "/host/info",
            "/network/info",
            "/store",
            "/ingress/panels",
            "/mounts",
            "/jobs/info",
            "/discovery",
            "/resolution/info",
        ):
            self.assertIn(path, self.stub.ROUTES, path)


if __name__ == "__main__":
    unittest.main()
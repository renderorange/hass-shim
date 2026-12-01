"""Tests for the contract probe's source scanning.

Fixtures are synthetic client trees, so nothing here depends on the installed
`aiohasupervisor` version. The case that matters: a client method that delegates
to a shared streaming helper, e.g.

    async def logs(self, ...):
        return await self._logs("core/logs", ...)

The literal lives in the call arguments, not in a `_client.<verb>("...")` call,
so a naive scan sees neither the endpoint nor the method that uses it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import contract  # noqa: E402

CLIENT = '''
class _SupervisorComponentClient:
    async def _logs(self, uri, options=None):
        """Shared streaming helper: the path is an argument."""
        return await self._session.get(uri)
'''

HOMEASSISTANT = '''
class HomeAssistantClient:
    async def info(self):
        result = await self._client.get("core/info")
        return result

    async def logs(self, latest=False):
        return await self._logs("core/logs", latest=latest)
'''

BASE = '''
class ResponseData:
    arch: str
    hassos: str | None
    features: list[str] | None = None
'''

INTEGRATION = '''
async def async_setup(hass, config):
    client = get_supervisor_client(hass)
    await client.homeassistant.info()
    await client.homeassistant.logs(latest=True)
'''


class ProbeScan(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        client = self.root / "client"
        (client / "models").mkdir(parents=True)
        (client / "client.py").write_text(textwrap.dedent(CLIENT))
        (client / "homeassistant.py").write_text(textwrap.dedent(HOMEASSISTANT))
        (client / "models" / "base.py").write_text(textwrap.dedent(BASE))

        core = self.root / "core" / "homeassistant"
        integration = core / "components" / "hassio"
        integration.mkdir(parents=True)
        (integration / "__init__.py").write_text(textwrap.dedent(INTEGRATION))

        self.client_root = client
        self.core_dir = core
        self.data = self._run()

    def _run(self) -> dict[str, Any]:
        env = dict(os.environ)
        env["HASS_SHIM_CLIENT_ROOT"] = str(self.client_root)
        env["HASS_SHIM_CORE_DIR"] = str(self.core_dir)
        env["HASS_SHIM_HA_VERSION"] = "1.2.3"
        result = subprocess.run(
            [sys.executable, "-"],
            input=contract.PROBE,
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_direct_endpoint_is_captured(self) -> None:
        self.assertIn("core/info", self.data["endpoints"])

    def test_delegated_endpoint_is_captured(self) -> None:
        self.assertIn("core/logs", self.data["endpoints"])

    def test_direct_call_is_mapped(self) -> None:
        self.assertEqual(self.data["calls"].get("homeassistant.info"), "core/info")

    def test_delegated_call_is_mapped(self) -> None:
        self.assertEqual(self.data["calls"].get("homeassistant.logs"), "core/logs")

    def test_models_are_read_from_the_tree(self) -> None:
        self.assertEqual(
            self.data["classes"]["ResponseData"],
            {"arch": "required", "hassos": "required", "features": "optional"},
        )


if __name__ == "__main__":
    unittest.main()
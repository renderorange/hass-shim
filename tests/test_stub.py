"""The stub must answer the paths the contract says HA will call."""

from __future__ import annotations

import re
import socket
import sys
import threading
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


class StubRequestBody(unittest.TestCase):
    """Bytes left unread on a keep-alive socket corrupt the NEXT request.

    The Supervisor client sends a JSON body even on some GETs (aiohttp's
    ``json=payload`` with ``payload={}``), so a GET whose body the stub ignores
    makes the following request on that connection parse as ``{}GET`` and fail
    with an unlogged stdlib 501. These tests drive a real socket, because the
    bug lives in the connection, not in a route handler.
    """

    @classmethod
    def setUpClass(cls) -> None:
        stub = contract.load_stub()
        cls._server = stub.StubServer(("127.0.0.1", 0), "test-token", False, None)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._server.shutdown()
        cls._server.server_close()

    def _request_bytes(
        self, method: str, path: str, body: bytes = b"", chunked: bool = False, close: bool = False
    ) -> bytes:
        head = [
            f"{method} {path} HTTP/1.1",
            "Host: test",
            "Authorization: Bearer test-token",
        ]
        if chunked:
            head.append("Transfer-Encoding: chunked")
            payload = b"".join(
                b"%x\r\n%s\r\n" % (len(part), part)
                for part in (body[i : i + 512] for i in range(0, len(body), 512))
            ) + b"0\r\n\r\n"
        elif body:
            head.append(f"Content-Length: {len(body)}")
            payload = body
        else:
            payload = b""
        if close:
            head.append("Connection: close")
        return ("\r\n".join(head) + "\r\n\r\n").encode() + payload

    def _exchange(self, raw: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self._port), timeout=5) as sock:
            sock.sendall(raw)
            sock.shutdown(socket.SHUT_WR)
            data = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    return data
                data += chunk

    def _statuses(self, data: bytes) -> list[int]:
        # Responses are concatenated in one stream, so find every status line
        # rather than assuming each begins a line.
        return [int(m) for m in re.findall(rb"HTTP/1\.1 (\d{3}) ", data)]

    def test_get_with_body_does_not_poison_the_next_request(self) -> None:
        raw = self._request_bytes("GET", "/addons", body=b"{}") + self._request_bytes(
            "GET", "/supervisor/info", close=True
        )
        data = self._exchange(raw)
        statuses = self._statuses(data)
        self.assertNotIn(b"Unsupported method", data, data[:400])
        self.assertEqual(statuses, [200, 200], statuses)

    def test_oversized_post_body_does_not_poison_the_next_request(self) -> None:
        body = b'{"x":"' + b"a" * 6000 + b'"}'
        raw = self._request_bytes("POST", "/addons/install", body=body) + self._request_bytes(
            "GET", "/supervisor/info", close=True
        )
        statuses = self._statuses(self._exchange(raw))
        self.assertEqual(statuses, [200, 200], statuses)

    def test_chunked_post_body_does_not_poison_the_next_request(self) -> None:
        body = b'{"name":"' + b"b" * 1500 + b'"}'
        raw = self._request_bytes(
            "POST", "/addons/install", body=body, chunked=True
        ) + self._request_bytes("GET", "/supervisor/info", close=True)
        statuses = self._statuses(self._exchange(raw))
        self.assertEqual(statuses, [200, 200], statuses)

    def test_text_route_still_streams(self) -> None:
        data = self._exchange(self._request_bytes("GET", "/core/logs", close=True))
        self.assertEqual(self._statuses(data), [200])
        self.assertIn(b"[shim]", data)


if __name__ == "__main__":
    unittest.main()
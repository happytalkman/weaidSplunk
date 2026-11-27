import asyncio
import importlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx


async def _login_twice(app, pin):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        first = await client.post("/login", json={"pin": pin})
        second = await client.post("/login", json={"pin": pin})
    return first, second


class DashboardAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls._home_patch = patch(
            "pathlib.Path.home",
            return_value=Path(cls.temp_dir.name),
        )
        cls._home_patch.start()
        cls.dashboard = importlib.import_module("dashboard.server")
        cls._home_patch.stop()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def setUp(self):
        self.config_dir = Path(self.temp_dir.name) / "config"
        self.config_dir.mkdir(exist_ok=True)
        self.pin_path = self.config_dir / "dashboard_pin.txt"
        if self.pin_path.exists():
            self.pin_path.unlink()
        self.base_dir_patch = patch.object(
            self.dashboard,
            "BASE_DIR",
            Path(self.temp_dir.name),
        )
        self.base_dir_patch.start()
        self.addCleanup(self.base_dir_patch.stop)

    def test_fixed_pin_is_reusable_and_binds_to_localhost(self):
        self.pin_path.write_text("654321\n", encoding="utf-8")
        server = self.dashboard.DashboardServer()

        self.assertEqual(server.new_key(), "654321")
        self.assertEqual(server.new_key(), "654321")
        self.assertEqual(server._bind_host, "127.0.0.1")
        self.assertEqual(server.get_url(), "http://127.0.0.1:8000")

    def test_fixed_pin_authentication_does_not_consume_the_pin(self):
        self.pin_path.write_text("654321\n", encoding="utf-8")
        server = self.dashboard.DashboardServer()

        first, second = asyncio.run(_login_twice(server.app, "654321"))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)

    def test_dashboard_uses_pin_from_local_config(self):
        self.pin_path.write_text("654321\n", encoding="utf-8")
        server = self.dashboard.DashboardServer()

        self.assertEqual(server.new_key(), "654321")
        self.assertEqual(server._bind_host, "127.0.0.1")
        self.assertEqual(server.get_url(), "http://127.0.0.1:8000")

    def test_missing_fixed_pin_config_keeps_temporary_random_keys(self):
        server = self.dashboard.DashboardServer()
        self.assertEqual(server._bind_host, "0.0.0.0")
        key = server.new_key()

        first, second = asyncio.run(_login_twice(server.app, key))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 401)

    def test_local_pin_config_requires_six_digits(self):
        self.pin_path.write_text("bad-pin\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.dashboard.DashboardServer()


if __name__ == "__main__":
    unittest.main()

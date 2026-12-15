"""Tests for /api/v1/health and /metrics filtering without requiring FastAPI.

Run from hub/: python3 -m unittest discover -s tests -t .
"""
import asyncio
import importlib
import sys
import types
import unittest
from unittest import mock

from app import config, db  # the test settings come from tests/__init__.py
from tests.test_db import _reset_db


def _load_main_module():
    fastapi = types.ModuleType("fastapi")
    responses = types.ModuleType("fastapi.responses")
    staticfiles = types.ModuleType("fastapi.staticfiles")

    class FakeApp:
        def __init__(self, **_kwargs):
            pass

        def get(self, *_args, **_kwargs):
            return lambda fn: fn

        def post(self, *_args, **_kwargs):
            return lambda fn: fn

    class FakeResponse:
        def __init__(self, content="", media_type=""):
            self.content = content
            self.media_type = media_type

    fastapi.FastAPI = FakeApp
    fastapi.Response = FakeResponse
    responses.HTMLResponse = object
    responses.StreamingResponse = FakeResponse
    staticfiles.StaticFiles = object

    stubs = {
        "fastapi": fastapi,
        "fastapi.responses": responses,
        "fastapi.staticfiles": staticfiles,
    }
    sys.modules.pop("app.main", None)
    with mock.patch.dict(sys.modules, stubs):
        return importlib.import_module("app.main")


class HealthAndMetricsTest(unittest.TestCase):
    def setUp(self):
        _reset_db()

    def tearDown(self):
        sys.modules.pop("app.main", None)

    def test_record_only_excluded_and_availability_gated_to_service(self):
        # Listed service board online (config boards default to service).
        with db.get_db_connection() as conn:
            conn.execute("UPDATE board_telemetry SET is_online = 1 WHERE board_id = 'a210-board-01'")
        # Listed bringup and retired boards.
        db.upsert_place("a210-s1-b01", "idle", None, {"stage": "bringup"}, [])
        db.ensure_board_rows("a210-s1-b01", ip="192.0.2.11")
        db.upsert_place("a210-s1-b02", "idle", None, {"stage": "retired"}, [])
        db.ensure_board_rows("a210-s1-b02", ip="192.0.2.12")
        # Watched unlisted bringup board (polled, online).
        db.watch_add({"a210-s1-b03": "s1-b03.example.org"}, added_by="alice")
        with db.get_db_connection() as conn:
            conn.execute("UPDATE board_telemetry SET is_online = 1 WHERE board_id = 'a210-s1-b03'")
        # Record-only unlisted board (checked once, not watched, never polled).
        db.ensure_manual_board("a210-s1-b04", "s1-b04.example.org")
        db.record_test("a210-s1-b04", True, "kernel 6.6.0")

        main = _load_main_module()
        health = asyncio.run(main.get_health())
        self.assertEqual(health["total_boards"], len(config.BOARD_DEFINITIONS) + 3)
        self.assertEqual(health["online_boards"], 2)

        body = asyncio.run(main.prometheus_metrics()).content
        self.assertNotIn("a210-s1-b04", body)

        lines = body.splitlines()
        online_lines = [l for l in lines if l.startswith("board_online{")]
        checks_lines = [l for l in lines if l.startswith("board_checks_total{")]
        avail_lines = [l for l in lines if l.startswith("lfx_riscv_board_available{")]
        ready_lines = [l for l in lines if l.startswith("board_farm_node_ready{")]

        for name in ("a210-s1-b01", "a210-s1-b02", "a210-s1-b03"):
            self.assertTrue(any(f'board="{name}"' in l for l in online_lines), name)
            self.assertTrue(any(f'board="{name}"' in l for l in checks_lines), name)
            self.assertFalse(any(name in l for l in avail_lines), name)
            self.assertFalse(any(name in l for l in ready_lines), name)

        self.assertTrue(any('board_id="a210-board-01"' in l and l.endswith(" 1") for l in avail_lines))
        self.assertTrue(any('node="a210-board-01"' in l and l.endswith(" 1") for l in ready_lines))


if __name__ == "__main__":
    unittest.main()

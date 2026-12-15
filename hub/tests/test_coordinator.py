"""Tests for coordinator concurrency and subprocess timeout cleanup.

Run from hub/: python3 -m unittest discover -s tests -t .
"""
import asyncio
import unittest
from unittest import mock

from app import coordinator, db  # the test settings come from tests/__init__.py
from tests.test_db import _reset_db


class CoordinatorTest(unittest.TestCase):
    def setUp(self):
        _reset_db()

    def test_sync_queries_places_concurrently_up_to_limit(self):
        places = [f"a210-s1-b{i:02d}" for i in range(1, 13)]
        active = 0
        max_active = 0

        async def fake_run(*args, timeout):
            self.assertEqual(args, ("places",))
            return "\n".join(places) + "\n"

        async def fake_query(_place):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            return {"status": "idle", "acquired_by": None, "tags": {}, "matches": [], "created": None, "resources": []}

        with mock.patch.object(coordinator.shutil, "which", return_value="/usr/bin/labgrid-client"), \
             mock.patch.object(coordinator, "_run_labgrid_client", side_effect=fake_run), \
             mock.patch.object(coordinator, "query_place", side_effect=fake_query), \
             mock.patch.object(coordinator, "QUERY_CONCURRENCY", 3):
            asyncio.run(coordinator.sync_coordinator_state())

        self.assertGreater(max_active, 1)
        self.assertLessEqual(max_active, 3)
        names = {b["name"] for b in db.get_all_boards_aggregated()}
        self.assertTrue(set(places).issubset(names))

    def test_run_labgrid_client_kills_and_waits_on_timeout(self):
        class HangingProc:
            def __init__(self):
                self.returncode = None
                self.killed = False
                self.waited = False

            async def communicate(self):
                await asyncio.Future()

            def kill(self):
                self.killed = True

            async def wait(self):
                self.waited = True
                self.returncode = -9

        proc = HangingProc()

        async def fake_exec(*_args, **_kwargs):
            return proc

        async def fake_wait_for(coro, timeout):
            coro.close()
            raise asyncio.TimeoutError()

        with mock.patch.object(asyncio, "create_subprocess_exec", side_effect=fake_exec), \
             mock.patch.object(asyncio, "wait_for", side_effect=fake_wait_for):
            result = asyncio.run(coordinator._run_labgrid_client("places", timeout=0.01))

        self.assertIsNone(result)
        self.assertTrue(proc.killed)
        self.assertTrue(proc.waited)


if __name__ == "__main__":
    unittest.main()

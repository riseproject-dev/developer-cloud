"""Tests for manual checks (`hub.py check`) and the watch list (`hub.py watch`).

Run from hub/: python3 -m unittest discover -s tests -t .
"""
import argparse
import asyncio
import contextlib
import getpass
import io
import os
import unittest
from unittest import mock

from app import config, db, inventory, telemetry  # the test settings come from tests/__init__.py
import hub
from tests.test_db import _board, _reset_db

BOARD = "a210-s1-b01"
HOST = "s1-b01.example.org"


def _names():
    return [b["name"] for b in db.get_all_boards_aggregated()]


class NameTest(unittest.TestCase):
    def test_short_and_long_names_are_one_board(self):
        for typed in ("s1-b1", "s1-b01", "S1-B01", " a210-s1-b01 "):
            self.assertEqual(inventory.canonical_board_name(typed, "a210"), BOARD)
        self.assertEqual(inventory.canonical_board_name("k3-s2-b10", "a210"), "k3-s2-b10")
        self.assertEqual(inventory.canonical_board_name("s1-b1"), "s1-b01")
        self.assertEqual(inventory.canonical_board_name("a210-board-01", "a210"), "a210-board-01")

    def test_board_host(self):
        self.assertEqual(inventory.board_host(BOARD, "{shelf}-b{slot}", "example.org"), HOST)
        self.assertEqual(inventory.board_host(BOARD, "{family}-{shelf}-{slot}", ""), "a210-s1-01")
        self.assertEqual(inventory.board_host(BOARD, "{shelf}-b{slot}.lab.example.org", "example.org"),
                         "s1-b01.lab.example.org")
        self.assertEqual(inventory.board_host("spare-board", "{shelf}-b{slot}", "example.org"), "spare-board.example.org")


class TestRecordTest(unittest.TestCase):
    def setUp(self):
        _reset_db()

    def test_checks_are_counted_and_failures_kept(self):
        db.ensure_manual_board(BOARD, HOST)
        db.record_test(BOARD, False, "no answer on the SSH port")
        record = db.get_test_records()[BOARD]
        self.assertEqual((record["total"], record["passed"], record["last_result"]), (1, 0, "failed"))
        self.assertIsNone(record["last_passed_at"])
        db.record_test(BOARD, True, "kernel 6.6.0")
        db.record_test(BOARD, False, "SSH login refused")
        record = db.get_test_records()[BOARD]
        self.assertEqual((record["total"], record["passed"]), (3, 1))
        self.assertEqual((record["last_result"], record["last_detail"]), ("failed", "SSH login refused"))
        self.assertIsNotNone(record["first_tested_at"])
        self.assertIsNotNone(record["last_passed_at"])
        messages = [e["message"] for e in db.get_recent_events(10)]
        self.assertIn("Manual check passed: kernel 6.6.0", messages)

    def test_checked_board_is_shown_with_its_record_but_not_polled(self):
        db.ensure_manual_board(BOARD, HOST)
        db.record_test(BOARD, True, "kernel 6.6.0")
        board = _board(BOARD)
        self.assertEqual((board["listed"], board["watched"], board["status"]), (False, False, "unlisted"))
        self.assertEqual((board["area"], board["shelf"], board["slot"], board["stage"]), ("office", "s1", "01", "bringup"))
        self.assertEqual(board["tests"]["passed"], 1)
        self.assertFalse(board["is_online"])
        self.assertEqual(board["checks"], {})  # a manual check is not a live reading
        self.assertNotIn(BOARD, db.get_poll_targets())
        # Boards from the config are listed and have no record.
        bench = _board("a210-board-01")
        self.assertEqual((bench["listed"], bench["watched"], bench["tests"]), (True, False, {}))

    def test_published_record_has_no_private_data(self):
        db.watch_add({BOARD: HOST}, added_by="operator-account")
        db.record_test(BOARD, True, "kernel 6.6.0")
        view = inventory.public_board_view(_board(BOARD))
        self.assertEqual((view["listed"], view["watched"], view["tests"]["total"]), (False, True, 1))
        published = repr(view) + repr(db.get_recent_events(20))
        self.assertNotIn("example.org", published)
        self.assertNotIn("operator-account", published)


class WatchListTest(unittest.TestCase):
    def setUp(self):
        _reset_db()

    def test_add_list_remove(self):
        self.assertEqual(db.watch_add({BOARD: HOST}, added_by="tester"), [BOARD])
        self.assertEqual(db.watch_add({BOARD: HOST}, added_by="tester"), [])  # adding twice is harmless
        self.assertEqual(db.get_poll_targets()[BOARD], {"ip": HOST, "serial_port": "", "discovered": True})
        self.assertTrue(_board(BOARD)["watched"])
        row = db.get_watch_list()[0]
        self.assertEqual((row["name"], row["host"], row["added_by"]), (BOARD, HOST, "tester"))

        db.record_check(BOARD, "ok")
        with db.get_db_connection() as conn:
            conn.execute("UPDATE board_telemetry SET is_online = 1 WHERE board_id = ?", (BOARD,))
        self.assertEqual(db.watch_remove([BOARD, "a210-s1-b02"]), [BOARD])
        self.assertEqual(db.get_watch_list(), [])
        self.assertNotIn(BOARD, db.get_poll_targets())
        board = _board(BOARD)  # still shown, with its history, but no stale "online"
        self.assertEqual((board["watched"], bool(board["is_online"]), board["checks"]["ok"]), (False, False, 1))

    def test_adding_again_updates_the_host(self):
        db.watch_add({BOARD: "old.example.org"})
        db.watch_add({BOARD: HOST})
        self.assertEqual(db.get_watch_list()[0]["host"], HOST)
        self.assertEqual(db.get_poll_targets()[BOARD]["ip"], HOST)

    def test_silent_board_stays_until_removed(self):
        db.watch_add({BOARD: HOST})
        with db.get_db_connection() as conn:
            conn.execute("UPDATE watch_list SET added_at = datetime('now', '-400 days')")
        orig = telemetry._poll_board

        async def offline(_name, _defn):
            return "offline"
        telemetry._poll_board = offline
        try:
            asyncio.run(telemetry.run_telemetry_loop())
        finally:
            telemetry._poll_board = orig
        self.assertEqual([w["name"] for w in db.get_watch_list()], [BOARD])  # nothing leaves the list by itself
        self.assertEqual(db.get_check_summaries()[BOARD]["total"], 1)  # and it is still polled


class LabgridMeetsManualTest(unittest.TestCase):
    """A board checked by hand and later listed by Labgrid (or the other way round) is one board."""

    def setUp(self):
        _reset_db()

    def test_labgrid_takes_over_a_checked_board(self):
        db.ensure_manual_board(BOARD, HOST)
        db.record_test(BOARD, True, "kernel 6.6.0")
        db.upsert_place(BOARD, "idle", None, {"board": "zhihe-a210"}, [])
        db.ensure_board_rows(BOARD, ip="192.0.2.19")
        board = _board(BOARD)
        self.assertEqual((board["listed"], board["tests"]["total"]), (True, 1))
        self.assertEqual(db.get_poll_targets()[BOARD]["ip"], "192.0.2.19")  # Labgrid's address wins
        self.assertEqual(_names().count(BOARD), 1)

    def test_labgrid_without_an_address_keeps_the_known_host(self):
        db.watch_add({BOARD: HOST})
        db.upsert_place(BOARD, "idle", None, {}, [])
        db.ensure_board_rows(BOARD, ip="")
        self.assertEqual(db.get_poll_targets()[BOARD]["ip"], HOST)

    def test_checked_board_stays_visible_when_labgrid_drops_it(self):
        db.upsert_place(BOARD, "idle", None, {}, [])
        db.ensure_board_rows(BOARD, ip="192.0.2.19")
        db.record_test(BOARD, True, "kernel 6.6.0")
        with db.get_db_connection() as conn:
            conn.execute("UPDATE board_telemetry SET is_online = 1 WHERE board_id = ?", (BOARD,))
        db.mark_removed_places([])
        board = _board(BOARD)
        self.assertEqual((board["status"], board["listed"], bool(board["is_online"])), ("unlisted", False, False))
        self.assertNotIn(BOARD, db.get_poll_targets())
        db.mark_removed_places([])  # a later sync leaves it alone
        self.assertEqual(_board(BOARD)["status"], "unlisted")

    def test_find_board(self):
        self.assertEqual(db.find_board("s1-b1", "a210"), ("", "", False))
        # Labgrid may name the place without the family; the operator's name still finds it.
        db.upsert_place("s1-b01", "idle", None, {}, [])
        db.ensure_board_rows("s1-b01", ip="192.0.2.19")
        self.assertEqual(db.find_board("a210-s1-b01", "a210"), ("s1-b01", "192.0.2.19", True))
        db.ensure_manual_board("a210-s1-b02", "s1-b02.example.org")
        self.assertEqual(db.find_board("S1-B2", "a210"), ("a210-s1-b02", "s1-b02.example.org", False))
        configured = config.BOARD_DEFINITIONS["a210-board-01"]["ip"]
        self.assertEqual(db.find_board("a210-board-01", "a210"), ("a210-board-01", configured, True))


class CheckOnceTest(unittest.TestCase):
    def setUp(self):
        self._port, self._ssh = telemetry.check_port_open, telemetry._poll_via_ssh

    def tearDown(self):
        telemetry.check_port_open, telemetry._poll_via_ssh = self._port, self._ssh

    def _check(self, port_open, ssh):
        async def fake_port(_host, _port=22, timeout=1.5):
            return port_open

        async def fake_ssh(_name, _host, _k8s, check_port=True):
            self.assertFalse(check_port)
            if isinstance(ssh, Exception):
                raise ssh
            return ssh
        telemetry.check_port_open, telemetry._poll_via_ssh = fake_port, fake_ssh
        result = asyncio.run(telemetry.check_board_once(BOARD, HOST))
        return result["passed"], result["detail"]

    def test_outcomes(self):
        self.assertEqual(self._check(False, None), (False, "no answer on the SSH port"))
        self.assertEqual(self._check(True, None), (False, "SSH login refused"))
        self.assertEqual(self._check(True, asyncio.TimeoutError()), (False, "SSH login timed out"))
        self.assertEqual(self._check(True, OSError("boom")), (False, "check error: OSError"))
        self.assertEqual(self._check(True, {"kernel": "6.6.0"}), (True, "kernel 6.6.0"))

    def test_detail_never_names_the_host(self):
        for port_open, ssh in ((False, None), (True, None), (True, OSError(HOST)), (True, {"kernel": "6.6.0"})):
            self.assertNotIn("example.org", self._check(port_open, ssh)[1])

    def test_check_board_once_checks_port_only_once(self):
        calls = []

        async def fake_port(_host, _port=22, timeout=1.5):
            calls.append(timeout)
            return timeout >= 3.0

        class FakeProc:
            returncode = 0

            async def communicate(self):
                return b"120.0 0.0\n---\n0.1 0.1 0.1\n---\n6.6.0\n---\n0 0\n---\n0 0\n", b""

        async def fake_exec(*_args, **_kwargs):
            return FakeProc()

        telemetry.check_port_open = fake_port
        with mock.patch.object(asyncio, "create_subprocess_exec", side_effect=fake_exec):
            result = asyncio.run(telemetry.check_board_once(BOARD, HOST))
        self.assertEqual(calls, [3.0])
        self.assertEqual((result["passed"], result["detail"]), (True, "kernel 6.6.0"))

    def test_poll_via_ssh_kills_and_waits_on_timeout(self):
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
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(telemetry._poll_via_ssh(BOARD, HOST, False, check_port=False))
        self.assertTrue(proc.killed)
        self.assertTrue(proc.waited)


class CommandTest(unittest.TestCase):
    """The `hub.py check` and `hub.py watch` commands, with the SSH login replaced."""

    def setUp(self):
        _reset_db()
        self._orig = telemetry.check_board_once
        self.seen = {}

        async def fake(name, host):
            self.seen[name] = host
            passed = not name.endswith("b02")
            return {"passed": passed, "detail": "kernel 6.6.0" if passed else "no answer on the SSH port", "data": None}
        telemetry.check_board_once = fake

    def tearDown(self):
        telemetry.check_board_once = self._orig

    def _run(self, func, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = func(argparse.Namespace(**kwargs))
        return code, out.getvalue()

    def test_check_records_every_board_and_fails_if_one_failed(self):
        code, out = self._run(hub.cmd_check, boards=["s1-b1", "s1-b02"])
        self.assertEqual(code, 1)
        self.assertEqual(self.seen, {"a210-s1-b01": "s1-b01.example.org", "a210-s1-b02": "s1-b02.example.org"})
        self.assertRegex(out, r"a210-s1-b01\s+PASSED\s+kernel 6\.6\.0")
        self.assertRegex(out, r"a210-s1-b02\s+FAILED\s+no answer on the SSH port")
        records = db.get_test_records()
        self.assertEqual((records["a210-s1-b01"]["passed"], records["a210-s1-b02"]["passed"]), (1, 0))
        code, _ = self._run(hub.cmd_check, boards=["s1-b01"])
        self.assertEqual(code, 0)
        self.assertEqual(db.get_test_records()["a210-s1-b01"]["total"], 2)
        self.assertEqual(db.get_poll_targets().keys(), config.BOARD_DEFINITIONS.keys())  # a check starts no polling

    def test_check_uses_the_address_labgrid_gives(self):
        db.upsert_place("a210-s1-b03", "idle", None, {}, [])
        db.ensure_board_rows("a210-s1-b03", ip="192.0.2.21")
        self._run(hub.cmd_check, boards=["s1-b3", "a210-board-01"])
        self.assertEqual(self.seen["a210-s1-b03"], "192.0.2.21")
        self.assertEqual(self.seen["a210-board-01"], config.BOARD_DEFINITIONS["a210-board-01"]["ip"])
        self.assertTrue(_board("a210-s1-b03")["listed"])  # checking does not unlist a Labgrid board

    def test_a_mistyped_name_is_refused(self):
        for typed in ("s1-bO1", "shelf1", "a210-board-77", "root@s1-b01"):
            with self.assertRaises(SystemExit):
                self._run(hub.cmd_check, boards=[typed])
        self.assertEqual(db.get_test_records(), {})
        self.assertEqual(len(_names()), len(config.BOARD_DEFINITIONS))

    def test_watch_commands(self):
        code, out = self._run(hub.cmd_watch, action="list", boards=[])
        self.assertEqual((code, out.strip()), (0, "The watch list is empty."))
        code, out = self._run(hub.cmd_watch, action="add", boards=["s1-b1", "s1-b2"])
        self.assertEqual(code, 0)
        self.assertEqual([w["name"] for w in db.get_watch_list()], ["a210-s1-b01", "a210-s1-b02"])
        _, out = self._run(hub.cmd_watch, action="add", boards=["s1-b1"])
        self.assertIn("was already on the watch list", out)
        _, out = self._run(hub.cmd_watch, action="list", boards=[])
        self.assertIn("s1-b02.example.org", out)
        self.assertIn("no answer yet", out)
        _, out = self._run(hub.cmd_watch, action="remove", boards=["S1-B01", "s1-b09"])
        self.assertRegex(out, r"a210-s1-b01\s+removed")
        self.assertRegex(out, r"a210-s1-b09\s+was not on the watch list")
        self.assertEqual([w["name"] for w in db.get_watch_list()], ["a210-s1-b02"])
        with self.assertRaises(SystemExit):
            self._run(hub.cmd_watch, action="add", boards=[])

    def test_watch_add_records_sudo_user_when_set(self):
        with mock.patch.dict(os.environ, {"SUDO_USER": "alice"}, clear=False), \
             mock.patch.object(getpass, "getuser", return_value="rise-dashboard"):
            self._run(hub.cmd_watch, action="add", boards=["s1-b01"])
        env_without = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
        with mock.patch.dict(os.environ, env_without, clear=True), \
             mock.patch.object(getpass, "getuser", return_value="rise-dashboard"):
            self._run(hub.cmd_watch, action="add", boards=["s1-b02"])
        by_name = {w["name"]: w["added_by"] for w in db.get_watch_list()}
        self.assertEqual(by_name, {"a210-s1-b01": "alice", "a210-s1-b02": "rise-dashboard"})

    def test_refuse_root(self):
        with mock.patch.object(os, "geteuid", return_value=0):
            with self.assertRaises(SystemExit):
                hub._refuse_root()
        with mock.patch.object(os, "geteuid", return_value=1000):
            hub._refuse_root()

    def test_watch_list_skips_init_db(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(config.DB_PATH + suffix)
            except FileNotFoundError:
                pass
        with mock.patch.object(db, "init_db", side_effect=AssertionError("must not call init_db")):
            code, out = self._run(hub.cmd_watch, action="list", boards=[])
        self.assertEqual((code, out.strip()), (0, "The watch list is empty."))
        self.assertFalse(os.path.exists(config.DB_PATH))

    def test_remove_command(self):
        db.watch_add({BOARD: HOST}, added_by="alice")
        db.upsert_place("a210-s1-b02", "idle", None, {}, [])
        code, out = self._run(hub.cmd_remove, boards=["s1-b1", "s1-b01", "s1-b99"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("a210-s1-b01"), 1)
        self.assertIn("removed from the page", out)
        self.assertIn("not known to the Hub", out)
        code, out = self._run(hub.cmd_remove, boards=["s1-b01"])
        self.assertEqual(code, 0)
        self.assertIn("was already removed", out)
        code, out = self._run(hub.cmd_remove, boards=["s1-b02", "a210-board-01"])
        self.assertEqual(code, 1)
        self.assertEqual(out.count("still listed by Labgrid or config"), 2)


if __name__ == "__main__":
    unittest.main()

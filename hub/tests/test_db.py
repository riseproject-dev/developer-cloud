"""Tests for the Hub's SQLite layer and check counting, on a throwaway database.

Run from hub/: python3 -m unittest discover -s tests -t .
"""
import asyncio
import os
import sqlite3
import unittest
from unittest import mock

from app import config, db, telemetry  # the test settings come from tests/__init__.py


def _reset_db():
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(config.DB_PATH + suffix)
        except FileNotFoundError:
            pass
    db.init_db()


def _board(name):
    return next(b for b in db.get_all_boards_aggregated() if b["name"] == name)


class DbTest(unittest.TestCase):
    def setUp(self):
        _reset_db()

    def test_config_boards_are_seeded_with_location(self):
        board = _board("a210-board-01")
        self.assertEqual((board["site"], board["area"], board["shelf"], board["slot"], board["stage"]),
                         ("test-site", "office", "bench", "01", "service"))
        self.assertEqual(board["location"], "test-site / office / bench")
        self.assertEqual(board["lifetime_uboot_cycles"], 0)
        self.assertNotIn("temperature_celsius", board)
        self.assertIsNone(board["first_seen_at"])

    def test_place_found_in_labgrid_appears_and_is_polled(self):
        db.upsert_place("a210-s1-b01", "idle", None, {"board": "zhihe-a210"}, ["exp/a210-s1-b01/*"],
                        listed_at="2026-12-15 10:00:00")
        db.ensure_board_rows("a210-s1-b01", ip="192.0.2.19", serial_port="")
        board = _board("a210-s1-b01")
        self.assertEqual((board["shelf"], board["slot"], board["stage"], board["area"]), ("s1", "01", "bringup", "office"))
        self.assertEqual(board["listed_at"], "2026-12-15 10:00:00")
        targets = db.get_poll_targets()
        self.assertEqual(targets["a210-s1-b01"], {"ip": "192.0.2.19", "serial_port": "", "discovered": True})
        # Config boards keep their configured address even if Labgrid reports another.
        configured_ip = config.BOARD_DEFINITIONS["a210-board-01"]["ip"]
        db.ensure_board_rows("a210-board-01", ip="192.0.2.99")
        self.assertEqual(db.get_poll_targets()["a210-board-01"]["ip"], configured_ip)
        self.assertEqual(_board("a210-board-01")["ip_address"], configured_ip)

    def test_listed_at_is_kept_when_a_later_sync_has_none(self):
        db.upsert_place("a210-s1-b01", "idle", None, {}, [], listed_at="2026-12-15 10:00:00")
        db.upsert_place("a210-s1-b01", "acquired", "h/u", {}, [])
        with db.get_db_connection() as conn:
            row = conn.execute("SELECT listed_at, status FROM places WHERE name='a210-s1-b01'").fetchone()
        self.assertEqual((row["listed_at"], row["status"]), ("2026-12-15 10:00:00", "acquired"))

    def test_removed_place_is_hidden_but_kept(self):
        db.upsert_place("a210-s1-b01", "idle", None, {}, [])
        db.ensure_board_rows("a210-s1-b01", ip="192.0.2.19")
        db.record_check("a210-s1-b01", "ok")
        db.mark_removed_places(["a210-board-01"])
        names = [b["name"] for b in db.get_all_boards_aggregated()]
        self.assertNotIn("a210-s1-b01", names)
        self.assertEqual(len(names), len(config.BOARD_DEFINITIONS))  # config boards are never hidden
        self.assertNotIn("a210-s1-b01", db.get_poll_targets())
        self.assertEqual(db.get_check_summaries()["a210-s1-b01"]["ok"], 1)  # history stays
        # It comes back when Labgrid lists it again.
        db.upsert_place("a210-s1-b01", "idle", None, {}, [])
        self.assertIn("a210-s1-b01", [b["name"] for b in db.get_all_boards_aggregated()])

    def test_checks_are_counted_per_day_and_set_first_seen(self):
        name = "a210-board-02"
        db.record_check(name, "down")
        self.assertIsNone(_board(name)["first_seen_at"])
        db.record_check(name, "ok")
        db.record_check(name, "busy")
        db.record_check(name, "ok")
        board = _board(name)
        self.assertIsNotNone(board["first_seen_at"])
        self.assertIsNotNone(board["last_seen_at"])
        checks = board["checks"]
        self.assertEqual((checks["total"], checks["ok"], checks["busy"]), (4, 2, 1))
        self.assertEqual((checks["recent_total"], checks["recent_ok"], checks["recent_busy"]), (4, 2, 1))
        with db.get_db_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM board_daily_checks").fetchone()[0], 1)

    def test_old_days_count_in_total_but_not_in_recent(self):
        name = "a210-board-02"
        with db.get_db_connection() as conn:
            conn.execute("INSERT INTO board_daily_checks VALUES (?, '2020-01-01', 10, 7, 2)", (name,))
            conn.commit()
        db.record_check(name, "ok")
        checks = db.get_check_summaries()[name]
        self.assertEqual((checks["total"], checks["ok"], checks["busy"], checks["since"]), (11, 8, 2, "2020-01-01"))
        self.assertEqual((checks["recent_total"], checks["recent_ok"]), (1, 1))

    def test_init_db_sets_wal_and_aggregated_uses_single_snapshot(self):
        with db.get_db_connection() as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

        opens = 0
        orig_connect = db.get_db_connection
        orig_checks = db.get_check_summaries

        def counting_connect():
            nonlocal opens
            opens += 1
            return orig_connect()

        def mutate_mid_read(days=7, conn=None):
            # A concurrent writer updates watch_list after the outer read started;
            # the single snapshot must not see it until the next call.
            with orig_connect() as wconn:
                wconn.execute(
                    "INSERT INTO watch_list (board_id, host, added_by) VALUES (?, ?, ?)",
                    ("a210-board-01", "h.example.org", "writer"),
                )
            return orig_checks(days=days, conn=conn)

        with mock.patch.object(db, "get_db_connection", side_effect=counting_connect), \
             mock.patch.object(db, "get_check_summaries", side_effect=mutate_mid_read):
            boards = db.get_all_boards_aggregated()

        self.assertEqual(opens, 1)
        first = next(b for b in boards if b["name"] == "a210-board-01")
        self.assertFalse(first["watched"])
        self.assertTrue(_board("a210-board-01")["watched"])

    def test_read_only_watch_list_does_not_write(self):
        db.watch_add({"a210-s1-b01": "s1-b01.example.org"}, added_by="alice")
        os.chmod(config.DB_PATH, 0o444)
        try:
            rows = db.get_watch_list()
        finally:
            os.chmod(config.DB_PATH, 0o644)
        self.assertEqual([r["name"] for r in rows], ["a210-s1-b01"])

    def test_remove_unlisted_boards_hides_and_keeps_history(self):
        db.watch_add({"a210-s1-b01": "s1-b01.example.org"}, added_by="alice")
        db.record_test("a210-s1-b01", True, "kernel 6.6.0")
        db.record_check("a210-s1-b01", "ok")
        with db.get_db_connection() as conn:
            conn.execute("UPDATE board_telemetry SET is_online = 1 WHERE board_id = 'a210-s1-b01'")
        db.upsert_place("a210-s1-b02", "idle", None, {}, [])

        outcomes = db.remove_unlisted_boards(
            ["a210-s1-b01", "a210-s1-b01", "a210-s1-b02", "a210-board-01", "a210-s1-b99"]
        )
        self.assertEqual(outcomes, {
            "a210-s1-b01": "removed",
            "a210-s1-b02": "listed",
            "a210-board-01": "listed",
            "a210-s1-b99": "not_found",
        })
        names = [b["name"] for b in db.get_all_boards_aggregated()]
        self.assertNotIn("a210-s1-b01", names)
        self.assertIn("a210-s1-b02", names)
        self.assertIn("a210-board-01", names)
        self.assertEqual(db.get_watch_list(), [])
        self.assertNotIn("a210-s1-b01", db.get_poll_targets())
        self.assertEqual(db.get_test_records()["a210-s1-b01"]["passed"], 1)
        self.assertEqual(db.get_check_summaries()["a210-s1-b01"]["ok"], 1)
        with db.get_db_connection() as conn:
            online = conn.execute("SELECT is_online FROM board_telemetry WHERE board_id = 'a210-s1-b01'").fetchone()[0]
        self.assertEqual(online, 0)
        self.assertIn("Marked removed from the Hub (history kept)", [e["message"] for e in db.get_recent_events(10)])

        self.assertEqual(db.remove_unlisted_boards(["a210-s1-b01"]), {"a210-s1-b01": "already_removed"})
        # Re-checking or Labgrid listing brings the board back.
        db.ensure_manual_board("a210-s1-b01", "s1-b01.example.org")
        self.assertIn("a210-s1-b01", [b["name"] for b in db.get_all_boards_aggregated()])


class MigrationTest(unittest.TestCase):
    def test_database_from_before_this_change_is_upgraded(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(config.DB_PATH + suffix)
            except FileNotFoundError:
                pass
        conn = sqlite3.connect(config.DB_PATH)
        conn.executescript("""
        CREATE TABLE places (name TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'offline', acquired_by TEXT,
            reservation_token TEXT, tags TEXT NOT NULL DEFAULT '{}', matches TEXT NOT NULL DEFAULT '[]',
            last_changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE board_telemetry (board_id TEXT PRIMARY KEY, ip_address TEXT NOT NULL, serial_port TEXT NOT NULL,
            is_online BOOLEAN NOT NULL DEFAULT 0, uptime_seconds INTEGER DEFAULT 0, load_1m REAL DEFAULT 0.0,
            load_5m REAL DEFAULT 0.0, load_15m REAL DEFAULT 0.0, ram_used_mb INTEGER DEFAULT 0, ram_total_mb INTEGER DEFAULT 0,
            disk_used_gb REAL DEFAULT 0.0, disk_total_gb REAL DEFAULT 0.0, kernel_version TEXT, k8s_status TEXT DEFAULT '{}',
            os_info TEXT DEFAULT '{}', polled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE cycle_counters (board_id TEXT PRIMARY KEY, session_uboot_cycles INTEGER NOT NULL DEFAULT 0,
            lifetime_uboot_cycles INTEGER NOT NULL DEFAULT 0, session_fastboot_flashes INTEGER NOT NULL DEFAULT 0,
            lifetime_fastboot_flashes INTEGER NOT NULL DEFAULT 0, last_boot_time TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE events_log (id INTEGER PRIMARY KEY AUTOINCREMENT, board_id TEXT, event_type TEXT NOT NULL,
            message TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO places (name, status) VALUES ('a210-board-03', 'idle');
        INSERT INTO board_telemetry (board_id, ip_address, serial_port, is_online) VALUES ('a210-board-03', 'x', 'y', 1);
        INSERT INTO cycle_counters (board_id, lifetime_uboot_cycles) VALUES ('a210-board-03', 42);
        INSERT INTO events_log (board_id, event_type, message, created_at) VALUES
            ('a210-board-03', 'online', 'Board came online', '2026-09-03 08:00:00'),
            ('a210-board-03', 'reboot', 'Detected board reboot event', '2026-10-01 08:00:00');
        """)
        conn.commit()
        conn.close()

        db.init_db()
        db.init_db()  # running it again must be harmless
        board = _board("a210-board-03")
        self.assertEqual(board["first_seen_at"], "2026-09-03 08:00:00")  # earliest logged event
        self.assertEqual(board["lifetime_uboot_cycles"], 42)  # existing counters untouched
        self.assertEqual(board["checks"], {})
        self.assertEqual(len(db.get_all_boards_aggregated()), len(config.BOARD_DEFINITIONS))


class CheckOutcomeTest(unittest.TestCase):
    """A board that does not answer while someone holds it is busy, not down."""

    def setUp(self):
        _reset_db()
        self._orig = telemetry._poll_board

    def tearDown(self):
        telemetry._poll_board = self._orig

    def _poll(self, name, result, place_status="idle"):
        async def fake(_name, _defn):
            return result
        telemetry._poll_board = fake
        db.upsert_place(name, place_status, "h/u" if place_status == "acquired" else None, {}, [])
        asyncio.run(telemetry.poll_board_telemetry(name, {"ip": "192.0.2.1"}))
        checks = db.get_check_summaries().get(name, {"total": 0, "ok": 0, "busy": 0})
        return checks["total"], checks["ok"], checks["busy"]

    def test_answer_counts_ok(self):
        self.assertEqual(self._poll("a210-board-01", "ok"), (1, 1, 0))

    def test_no_answer_while_idle_counts_down(self):
        self.assertEqual(self._poll("a210-board-01", "offline", "idle"), (1, 0, 0))

    def test_no_answer_while_acquired_counts_busy(self):
        self.assertEqual(self._poll("a210-board-01", "offline", "acquired"), (1, 0, 1))

    def test_console_in_use_counts_busy(self):
        self.assertEqual(self._poll("a210-board-01", "kept", "idle"), (1, 0, 1))

    def test_poll_error_is_not_counted(self):
        self.assertEqual(self._poll("a210-board-01", None), (0, 0, 0))

    def test_place_without_any_address_is_not_counted(self):
        async def boom(_name, _defn):
            raise AssertionError("must not poll")
        telemetry._poll_board = boom
        asyncio.run(telemetry.poll_board_telemetry("a210-s1-b09", {"ip": "", "serial_port": ""}))
        self.assertEqual(db.get_check_summaries(), {})


if __name__ == "__main__":
    unittest.main()

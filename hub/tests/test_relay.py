"""Tests for what the Hub sends to the remote relay.

Run from hub/: python3 -m unittest discover -s tests -t .
"""
import asyncio
import unittest

from app import config, db, inventory, relay  # the test settings come from tests/__init__.py
from tests.test_db import _reset_db


class HubIdTest(unittest.TestCase):
    def test_form_the_relay_accepts(self):
        self.assertEqual(inventory.hub_id_from("OSU_OSL Office"), "osu-osl-office")
        self.assertEqual(inventory.hub_id_from("--site2--lab--"), "site2-lab")
        self.assertEqual(inventory.hub_id_from(""), "")
        long_id = inventory.hub_id_from("a" * 39 + "-" + "b" * 50)
        self.assertEqual((len(long_id), long_id[-1]), (39, "a"))  # cut to 40, no "-" left at the end

    def test_default_is_site_and_area(self):
        self.assertEqual(config.HUB_ID, "test-site-office")


class PushTest(unittest.TestCase):
    def setUp(self):
        _reset_db()
        self.sent = []
        self._orig = relay._push_payload_to_all

        async def capture(payload):
            self.sent.append(payload)
        relay._push_payload_to_all = capture

    def tearDown(self):
        relay._push_payload_to_all = self._orig

    def test_pushes_name_the_hub_and_carry_no_private_data(self):
        db.watch_add({"a210-s1-b01": "s1-b01.example.org"}, added_by="operator-account")
        db.record_test("a210-s1-b01", True, "kernel 6.6.0")
        boards = db.get_all_boards_aggregated()
        asyncio.run(relay.push_reservations(boards))
        asyncio.run(relay.push_telemetry(boards, db.get_recent_events(10)))
        self.assertEqual([p["type"] for p in self.sent], ["reservations", "telemetry"])
        for payload in self.sent:
            self.assertEqual((payload["hub"], payload["site"], payload["area"]), ("test-site-office", "test-site", "office"))
        self.assertEqual(len(self.sent[1]["boards"]), len(config.BOARD_DEFINITIONS) + 1)
        sent = repr(self.sent)
        bench = config.BOARD_DEFINITIONS["a210-board-01"]
        for private in ("example.org", "operator-account", "ip_address", "serial_port", bench["ip"], bench["serial_port"], bench["mac"]):
            self.assertNotIn(private, sent)


if __name__ == "__main__":
    unittest.main()

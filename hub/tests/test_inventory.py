"""Tests for the pure inventory helpers. Run from hub/: python3 -m unittest discover -s tests -t ."""
import unittest

from app import inventory

# Shape of `labgrid-client -p <place> show`, with example names and addresses.
SHOW_IDLE = """\
Place 'a210-s1-b01':
  tags: arch=riscv64, board=zhihe-a210, area=datacenter, stage=service, pool=a210-yocto
  matches:
    exporter.example.org/a210-s1-b01/*
  acquired: None
  acquired resources:
  created: 2026-09-02 05:13:25.612061
  changed: 2026-12-11 18:12:15.129794
Matching resource 'serial' (exporter.example.org/a210-s1-b01/NetworkSerialPort/serial):
  {'acquired': None,
   'avail': True,
   'cls': 'NetworkSerialPort',
   'params': {'extra': {'path': '/dev/ttyUSB3',
                        'proxy': 'exporter.example.org',
                        'proxy_required': False},
              'host': 'exporter.example.org',
              'port': None,
              'speed': 115200}}
Matching resource 'ssh' (exporter.example.org/a210-s1-b01/NetworkService/ssh):
  {'acquired': None,
   'avail': True,
   'cls': 'NetworkService',
   'params': {'address': '192.0.2.19',
              'extra': {'proxy': 'exporter.example.org',
                        'proxy_required': False},
              'username': 'root'}}
"""

SHOW_ACQUIRED = """\
Place 'a210-board-03':
  tags: pool=a210-yocto
  matches:
    exporter.example.org/a210-board-03/*
  acquired: runner.example.org/ci
  acquired resources:
    exporter.example.org/a210-board-03/NetworkService/ssh
  created: 2026-09-02 05:13:25.189951
  changed: 2026-12-11 18:05:37.110477
"""


class PlaceNameTest(unittest.TestCase):
    def test_bench_name(self):
        self.assertEqual(inventory.parse_place_name("a210-board-03"), {"family": "a210", "shelf": "bench", "slot": "03"})

    def test_shelf_names(self):
        self.assertEqual(inventory.parse_place_name("a210-s1-b01"), {"family": "a210", "shelf": "s1", "slot": "01"})
        self.assertEqual(inventory.parse_place_name("s1-b10"), {"family": "", "shelf": "s1", "slot": "10"})
        self.assertEqual(inventory.parse_place_name("k3-s12-b7"), {"family": "k3", "shelf": "s12", "slot": "07"})

    def test_unknown_name(self):
        self.assertEqual(inventory.parse_place_name("bigsky-1"), {"family": "", "shelf": "", "slot": ""})


class LocationTest(unittest.TestCase):
    DEFAULTS = {"bench": {"area": "office-bench", "stage": "service"}, "*": {"area": "unassigned", "stage": "bringup"}}

    def test_bench_board_uses_shelf_defaults(self):
        where = inventory.derive_location("a210-board-01", {"pool": "a210-aosp"}, "osu-osl", self.DEFAULTS)
        self.assertEqual((where["site"], where["area"], where["shelf"], where["slot"], where["stage"]),
                         ("osu-osl", "office-bench", "bench", "01", "service"))
        self.assertEqual(where["label"], "osu-osl / office-bench / bench")

    def test_new_shelf_board_defaults_to_bringup(self):
        where = inventory.derive_location("a210-s1-b02", {}, "osu-osl", self.DEFAULTS)
        self.assertEqual((where["area"], where["shelf"], where["slot"], where["stage"]), ("unassigned", "s1", "02", "bringup"))

    def test_tags_override_defaults_when_a_shelf_moves(self):
        tags = {"area": "datacenter", "stage": "service"}
        where = inventory.derive_location("a210-s1-b02", tags, "osu-osl", self.DEFAULTS)
        self.assertEqual((where["area"], where["stage"]), ("datacenter", "service"))

    def test_site_tag_and_unknown_stage(self):
        where = inventory.derive_location("srv-1", {"site": "Other-Site", "stage": "weird"}, "osu-osl", self.DEFAULTS)
        self.assertEqual((where["site"], where["shelf"], where["stage"]), ("other-site", "unassigned", "bringup"))


class LabgridOutputTest(unittest.TestCase):
    def test_places_list(self):
        out = "a210-board-01                            \na210-s1-b01   # shelf\n\nUsage: labgrid-client\nError: x\n"
        self.assertEqual(inventory.parse_places_list(out), ["a210-board-01", "a210-s1-b01"])

    def test_show_idle_place(self):
        info = inventory.parse_place_show(SHOW_IDLE)
        self.assertIsNone(info["acquired_by"])
        self.assertEqual(info["tags"]["area"], "datacenter")
        self.assertEqual(info["matches"], ["exporter.example.org/a210-s1-b01/*"])
        self.assertEqual(info["created"], "2026-09-02 05:13:25")
        self.assertEqual([r["cls"] for r in info["resources"]], ["NetworkSerialPort", "NetworkService"])
        self.assertTrue(all(r["avail"] for r in info["resources"]))

    def test_show_acquired_place(self):
        info = inventory.parse_place_show(SHOW_ACQUIRED)
        self.assertEqual(info["acquired_by"], "runner.example.org/ci")
        self.assertEqual(info["matches"], ["exporter.example.org/a210-board-03/*"])
        self.assertEqual(info["resources"], [])

    def test_show_garbage(self):
        info = inventory.parse_place_show("Matching resource 'x' (a/b/C/x):\n  {not python\n")
        self.assertEqual(info["resources"], [{"name": "x", "cls": "", "avail": False, "params": {}}])
        self.assertEqual(inventory.parse_place_show("")["tags"], {})

    def test_poll_hints_local_and_remote_exporter(self):
        resources = inventory.parse_place_show(SHOW_IDLE)["resources"]
        self.assertEqual(inventory.poll_hints(resources, ["exporter.example.org"]),
                         {"ip": "192.0.2.19", "serial_port": "/dev/ttyUSB3"})
        # A console on another exporter host cannot be opened from here.
        self.assertEqual(inventory.poll_hints(resources, ["hub.example.org"]), {"ip": "192.0.2.19", "serial_port": ""})


class PublicViewTest(unittest.TestCase):
    def test_private_fields_are_dropped(self):
        board = {
            "name": "a210-s1-b01", "status": "acquired", "acquired_by": "runner.example.org/ci",
            "ip_address": "192.0.2.19", "serial_port": "/dev/ttyUSB3", "mac": "00:00:5e:00:53:01",
            "matches": ["exporter.example.org/a210-s1-b01/*"], "reservation_token": "secret",
            "site": "osu-osl", "stage": "bringup", "checks": {"total": 3, "ok": 2, "busy": 1},
        }
        view = inventory.public_board_view(board)
        for private in ("ip_address", "serial_port", "mac", "matches", "reservation_token"):
            self.assertNotIn(private, view)
        self.assertEqual(view["acquired_by"], "ci")
        self.assertEqual(view["checks"], {"total": 3, "ok": 2, "busy": 1})
        self.assertNotIn("192.0.2.19", repr(view))
        self.assertNotIn("example.org", repr(view))

    def test_acquired_by(self):
        self.assertIsNone(inventory.public_acquired_by(None))
        self.assertEqual(inventory.public_acquired_by("host/user"), "user")
        self.assertEqual(inventory.public_acquired_by("user"), "user")


if __name__ == "__main__":
    unittest.main()

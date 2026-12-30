import os
import socket
from typing import Dict, Any, List, Tuple

from app.inventory import hub_id_from

HOST = os.environ.get("HUB_HOST", "0.0.0.0")
PORT = int(os.environ.get("HUB_PORT", "8080"))
DB_PATH = os.environ.get("HUB_DB_PATH", "/opt/board-farm-hub/hub.db")
LG_COORDINATOR = os.environ.get("LG_COORDINATOR", "127.0.0.1:20408")
SSH_KEY_PATH = os.environ.get("HUB_SSH_KEY", "")
ADB_BIN = os.environ.get(
    "HUB_ADB_BIN",
    "/var/lib/tftpboot/releases/rise-android-17-v1.0-a210-evb/adb",
)
SERIAL_BAUD = int(os.environ.get("HUB_SERIAL_BAUD", "115200"))
POLL_INTERVAL_SECS = int(os.environ.get("POLL_INTERVAL_SECS", "30"))
COORDINATOR_POLL_INTERVAL_SECS = int(os.environ.get("COORDINATOR_POLL_INTERVAL_SECS", "3"))
CLUSTER_LOCATION = os.environ.get("HUB_LOCATION", "osuosl-milne")

# --- Where the boards are -----------------------------------------------------
# One Hub runs per hosting site. SITE names that site in everything the Hub
# publishes, so several sites can share one public page later.
SITE = os.environ.get("HUB_SITE", "osu-osl")

# Where at the site this Hub runs (for example "office-lab" or "data-center";
# index.html renders these as "Office lab" and "Data center"). The default stays
# "office" so HUB_ID continues to match the live relay's LEGACY_HUB_ID
# ("osu-osl-office").
# TODO: switch the default to "office-lab" (matching "OSL office lab") once the
# existing office host pins HUB_ID=osu-osl-office or the live relay's
# LEGACY_HUB_ID / PUSH_TOKEN_* are updated together (and update index.html's
# "office" area sort check).
AREA = os.environ.get("HUB_AREA", "office")

# The ID this Hub pushes its state under on the remote relay. Every Hub needs
# its own, and the relay holds one token per ID (see gas/README.md).
HUB_ID = hub_id_from(os.environ.get("HUB_ID", "")) or hub_id_from(f"{SITE}-{AREA}")

# A board's shelf and slot come from its Labgrid place name (a210-board-01 is
# bench slot 01; a210-s1-b01 is shelf s1 slot 01). Site, area and stage come
# from Labgrid tags (site=, area=, stage=) because they can change. The values
# below apply when a place has no such tag: keyed by shelf, "*" for any other.
# Stages: bringup (being assembled, may go on and off), service, retired.
SHELF_DEFAULTS: Dict[str, Dict[str, str]] = {
    "bench": {"area": AREA, "stage": "service"},
    "*": {"area": AREA, "stage": "bringup"},
}

# --- Manual checks and the watch list (`hub.py check`, `hub.py watch`) --------
# A short shelf name such as s1-b03 is stored as <family>-s1-b03, the form the
# Labgrid place is expected to use, so one board never shows up twice.
DEFAULT_FAMILY = os.environ.get("HUB_DEFAULT_FAMILY", "a210")
# How to reach a shelf board by name: "{shelf}" is s1, "{slot}" is 03,
# "{family}" is a210. The domain defaults to this machine's own DNS domain, so
# no internal host name needs to be written in this repository.
BOARD_HOST_TEMPLATE = os.environ.get("HUB_BOARD_HOST_TEMPLATE", "{shelf}-b{slot}")
_FQDN = socket.getfqdn()
BOARD_DOMAIN = os.environ.get("HUB_BOARD_DOMAIN", _FQDN.split(".", 1)[1] if "." in _FQDN else "")

# Exporter host names that are this machine. A serial port found through
# Labgrid is only probed when its exporter is one of these.
LOCAL_EXPORTER_HOSTS: List[str] = [
    h.strip() for h in os.environ.get("HUB_LOCAL_EXPORTERS", socket.getfqdn() + "," + socket.gethostname()).split(",") if h.strip()
]

# Places found in Labgrid but not listed in BOARD_DEFINITIONS are polled over
# the network only, unless this is set: probing writes to the board's console.
SERIAL_PROBE_DISCOVERED = os.environ.get("HUB_SERIAL_PROBE_DISCOVERED", "0") == "1"

# List of (relay_url, token_file_path) pairs for pushing live board state.
# - relay_url: Public web app endpoint (e.g. Google Apps Script /exec URL).
# - token_file_path: Shared path on the labgrid controller host containing the
#   secret token (chmod 640 root/user:rise, never committed to Git).
REMOTE_RELAYS: List[Tuple[str, str]] = [
    (
        os.environ.get(
            "GAS_RELAY_URL",
            "https://script.google.com/macros/s/AKfycbwv98a34Xys62GcmMtx_3crm_dAxvrvpWIRZLm1QwHxpkmnmkL2igX_pfGXwEqkD4se/exec",
        ),
        os.environ.get("GAS_TOKEN_FILE", "/opt/board-farm-hub/tokens/gas.token"),
    ),
]


BOARD_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "a210-board-01": {
        "short_name": "a210-1",
        "ip": "10.6.4.12",
        "serial_port": "/dev/serial/by-path/pci-0000:00:1a.0-usb-0:1.2.3:1.0-port0",
        "mac": "48:da:00:00:01:00",
        "soc": "Zhihe A210 (4x C920 + 4x C908)",
        "arch": "riscv64",
        "ram_gb": 8,
        "emmc_gb": 64,
    },
    "a210-board-02": {
        "short_name": "a210-2",
        "ip": "10.6.4.13",
        "serial_port": "/dev/serial/by-path/pci-0000:00:1a.0-usb-0:1.2.4.1:1.0-port0",
        "mac": "48:da:00:00:02:00",
        "soc": "Zhihe A210 (4x C920 + 4x C908)",
        "arch": "riscv64",
        "ram_gb": 8,
        "emmc_gb": 64,
    },
    "a210-board-03": {
        "short_name": "a210-3",
        "ip": "10.6.4.14",
        "serial_port": "/dev/serial/by-path/pci-0000:00:1a.0-usb-0:1.2.4.2:1.0-port0",
        "mac": "48:da:00:00:03:00",
        "soc": "Zhihe A210 (4x C920 + 4x C908)",
        "arch": "riscv64",
        "ram_gb": 8,
        "emmc_gb": 64,
    },
    "a210-board-04": {
        "short_name": "a210-4",
        "ip": "10.6.4.15",
        "serial_port": "/dev/serial/by-path/pci-0000:00:1a.0-usb-0:1.2.4.3:1.0-port0",
        "mac": "48:da:00:00:04:00",
        "soc": "Zhihe A210 (4x C920 + 4x C908)",
        "arch": "riscv64",
        "ram_gb": 8,
        "emmc_gb": 64,
    },
    "a210-board-05": {
        "short_name": "a210-5",
        "ip": "10.6.4.16",
        "serial_port": "/dev/serial/by-path/pci-0000:00:1a.0-usb-0:1.2.4.4:1.0-port0",
        "mac": "48:da:00:00:05:00",
        "soc": "Zhihe A210 (4x C920 + 4x C908)",
        "arch": "riscv64",
        "ram_gb": 8,
        "emmc_gb": 64,
        "k8s_worker": True,
    },
}

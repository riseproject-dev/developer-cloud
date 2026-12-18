"""Pure helpers for the Hub's board inventory: no I/O, safe to unit-test.

Three jobs:
  1. Read what `labgrid-client -p <place> show` prints (tags, reservation,
     matches, creation time and the place's resources).
  2. Work out where a board is: site / area / shelf / slot, and its stage.
     Shelf and slot never change, so they come from the place name. Site, area
     and stage can change (a shelf moves, a board enters service), so they come
     from Labgrid tags, with per-shelf defaults from the Hub's config.
  3. Reduce a board record to the fields that are fine to publish.
"""
import ast
import re
from typing import Any, Dict, Iterable, List, Optional

STAGES = ("bringup", "service", "retired")

# a210-s1-b01, s1-b01, k3-s2-b10
_SHELF_NAME_RE = re.compile(r"^(?:(?P<family>[a-z0-9]+)-)?s(?P<shelf>\d+)-b(?P<slot>\d+)$")
# a210-board-01
_BENCH_NAME_RE = re.compile(r"^(?P<family>[a-z0-9]+)-board-(?P<slot>\d+)$")

_RESOURCE_HEADER_RE = re.compile(r"^(?:Matching|Acquired) resource '(?P<name>[^']+)' \((?P<path>[^)]*)\):\s*$")


def parse_place_name(name: str) -> Dict[str, str]:
    """Returns {"family", "shelf", "slot"}; empty strings when the name has no known form."""
    name = (name or "").strip().lower()
    m = _SHELF_NAME_RE.match(name)
    if m:
        return {
            "family": m.group("family") or "",
            "shelf": f"s{int(m.group('shelf'))}",
            "slot": f"{int(m.group('slot')):02d}",
        }
    m = _BENCH_NAME_RE.match(name)
    if m:
        return {"family": m.group("family"), "shelf": "bench", "slot": f"{int(m.group('slot')):02d}"}
    return {"family": "", "shelf": "", "slot": ""}


def hub_id_from(text: str) -> str:
    """A hub ID as the relay accepts it: lower case letters, digits and "-", at most 40 characters."""
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40].strip("-")


def canonical_board_name(name: str, default_family: str = "") -> str:
    """The name a board is stored under: s1-b3 and a210-s1-b03 are the same board."""
    text = (name or "").strip().lower()
    parsed = parse_place_name(text)
    if parsed["shelf"].startswith("s") and parsed["shelf"][1:].isdigit():
        family = parsed["family"] or default_family
        short = f"{parsed['shelf']}-b{parsed['slot']}"
        return f"{family}-{short}" if family else short
    return text


def board_host(name: str, template: str = "{shelf}-b{slot}", domain: str = "") -> str:
    """Host name used to reach a board that is not (yet) described in Labgrid."""
    text = (name or "").strip().lower()
    parsed = parse_place_name(text)
    if parsed["shelf"].startswith("s") and parsed["shelf"][1:].isdigit():
        host = template.format(family=parsed["family"], shelf=parsed["shelf"], slot=parsed["slot"])
    else:
        host = text
    if domain and "." not in host:
        host = f"{host}.{domain}"
    return host


def derive_location(
    name: str,
    tags: Optional[Dict[str, str]],
    default_site: str,
    shelf_defaults: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, str]:
    """Returns {"site", "area", "shelf", "slot", "stage", "label"} for one board.

    Order of precedence for site, area and stage: Labgrid tag, then the
    config default for the board's shelf, then the config default "*".
    """
    tags = tags or {}
    shelf_defaults = shelf_defaults or {}
    parsed = parse_place_name(name)
    shelf = (tags.get("shelf") or parsed["shelf"] or "unassigned").strip().lower()
    slot = (tags.get("slot") or parsed["slot"] or "").strip()
    defaults = dict(shelf_defaults.get("*", {}))
    defaults.update(shelf_defaults.get(shelf, {}))

    site = (tags.get("site") or defaults.get("site") or default_site or "unknown").strip().lower()
    area = (tags.get("area") or defaults.get("area") or "unassigned").strip().lower()
    stage = (tags.get("stage") or defaults.get("stage") or "bringup").strip().lower()
    if stage not in STAGES:
        stage = "bringup"

    label = " / ".join(p for p in (site, area, shelf) if p)
    return {"site": site, "area": area, "shelf": shelf, "slot": slot, "stage": stage, "label": label}


def parse_places_list(output: str) -> List[str]:
    """Place names from `labgrid-client places` (first word per line; comments and errors skipped)."""
    places = []
    for line in (output or "").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or text.startswith("Usage") or "error" in text.lower():
            continue
        name = text.split()[0]
        if name not in places:
            places.append(name)
    return places


def parse_place_show(output: str) -> Dict[str, Any]:
    """Parses `labgrid-client -p <place> show`.

    Returns {"tags", "acquired_by", "matches", "created", "resources"} where
    resources is a list of {"name", "cls", "avail", "params"}.
    """
    result: Dict[str, Any] = {"tags": {}, "acquired_by": None, "matches": [], "created": None, "resources": []}
    lines = (output or "").splitlines()
    i = 0
    in_matches = False
    while i < len(lines):
        raw = lines[i]
        text = raw.strip()
        header = _RESOURCE_HEADER_RE.match(text)
        if header:
            in_matches = False
            block = []
            i += 1
            while i < len(lines) and not _RESOURCE_HEADER_RE.match(lines[i].strip()):
                block.append(lines[i])
                i += 1
            resource = {"name": header.group("name"), "cls": "", "avail": False, "params": {}}
            try:
                data = ast.literal_eval("\n".join(block).strip())
                if isinstance(data, dict):
                    resource["cls"] = str(data.get("cls") or "")
                    resource["avail"] = bool(data.get("avail"))
                    resource["params"] = data.get("params") or {}
            except (ValueError, SyntaxError):
                pass
            result["resources"].append(resource)
            continue

        if text.startswith("tags:"):
            in_matches = False
            for pair in text.split(":", 1)[1].split(","):
                if "=" in pair:
                    key, value = pair.strip().split("=", 1)
                    result["tags"][key.strip()] = value.strip()
        elif text.startswith("matches:"):
            in_matches = True
        elif text.startswith("acquired resources:"):
            in_matches = False
        elif text.startswith("acquired:"):
            in_matches = False
            value = text.split(":", 1)[1].strip()
            result["acquired_by"] = value if value and value.lower() != "none" else None
        elif text.startswith("created:"):
            in_matches = False
            result["created"] = text.split(":", 1)[1].strip().split(".")[0] or None
        elif text.startswith("changed:"):
            in_matches = False
        elif in_matches and text:
            result["matches"].append(text)
        i += 1
    return result


def poll_hints(resources: Iterable[Dict[str, Any]], local_hosts: Iterable[str] = ()) -> Dict[str, str]:
    """What the Hub needs to poll a board, taken from its Labgrid resources.

    Returns {"ip", "serial_port"}. The serial path is only returned when the
    exporter that owns the port is this machine (one of local_hosts).
    """
    local = {h.strip().lower() for h in local_hosts if h}
    hints = {"ip": "", "serial_port": ""}
    for res in resources or []:
        params = res.get("params") or {}
        if res.get("cls") == "NetworkService" and not hints["ip"]:
            hints["ip"] = str(params.get("address") or "")
        elif res.get("cls") in ("NetworkSerialPort", "USBSerialPort") and not hints["serial_port"]:
            host = str(params.get("host") or "").lower()
            path = str((params.get("extra") or {}).get("path") or "")
            if path and res.get("avail") and host in local:
                hints["serial_port"] = path
    return hints


# Fields of a board record that may leave the site. Addresses, device paths,
# resource matches and reservation tokens are deliberately not in this list.
PUBLIC_BOARD_FIELDS = (
    "name", "short_name", "status", "acquired_by", "tags", "last_changed_at",
    "is_online", "uptime_seconds", "load_1m", "load_5m", "load_15m",
    "ram_used_mb", "ram_total_mb", "disk_used_gb", "disk_total_gb",
    "kernel_version", "k8s_status", "os_info", "polled_at",
    "session_uboot_cycles", "lifetime_uboot_cycles",
    "session_fastboot_flashes", "lifetime_fastboot_flashes", "last_boot_time",
    "soc", "arch", "is_k8s_worker",
    "location", "site", "area", "shelf", "slot", "stage",
    "listed_at", "first_seen_at", "last_seen_at", "checks",
    "listed", "watched", "tests",
)


def public_acquired_by(acquired_by: Optional[str]) -> Optional[str]:
    """Labgrid reports "host/user"; publish only the user part."""
    if not acquired_by:
        return None
    return acquired_by.rsplit("/", 1)[-1] or None


def public_board_view(board: Dict[str, Any]) -> Dict[str, Any]:
    """The subset of a board record that is published through the remote relay."""
    view = {key: board[key] for key in PUBLIC_BOARD_FIELDS if key in board}
    view["acquired_by"] = public_acquired_by(board.get("acquired_by"))
    return view

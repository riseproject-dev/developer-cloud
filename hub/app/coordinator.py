import asyncio
import logging
import shutil
from typing import Any, Dict, Optional

from app.config import LG_COORDINATOR, LOCAL_EXPORTER_HOSTS
from app.db import upsert_place, ensure_board_rows, mark_removed_places
from app.inventory import parse_place_show, parse_places_list, poll_hints

logger = logging.getLogger("hub.coordinator")
QUERY_CONCURRENCY = 8


async def _run_labgrid_client(*args: str, timeout: float) -> Optional[str]:
    """Runs labgrid-client against the coordinator; None when it fails."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "labgrid-client", "-x", LG_COORDINATOR, *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except BaseException:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            raise
        if proc.returncode != 0:
            return None
        return stdout.decode("utf-8", errors="replace")
    except Exception as e:
        logger.debug(f"labgrid-client {' '.join(args)} failed: {e}")
        return None


async def query_place(place_name: str) -> Dict[str, Any]:
    """
    Invokes `labgrid-client -x {LG_COORDINATOR} -p {place_name} show`.
    Returns {"status", "acquired_by", "tags", "matches", "created", "resources"}.
    """
    output = await _run_labgrid_client("-p", place_name, "show", timeout=3.0)
    if output is None:
        return {"status": "offline", "acquired_by": None, "tags": {}, "matches": [], "created": None, "resources": []}
    info = parse_place_show(output)
    info["status"] = "acquired" if info["acquired_by"] else "idle"
    return info


async def sync_coordinator_state():
    """
    Polls the Labgrid coordinator for places and synchronizes state into SQLite.
    Every place the coordinator lists is tracked; nothing is hardcoded here.
    """
    if not shutil.which("labgrid-client"):
        logger.warning("labgrid-client binary not found in PATH. Coordinator polling skipped.")
        return

    output = await _run_labgrid_client("places", timeout=4.0)
    if output is None:
        logger.warning(f"Error querying coordinator at {LG_COORDINATOR}")
        return

    discovered_places = parse_places_list(output)
    sem = asyncio.Semaphore(QUERY_CONCURRENCY)

    async def _bounded_query(place: str) -> Dict[str, Any]:
        async with sem:
            return await query_place(place)

    infos = await asyncio.gather(*(_bounded_query(place) for place in discovered_places))
    for place, info in zip(discovered_places, infos):
        if info["status"] == "offline":
            # The coordinator did not answer for this place: keep what we know.
            continue
        upsert_place(
            name=place,
            status=info["status"],
            acquired_by=info["acquired_by"],
            tags=info["tags"],
            matches=info["matches"],
            listed_at=info["created"],
        )
        hints = poll_hints(info["resources"], LOCAL_EXPORTER_HOSTS)
        ensure_board_rows(place, ip=hints["ip"], serial_port=hints["serial_port"])

    # Only trust an answer that lists something: an empty list from a
    # restarting coordinator must not hide every board.
    if discovered_places:
        mark_removed_places(discovered_places)

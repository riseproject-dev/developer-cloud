#!/usr/bin/env python3
"""
RISE Board Farm Hub CLI & Entrypoint

  hub.py run                      start the web server and the polling loops
  hub.py poll                     run one polling pass and print the result
  hub.py check s1-b01 s1-b02      log in to each board once and record the result
  hub.py watch add s1-b01 s1-b02  have the running Hub poll these boards
  hub.py watch remove s1-b01      stop polling them (their records stay)
  hub.py watch list               show what is on the watch list
  hub.py remove s1-b01 s1-b02     hide unlisted boards from the page (history stays)

`check`, `watch`, and `remove` are for boards that are being assembled: they
need no change to Labgrid or to the Hub's settings. Run them as the Hub service
account (`sudo -u <hub-account> python3 hub.py ...`), never as root.
"""
import argparse
import asyncio
import getpass
import os
import sqlite3
import sys
from typing import Dict, List

from app.config import BOARD_DOMAIN, BOARD_HOST_TEMPLATE, DB_PATH, DEFAULT_FAMILY, HOST, PORT


async def run_poll():
    from app.db import init_db, get_all_boards_aggregated, get_recent_events
    from app.coordinator import sync_coordinator_state
    from app.telemetry import run_telemetry_loop
    from app.relay import push_reservations, push_telemetry

    print("Initializing SQLite database...")
    init_db()
    print("Syncing with Labgrid coordinator...")
    await sync_coordinator_state()
    print("Polling board hardware telemetry...")
    await run_telemetry_loop()
    boards = get_all_boards_aggregated()
    events = get_recent_events(30)
    print("Pushing snapshot to configured remote relays (if any)...")
    await push_reservations(boards)
    await push_telemetry(boards, events)
    print(f"\n--- Aggregated Cluster State ({len(boards)} boards) ---")
    for b in boards:
        print(f"[{b['name']}] Status: {b['status']} | Online: {b['is_online']} | IP: {b['ip_address']} | Uptime: {b['uptime_seconds']}s | Load: {b['load_1m']} | K8s: {b.get('is_k8s_worker')}")


def _resolve_boards(names: List[str]) -> Dict[str, str]:
    """{stored name: host} for the board names an operator typed.

    A board the Hub already knows keeps its name and, if Labgrid lists it, its
    address. Any other name must be a shelf name (s1-b03 or a210-s1-b03), so a
    typing mistake does not put a made-up board on the public page.
    """
    from app.db import find_board
    from app.inventory import board_host, canonical_board_name, parse_place_name

    boards: Dict[str, str] = {}
    for typed in names:
        stored, address, listed = find_board(typed, DEFAULT_FAMILY)
        name = stored or canonical_board_name(typed, DEFAULT_FAMILY)
        if not stored and parse_place_name(name)["shelf"] in ("", "bench"):
            sys.exit(f"'{typed}' is not a board the Hub knows and not a shelf name such as s1-b03.")
        boards[name] = address if (listed and address) else board_host(name, BOARD_HOST_TEMPLATE, BOARD_DOMAIN)
    return boards


async def _check_all(boards: Dict[str, str]) -> Dict[str, dict]:
    from app.telemetry import check_board_once

    results = await asyncio.gather(*(check_board_once(name, host) for name, host in boards.items()))
    return dict(zip(boards, results))


def _operator_name() -> str:
    """Returns the invoking operator, preserving SUDO_USER under `sudo -u`."""
    return os.environ.get("SUDO_USER") or getpass.getuser()


def _refuse_root() -> None:
    """Refuses root so SQLite files stay writable by the Hub service account."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        sys.exit("Refusing to run as root (files SQLite creates owned by root can block the Hub service). "
                 "Run as the Hub service account instead: `sudo -u <hub-account> python3 hub.py ...`.")


def cmd_check(args) -> int:
    from app import db

    db.init_db()
    boards = _resolve_boards(args.boards)
    results = asyncio.run(_check_all(boards))
    failed = 0
    for name, host in boards.items():
        result = results[name]
        db.ensure_manual_board(name, host)
        db.record_test(name, result["passed"], result["detail"])
        record = db.get_test_records()[name]
        failed += 0 if result["passed"] else 1
        print(f"{name:<14} {'PASSED' if result['passed'] else 'FAILED'}  {result['detail']}"
              f"  [{host}; {record['passed']} of {record['total']} checks passed]")
    if any(r["detail"] == "SSH login refused" for r in results.values()):
        print("A refused login usually means the board's image does not accept the SSH key of the "
              "account running this command (run as the Hub service account with `sudo -u <hub-account>`).",
              file=sys.stderr)
    return 1 if failed else 0


def cmd_watch(args) -> int:
    from app import db

    if args.action == "list":
        if not os.path.exists(db.DB_PATH):
            print("The watch list is empty.")
            return 0
        rows = db.get_watch_list()
        if not rows:
            print("The watch list is empty.")
            return 0
        for row in rows:
            if row["is_online"]:
                state = "answering"
            elif row["last_seen_at"]:
                state = f"last answer {row['last_seen_at']} UTC"
            else:
                state = "no answer yet"
            print(f"{row['name']:<14} {row['host']}  added {row['added_at']} UTC by {row['added_by'] or 'unknown'}  {state}")
        return 0

    db.init_db()
    if not args.boards:
        sys.exit(f"hub.py watch {args.action}: name at least one board, for example s1-b01")
    if args.action == "add":
        boards = _resolve_boards(args.boards)
        added = db.watch_add(boards, _operator_name())
        for name, host in boards.items():
            print(f"{name:<14} " + ("added; the Hub polls it from its next pass" if name in added else "was already on the watch list")
                  + f"  [{host}]")
        return 0
    from app.inventory import canonical_board_name

    names = [db.find_board(n, DEFAULT_FAMILY)[0] or canonical_board_name(n, DEFAULT_FAMILY) for n in args.boards]
    removed = db.watch_remove(names)
    for name in names:
        print(f"{name:<14} " + ("removed; its record stays" if name in removed else "was not on the watch list"))
    return 0


def cmd_remove(args) -> int:
    from app import db
    from app.inventory import canonical_board_name

    db.init_db()
    names = list(dict.fromkeys(
        db.find_board(n, DEFAULT_FAMILY)[0] or canonical_board_name(n, DEFAULT_FAMILY) for n in args.boards
    ))
    outcomes = db.remove_unlisted_boards(names)
    labels = {
        "removed": "removed from the page; its history stays",
        "already_removed": "was already removed",
        "listed": "still listed by Labgrid or config (not removed)",
        "not_found": "not known to the Hub",
    }
    had_listed = False
    for name in names:
        outcome = outcomes[name]
        if outcome == "listed":
            had_listed = True
        print(f"{name:<14} {labels[outcome]}")
    return 1 if had_listed else 0


def main():
    parser = argparse.ArgumentParser(description="RISE Board Farm Hub")
    subparsers = parser.add_subparsers(dest="command")

    # Run command
    run_parser = subparsers.add_parser("run", help="Start the FastAPI web server")
    run_parser.add_argument("--host", default=HOST, help="Bind host (default: %(default)s)")
    run_parser.add_argument("--port", type=int, default=PORT, help="Bind port (default: %(default)s)")

    # Poll command
    subparsers.add_parser("poll", help="Run a single polling cycle and print output")

    # Manual commands for boards that are being assembled
    check_parser = subparsers.add_parser("check", help="Log in to each board once over SSH and record the result")
    check_parser.add_argument("boards", nargs="+", metavar="BOARD", help="for example s1-b01 (s1-b{01..10} in bash)")
    watch_parser = subparsers.add_parser("watch", help="Have the running Hub poll boards that Labgrid does not list yet")
    watch_parser.add_argument("action", choices=["add", "remove", "list"])
    watch_parser.add_argument("boards", nargs="*", metavar="BOARD")
    remove_parser = subparsers.add_parser("remove", help="Hide unlisted boards from the page while keeping their history")
    remove_parser.add_argument("boards", nargs="+", metavar="BOARD", help="for example s1-b01 (s1-b{01..10} in bash)")

    args = parser.parse_args()

    if args.command in ("check", "watch", "remove"):
        _refuse_root()
        # Files SQLite creates next to the database must stay writable for the
        # Hub service and the other operators (same group).
        os.umask(0o002)
        handlers = {"check": cmd_check, "watch": cmd_watch, "remove": cmd_remove}
        try:
            sys.exit(handlers[args.command](args))
        except sqlite3.OperationalError as e:
            sys.exit(f"Cannot use the Hub database {DB_PATH}: {e}\n"
                     "Run as the Hub service account (`sudo -u <hub-account> python3 hub.py ...`), "
                     "or ensure your account can write that file and its folder. Do not run as root.")
    elif args.command == "poll":
        asyncio.run(run_poll())
    else:
        import uvicorn

        host = getattr(args, "host", HOST)
        port = getattr(args, "port", PORT)
        print(f"Starting RISE Board Farm Hub on http://{host}:{port}")
        uvicorn.run("app.main:app", host=host, port=port, reload=False, workers=1)

if __name__ == "__main__":
    main()

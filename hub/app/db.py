import sqlite3
import json
import os
from contextlib import contextmanager, nullcontext
from typing import Dict, Any, Iterator, List, Optional, Tuple
from datetime import datetime, timedelta, timezone
from app.config import DB_PATH, BOARD_DEFINITIONS, SITE, SHELF_DEFAULTS
from app.inventory import canonical_board_name, derive_location

@contextmanager
def get_db_connection() -> Iterator[sqlite3.Connection]:
    """Opens a connection for one `with` block: commits on success, always closes."""
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous = NORMAL;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with get_db_connection() as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS places (
            name TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'offline',
            acquired_by TEXT,
            reservation_token TEXT,
            tags TEXT NOT NULL DEFAULT '{}',
            matches TEXT NOT NULL DEFAULT '[]',
            last_changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS board_telemetry (
            board_id TEXT PRIMARY KEY REFERENCES places(name),
            ip_address TEXT NOT NULL,
            serial_port TEXT NOT NULL,
            is_online BOOLEAN NOT NULL DEFAULT 0,
            uptime_seconds INTEGER DEFAULT 0,
            load_1m REAL DEFAULT 0.0,
            load_5m REAL DEFAULT 0.0,
            load_15m REAL DEFAULT 0.0,
            ram_used_mb INTEGER DEFAULT 0,
            ram_total_mb INTEGER DEFAULT 0,
            disk_used_gb REAL DEFAULT 0.0,
            disk_total_gb REAL DEFAULT 0.0,
            kernel_version TEXT,
            k8s_status TEXT DEFAULT '{}',
            os_info TEXT DEFAULT '{}',
            polled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS cycle_counters (
            board_id TEXT PRIMARY KEY REFERENCES places(name),
            session_uboot_cycles INTEGER NOT NULL DEFAULT 0,
            lifetime_uboot_cycles INTEGER NOT NULL DEFAULT 0,
            session_fastboot_flashes INTEGER NOT NULL DEFAULT 0,
            lifetime_fastboot_flashes INTEGER NOT NULL DEFAULT 0,
            last_boot_time TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS events_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            board_id TEXT,
            event_type TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        -- One row per board per UTC day. A "check" is one telemetry poll.
        -- ok: the board answered. busy: no answer while a Labgrid user or CI
        -- job held the board (not counted against it). The rest were down.
        CREATE TABLE IF NOT EXISTS board_daily_checks (
            board_id TEXT NOT NULL,
            day TEXT NOT NULL,
            checks_total INTEGER NOT NULL DEFAULT 0,
            checks_ok INTEGER NOT NULL DEFAULT 0,
            checks_busy INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (board_id, day)
        );

        -- Manual checks run with `hub.py check` while a board is assembled.
        CREATE TABLE IF NOT EXISTS board_tests (
            board_id TEXT PRIMARY KEY,
            first_tested_at TIMESTAMP,
            last_tested_at TIMESTAMP,
            last_passed_at TIMESTAMP,
            last_result TEXT,
            last_detail TEXT,
            tests_total INTEGER NOT NULL DEFAULT 0,
            tests_passed INTEGER NOT NULL DEFAULT 0
        );

        -- Boards an operator asked the Hub to poll (`hub.py watch add`).
        CREATE TABLE IF NOT EXISTS watch_list (
            board_id TEXT PRIMARY KEY,
            host TEXT NOT NULL,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            added_by TEXT
        );
        """)

        # Idempotent migration for existing hub.db deployments
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(board_telemetry)").fetchall()}
        if "os_info" not in cols:
            conn.execute("ALTER TABLE board_telemetry ADD COLUMN os_info TEXT DEFAULT '{}';")
        if "first_seen_at" not in cols:
            conn.execute("ALTER TABLE board_telemetry ADD COLUMN first_seen_at TIMESTAMP;")
            conn.execute("ALTER TABLE board_telemetry ADD COLUMN last_seen_at TIMESTAMP;")
            # Best available history for boards that predate these columns:
            # the earliest event the Hub logged for them.
            conn.execute("""
            UPDATE board_telemetry SET first_seen_at = (
                SELECT MIN(e.created_at) FROM events_log e WHERE e.board_id = board_telemetry.board_id
            ) WHERE first_seen_at IS NULL
            """)
        place_cols = {r["name"] for r in conn.execute("PRAGMA table_info(places)").fetchall()}
        if "listed_at" not in place_cols:
            conn.execute("ALTER TABLE places ADD COLUMN listed_at TIMESTAMP;")

        # Seed initial entries
        for name, defn in BOARD_DEFINITIONS.items():
            conn.execute("""
            INSERT OR IGNORE INTO places (name, status, tags)
            VALUES (?, 'idle', ?)
            """, (name, json.dumps({"arch": defn["arch"], "soc": defn["soc"]})))

            conn.execute("""
            INSERT OR IGNORE INTO board_telemetry (board_id, ip_address, serial_port)
            VALUES (?, ?, ?)
            """, (name, defn["ip"], defn["serial_port"]))

            conn.execute("""
            INSERT OR IGNORE INTO cycle_counters (board_id, session_uboot_cycles, lifetime_uboot_cycles)
            VALUES (?, 0, 0)
            """, (name,))
        conn.commit()

def upsert_place(name: str, status: str, acquired_by: Optional[str], tags: Dict[str, Any], matches: List[str],
                 listed_at: Optional[str] = None):
    with get_db_connection() as conn:
        conn.execute("""
        INSERT INTO places (name, status, acquired_by, tags, matches, listed_at, last_changed_at)
        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(name) DO UPDATE SET
            status = excluded.status,
            acquired_by = excluded.acquired_by,
            tags = excluded.tags,
            matches = excluded.matches,
            listed_at = COALESCE(excluded.listed_at, places.listed_at),
            last_changed_at = CURRENT_TIMESTAMP
        """, (name, status, acquired_by, json.dumps(tags), json.dumps(matches), listed_at))
        conn.commit()


def ensure_board_rows(name: str, ip: str = "", serial_port: str = ""):
    """Makes sure a place found in Labgrid has its telemetry and counter rows.

    Boards listed in BOARD_DEFINITIONS keep the address and port from the
    config; for any other place they follow what Labgrid reports.
    """
    with get_db_connection() as conn:
        conn.execute("""
        INSERT OR IGNORE INTO board_telemetry (board_id, ip_address, serial_port)
        VALUES (?, ?, ?)
        """, (name, ip or "", serial_port or ""))
        conn.execute("""
        INSERT OR IGNORE INTO cycle_counters (board_id, session_uboot_cycles, lifetime_uboot_cycles)
        VALUES (?, 0, 0)
        """, (name,))
        if name not in BOARD_DEFINITIONS:
            conn.execute("""
            UPDATE board_telemetry SET
                ip_address = CASE WHEN ? != '' THEN ? ELSE ip_address END,
                serial_port = ?
            WHERE board_id = ?
            """, (ip or "", ip or "", serial_port or "", name))
        conn.commit()


def find_board(name: str, default_family: str = "") -> Tuple[str, str, bool]:
    """Looks up a board an operator named. Returns (stored name, address, listed).

    s1-b3, s1-b03 and a210-s1-b03 are the same board, whichever of those names
    Labgrid uses for the place. An unknown board gives ("", "", False).
    """
    wanted = canonical_board_name(name, default_family)
    with get_db_connection() as conn:
        rows = conn.execute("""
        SELECT p.name AS name, p.status AS status, COALESCE(t.ip_address, '') AS address
        FROM places p LEFT JOIN board_telemetry t ON p.name = t.board_id
        """).fetchall()
    # An exact name wins; among the others, one that Labgrid lists.
    rows = sorted(rows, key=lambda r: (r["name"] != wanted, r["status"] in ("removed", "unlisted")))
    for row in rows:
        if canonical_board_name(row["name"], default_family) == wanted:
            return (row["name"], row["address"], row["status"] not in ("removed", "unlisted"))
    return ("", "", False)


def _mark_unpolled_offline(conn: sqlite3.Connection, name: str):
    """A board that is no longer polled must not keep its last 'online' reading."""
    conn.execute("""
    UPDATE board_telemetry SET is_online = 0
    WHERE board_id = ?
      AND board_id IN (SELECT name FROM places WHERE status IN ('unlisted', 'removed'))
      AND board_id NOT IN (SELECT board_id FROM watch_list)
    """, (name,))


def ensure_manual_board(name: str, host: str):
    """Makes a board that an operator checks or watches known to the Hub.

    A board Labgrid does not list gets the status 'unlisted': it is shown with
    its record, but not polled unless it is on the watch list.
    """
    with get_db_connection() as conn:
        conn.execute("INSERT OR IGNORE INTO places (name, status, tags) VALUES (?, 'unlisted', '{}')", (name,))
        conn.execute("UPDATE places SET status = 'unlisted' WHERE name = ? AND status = 'removed'", (name,))
        conn.execute("INSERT OR IGNORE INTO board_telemetry (board_id, ip_address, serial_port) VALUES (?, ?, '')",
                     (name, host))
        conn.execute("""
        UPDATE board_telemetry SET ip_address = ?
        WHERE board_id = ? AND (ip_address = '' OR board_id IN (SELECT name FROM places WHERE status = 'unlisted'))
        """, (host, name))
        conn.execute("""
        INSERT OR IGNORE INTO cycle_counters (board_id, session_uboot_cycles, lifetime_uboot_cycles)
        VALUES (?, 0, 0)
        """, (name,))


def record_test(name: str, passed: bool, detail: str = ""):
    """Records one manual check. Counters are increased inside the database."""
    ok = 1 if passed else 0
    result = "passed" if passed else "failed"
    with get_db_connection() as conn:
        conn.execute("""
        INSERT INTO board_tests (board_id, first_tested_at, last_tested_at, last_passed_at,
                                 last_result, last_detail, tests_total, tests_passed)
        VALUES (?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP END, ?, ?, 1, ?)
        ON CONFLICT(board_id) DO UPDATE SET
            last_tested_at = CURRENT_TIMESTAMP,
            last_passed_at = CASE WHEN excluded.tests_passed = 1 THEN CURRENT_TIMESTAMP ELSE last_passed_at END,
            last_result = excluded.last_result,
            last_detail = excluded.last_detail,
            tests_total = tests_total + 1,
            tests_passed = tests_passed + excluded.tests_passed
        """, (name, ok, result, detail, ok))
        conn.execute("INSERT INTO events_log (board_id, event_type, message) VALUES (?, 'check', ?)",
                     (name, f"Manual check {result}" + (f": {detail}" if detail else "")))


def get_test_records(conn: Optional[sqlite3.Connection] = None) -> Dict[str, Dict[str, Any]]:
    ctx = nullcontext(conn) if conn is not None else get_db_connection()
    with ctx as c:
        rows = c.execute("SELECT * FROM board_tests").fetchall()
    return {
        r["board_id"]: {
            "first_tested_at": r["first_tested_at"], "last_tested_at": r["last_tested_at"],
            "last_passed_at": r["last_passed_at"], "last_result": r["last_result"], "last_detail": r["last_detail"],
            "total": r["tests_total"], "passed": r["tests_passed"],
        }
        for r in rows
    }


def watch_add(boards: Dict[str, str], added_by: str = "") -> List[str]:
    """Adds {name: host} to the watch list. Returns the names that were not on it yet."""
    added = []
    for name, host in boards.items():
        ensure_manual_board(name, host)
        with get_db_connection() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO watch_list (board_id, host, added_by) VALUES (?, ?, ?)",
                               (name, host, added_by))
            if cur.rowcount:
                added.append(name)
                # added_by stays in this table; the event log is published.
                conn.execute("INSERT INTO events_log (board_id, event_type, message) VALUES (?, 'watch', ?)",
                             (name, "Added to the watch list"))
            else:
                conn.execute("UPDATE watch_list SET host = ? WHERE board_id = ?", (host, name))
    return added


def watch_remove(names: List[str]) -> List[str]:
    """Takes boards off the watch list. Their records stay. Returns the names that were on it."""
    removed = []
    with get_db_connection() as conn:
        for name in names:
            if conn.execute("DELETE FROM watch_list WHERE board_id = ?", (name,)).rowcount:
                removed.append(name)
                _mark_unpolled_offline(conn, name)
                conn.execute("INSERT INTO events_log (board_id, event_type, message) VALUES (?, 'watch', ?)",
                             (name, "Removed from the watch list"))
    return removed


def remove_unlisted_boards(names: List[str]) -> Dict[str, str]:
    """Marks unlisted boards as 'removed' while keeping their history.

    Returns {name: outcome} where outcome is 'removed', 'already_removed',
    'listed' (still in Labgrid or config, refused), or 'not_found'.
    """
    outcomes: Dict[str, str] = {}
    with get_db_connection() as conn:
        for name in names:
            if name in outcomes:
                continue
            row = conn.execute("SELECT status FROM places WHERE name = ?", (name,)).fetchone()
            if not row:
                outcomes[name] = "not_found"
                continue
            status = row["status"]
            if status == "removed":
                outcomes[name] = "already_removed"
                continue
            if status != "unlisted" or name in BOARD_DEFINITIONS:
                outcomes[name] = "listed"
                continue
            conn.execute("DELETE FROM watch_list WHERE board_id = ?", (name,))
            conn.execute(
                "UPDATE places SET status = 'removed', acquired_by = NULL, last_changed_at = CURRENT_TIMESTAMP WHERE name = ?",
                (name,),
            )
            _mark_unpolled_offline(conn, name)
            conn.execute(
                "INSERT INTO events_log (board_id, event_type, message) VALUES (?, 'removed', ?)",
                (name, "Marked removed from the Hub (history kept)"),
            )
            outcomes[name] = "removed"
    return outcomes


def get_watch_list(conn: Optional[sqlite3.Connection] = None) -> List[Dict[str, Any]]:
    ctx = nullcontext(conn) if conn is not None else get_db_connection()
    with ctx as c:
        rows = c.execute("""
        SELECT w.board_id AS name, w.host AS host, w.added_at AS added_at, w.added_by AS added_by,
               t.last_seen_at AS last_seen_at, COALESCE(t.is_online, 0) AS is_online
        FROM watch_list w LEFT JOIN board_telemetry t ON w.board_id = t.board_id
        ORDER BY w.board_id
        """).fetchall()
    return [dict(r) for r in rows]


def mark_removed_places(present: List[str]):
    """Places that left Labgrid are kept (with their history) but no longer shown.

    A board with manual checks, or on the watch list, stays visible as 'unlisted'.
    """
    keep = set(present) | set(BOARD_DEFINITIONS)
    with get_db_connection() as conn:
        manual = {r[0] for r in conn.execute("SELECT board_id FROM board_tests UNION SELECT board_id FROM watch_list")}
        rows = conn.execute("SELECT name FROM places WHERE status NOT IN ('removed', 'unlisted')").fetchall()
        for row in rows:
            if row["name"] in keep:
                continue
            status = "unlisted" if row["name"] in manual else "removed"
            conn.execute("UPDATE places SET status = ?, acquired_by = NULL WHERE name = ?", (status, row["name"]))
            _mark_unpolled_offline(conn, row["name"])
            conn.execute("INSERT INTO events_log (board_id, event_type, message) VALUES (?, 'removed', ?)",
                         (row["name"], "Place is no longer listed by the Labgrid coordinator"))
        conn.commit()


def get_poll_targets() -> Dict[str, Dict[str, Any]]:
    """Boards to poll: the config list, every place Labgrid lists, and the watch list.

    A board that was only checked by hand ('unlisted', not watched) is not polled.
    """
    targets: Dict[str, Dict[str, Any]] = {name: dict(defn) for name, defn in BOARD_DEFINITIONS.items()}
    with get_db_connection() as conn:
        rows = conn.execute("""
        SELECT p.name AS name, CASE WHEN t.ip_address != '' THEN t.ip_address ELSE COALESCE(w.host, '') END AS ip,
               t.serial_port AS serial_port
        FROM places p JOIN board_telemetry t ON p.name = t.board_id
        LEFT JOIN watch_list w ON w.board_id = p.name
        WHERE p.status != 'removed' AND (p.status != 'unlisted' OR w.board_id IS NOT NULL)
        """).fetchall()
    for row in rows:
        if row["name"] in targets:
            continue
        targets[row["name"]] = {"ip": row["ip"] or "", "serial_port": row["serial_port"] or "", "discovered": True}
    return targets


def record_check(board_id: str, outcome: str):
    """Counts one telemetry poll. outcome: "ok", "busy" or "down"."""
    ok = 1 if outcome == "ok" else 0
    busy = 1 if outcome == "busy" else 0
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with get_db_connection() as conn:
        conn.execute("""
        INSERT INTO board_daily_checks (board_id, day, checks_total, checks_ok, checks_busy)
        VALUES (?, ?, 1, ?, ?)
        ON CONFLICT(board_id, day) DO UPDATE SET
            checks_total = checks_total + 1,
            checks_ok = checks_ok + excluded.checks_ok,
            checks_busy = checks_busy + excluded.checks_busy
        """, (board_id, day, ok, busy))
        if ok:
            conn.execute("""
            UPDATE board_telemetry SET
                first_seen_at = COALESCE(first_seen_at, CURRENT_TIMESTAMP),
                last_seen_at = CURRENT_TIMESTAMP
            WHERE board_id = ?
            """, (board_id,))
        conn.commit()


def get_check_summaries(days: int = 7, conn: Optional[sqlite3.Connection] = None) -> Dict[str, Dict[str, Any]]:
    """Per board: all-time counts, counts for the last `days` days, and the first counted day."""
    since = (datetime.now(timezone.utc) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    ctx = nullcontext(conn) if conn is not None else get_db_connection()
    with ctx as c:
        rows = c.execute("""
        SELECT board_id,
               MIN(day) AS since,
               SUM(checks_total) AS total, SUM(checks_ok) AS ok, SUM(checks_busy) AS busy,
               SUM(CASE WHEN day >= ? THEN checks_total ELSE 0 END) AS recent_total,
               SUM(CASE WHEN day >= ? THEN checks_ok ELSE 0 END) AS recent_ok,
               SUM(CASE WHEN day >= ? THEN checks_busy ELSE 0 END) AS recent_busy
        FROM board_daily_checks GROUP BY board_id
        """, (since, since, since)).fetchall()
    return {
        r["board_id"]: {
            "since": r["since"],
            "total": r["total"] or 0, "ok": r["ok"] or 0, "busy": r["busy"] or 0,
            "recent_days": days,
            "recent_total": r["recent_total"] or 0, "recent_ok": r["recent_ok"] or 0, "recent_busy": r["recent_busy"] or 0,
        }
        for r in rows
    }

def get_place_and_online_state(board_id: str) -> Tuple[str, bool]:
    with get_db_connection() as conn:
        row = conn.execute(
            """
            SELECT p.status AS status, COALESCE(t.is_online, 0) AS is_online
            FROM places p
            LEFT JOIN board_telemetry t ON p.name = t.board_id
            WHERE p.name = ?
            """,
            (board_id,),
        ).fetchone()
        if not row:
            return ("idle", False)
        return (row["status"] or "idle", bool(row["is_online"]))


def upsert_telemetry(board_id: str, is_online: bool, uptime_seconds: int, load_avg: List[float],
                     ram_used_mb: int, ram_total_mb: int, disk_used_gb: float, disk_total_gb: float,
                     kernel: str, k8s_status: Dict[str, Any],
                     os_info: Optional[Dict[str, Any]] = None):
    with get_db_connection() as conn:
        # Check if uptime dropped, which indicates a reboot cycle!
        row = conn.execute("SELECT uptime_seconds, is_online, os_info FROM board_telemetry WHERE board_id = ?", (board_id,)).fetchone()
        if row and row["uptime_seconds"] > 0 and uptime_seconds < row["uptime_seconds"] and is_online:
            conn.execute("""
            UPDATE cycle_counters SET
                session_uboot_cycles = session_uboot_cycles + 1,
                lifetime_uboot_cycles = lifetime_uboot_cycles + 1,
                last_boot_time = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE board_id = ?
            """, (board_id,))
            conn.execute("""
            INSERT INTO events_log (board_id, event_type, message)
            VALUES (?, 'reboot', 'Detected board reboot event (uptime reset)')
            """, (board_id,))
        elif row and not row["is_online"] and is_online:
            os_label = ""
            if os_info and os_info.get("os_type") == "android":
                ver = os_info.get("android_version", "")
                via = os_info.get("probe_method", "serial")
                os_label = f" (Android {ver} via {via})"
            conn.execute("""
            INSERT INTO events_log (board_id, event_type, message)
            VALUES (?, 'online', ?)
            """, (board_id, f"Board came online{os_label}"))

        load_1m = load_avg[0] if len(load_avg) > 0 else 0.0
        load_5m = load_avg[1] if len(load_avg) > 1 else 0.0
        load_15m = load_avg[2] if len(load_avg) > 2 else 0.0

        conn.execute("""
        UPDATE board_telemetry SET
            is_online = ?,
            uptime_seconds = ?,
            load_1m = ?,
            load_5m = ?,
            load_15m = ?,
            ram_used_mb = ?,
            ram_total_mb = ?,
            disk_used_gb = ?,
            disk_total_gb = ?,
            kernel_version = ?,
            k8s_status = ?,
            os_info = ?,
            polled_at = CURRENT_TIMESTAMP
        WHERE board_id = ?
        """, (is_online, uptime_seconds, load_1m, load_5m, load_15m,
              ram_used_mb, ram_total_mb, disk_used_gb, disk_total_gb,
              kernel, json.dumps(k8s_status), json.dumps(os_info or {}), board_id))
        conn.commit()

def add_event(board_id: Optional[str], event_type: str, message: str):
    with get_db_connection() as conn:
        conn.execute("INSERT INTO events_log (board_id, event_type, message) VALUES (?, ?, ?)",
                     (board_id, event_type, message))
        conn.commit()

def get_all_boards_aggregated() -> List[Dict[str, Any]]:
    with get_db_connection() as conn:
        # Keep all four SELECTs on one WAL read snapshot.
        conn.execute("BEGIN")
        cursor = conn.execute("""
        SELECT 
            p.name, p.status, p.acquired_by, p.reservation_token, p.tags, p.matches, p.last_changed_at,
            p.listed_at, t.first_seen_at, t.last_seen_at,
            t.ip_address, t.serial_port, t.is_online, t.uptime_seconds,
            t.load_1m, t.load_5m, t.load_15m,
            t.ram_used_mb, t.ram_total_mb, t.disk_used_gb, t.disk_total_gb,
            t.kernel_version, t.k8s_status, t.os_info, t.polled_at,
            c.session_uboot_cycles, c.lifetime_uboot_cycles,
            c.session_fastboot_flashes, c.lifetime_fastboot_flashes, c.last_boot_time
        FROM places p
        LEFT JOIN board_telemetry t ON p.name = t.board_id
        LEFT JOIN cycle_counters c ON p.name = c.board_id
        WHERE p.status != 'removed'
        ORDER BY p.name ASC
        """)
        checks = get_check_summaries(conn=conn)
        tests = get_test_records(conn=conn)
        watched = {w["name"] for w in get_watch_list(conn=conn)}
        results = []
        for r in cursor.fetchall():
            item = dict(r)
            item["tags"] = json.loads(item["tags"]) if item["tags"] else {}
            item["matches"] = json.loads(item["matches"]) if item["matches"] else []
            item["k8s_status"] = json.loads(item["k8s_status"]) if item["k8s_status"] else {}
            item["os_info"] = json.loads(item["os_info"]) if item.get("os_info") else {}
            # Merge definition metadata
            defn = BOARD_DEFINITIONS.get(item["name"], {})
            item["short_name"] = defn.get("short_name", item["name"])
            item["mac"] = defn.get("mac", "")
            item["soc"] = defn.get("soc") or item["tags"].get("model") or item["tags"].get("board") or "RISC-V 64-bit"
            item["arch"] = defn.get("arch") or item["tags"].get("arch") or "riscv64"
            item["is_k8s_worker"] = defn.get("k8s_worker", False)
            where = derive_location(item["name"], item["tags"], SITE, SHELF_DEFAULTS)
            item["location"] = where["label"]
            for key in ("site", "area", "shelf", "slot", "stage"):
                item[key] = where[key]
            item["checks"] = checks.get(item["name"], {})
            # listed: Labgrid (or the config) knows the board. watched: an operator
            # asked for it to be polled. A board that is neither only has a record.
            item["listed"] = item["status"] != "unlisted"
            item["watched"] = item["name"] in watched
            item["tests"] = tests.get(item["name"], {})
            results.append(item)
        return results

def get_recent_events(limit: int = 25) -> List[Dict[str, Any]]:
    with get_db_connection() as conn:
        cursor = conn.execute("SELECT * FROM events_log ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in cursor.fetchall()]
